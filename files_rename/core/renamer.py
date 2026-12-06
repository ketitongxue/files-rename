"""执行重命名：生成计划、处理重名、记录日志、撤销。"""

from __future__ import annotations

import csv
import json
import logging
import os
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Iterable

from .models import STATUS_LABELS, MatchItem
from .naming import build_target_name

log = logging.getLogger(__name__)

JOURNAL_NAME = "renames.jsonl"


class ConflictPolicy(str, Enum):
    """目标文件名已被其他文件占用时的处理方式。"""

    SUFFIX = "suffix"  # 自动加序号：名称 (1).ext、名称 (2).ext ...
    SKIP = "skip"  # 跳过这一条


class ActionStatus(str, Enum):
    READY = "ready"  # 等待执行
    NOOP = "noop"  # 文件名已经是目标名称，无需改名
    SKIP = "skip"  # 已跳过
    DONE = "done"  # 已改名
    FAILED = "failed"  # 改名失败


ACTION_LABELS = {
    ActionStatus.READY: "待执行",
    ActionStatus.NOOP: "无需改名",
    ActionStatus.SKIP: "跳过",
    ActionStatus.DONE: "已改名",
    ActionStatus.FAILED: "失败",
}


@dataclass
class RenameAction:
    """一条重命名操作。"""

    item: MatchItem
    src: Path
    dst: Path
    status: ActionStatus
    reason: str = ""  # 跳过或失败的原因
    notes: list[str] = field(default_factory=list)  # 处理说明，例如替换了非法字符、加了重名序号

    @property
    def runnable(self) -> bool:
        return self.status is ActionStatus.READY


@dataclass
class BatchResult:
    """一次重命名操作的结果。"""

    batch_id: str
    renamed: list[RenameAction] = field(default_factory=list)
    noop: list[RenameAction] = field(default_factory=list)
    skipped: list[RenameAction] = field(default_factory=list)
    failed: list[RenameAction] = field(default_factory=list)

    @property
    def actions(self) -> list[RenameAction]:
        return self.renamed + self.noop + self.skipped + self.failed

    @property
    def summary(self) -> str:
        parts = [f"成功改名 {len(self.renamed)} 个"]
        if self.noop:
            parts.append(f"无需改名 {len(self.noop)} 个")
        if self.skipped:
            parts.append(f"跳过 {len(self.skipped)} 个")
        if self.failed:
            parts.append(f"失败 {len(self.failed)} 个")
        return "，".join(parts)


def _claim_key(name: str) -> str:
    """同一次计划里比较文件名是否相同的键：忽略大小写，也忽略 Unicode 归一化方式的差异。

    Windows 和 macOS 的文件系统都不区分大小写。Unicode 归一化（é 是单个字符还是 e 加重音符）
    只有 macOS 会当成同一个名字，Windows 不会；这里统一忽略，免得一次操作里出现两个看起来一模一样的文件名。
    磁盘上已有的文件是否占用名字，以文件系统自己的判断为准（见 _occupied）。
    """
    return unicodedata.normalize("NFD", name).casefold()


def _occupied(dst: Path, src: Path) -> bool:
    """名字 dst 是否已被 src 以外的文件占用。只有大小写不同的同一个文件不算占用。"""
    try:
        if not (dst.exists() or dst.is_symlink()):
            return False
        return not os.path.samefile(src, dst)
    except OSError:
        return True


def build_plan(items: Iterable[MatchItem], policy: ConflictPolicy = ConflictPolicy.SUFFIX) -> list[RenameAction]:
    """根据勾选的匹配结果生成重命名计划，不改动任何文件。

    每条操作的目标文件名都是当时空闲的：已被磁盘上其他文件占用、或被本次计划中靠前的操作占用的名字，
    按 policy 加序号或跳过。
    """
    actions: list[RenameAction] = []
    claimed: set[str] = set()
    used_sources: set[Path] = set()
    for item in items:
        if not item.included or item.done:
            continue
        src = item.matched_path
        if src is None:
            actions.append(_reject(item, src, "没有匹配的文件"))
            continue
        if src in used_sources:
            actions.append(_reject(item, src, "同一个文件被多条记录选中，只能改一次名"))
            continue
        target = build_target_name(item.shot.target_name, src.suffix)
        if target is None:
            actions.append(_reject(item, src, "缺少目标文件名"))
            continue
        item.planned_name = target.name
        notes = list(target.notes)

        dst = src.with_name(target.name)
        key = _claim_key(dst.name)
        conflict = key in claimed or _occupied(dst, src)
        if not conflict and dst.name == src.name:
            actions.append(RenameAction(item, src, dst, ActionStatus.NOOP, "文件名已经是目标名称", notes))
            claimed.add(key)
            used_sources.add(src)
            continue
        if conflict:
            if policy is ConflictPolicy.SKIP:
                actions.append(_reject(item, src, f"目标文件名「{dst.name}」已被占用", notes))
                continue
            candidate = _free_name(src.parent, target.base, target.ext, claimed)
            if candidate is None:
                actions.append(_reject(item, src, f"无法为「{target.name}」找到不重名的文件名", notes))
                continue
            dst = candidate
            notes.append(f"目标文件名「{target.name}」已被占用，改为「{dst.name}」")

        claimed.add(_claim_key(dst.name))
        used_sources.add(src)
        item.planned_name = dst.name
        actions.append(RenameAction(item, src, dst, ActionStatus.READY, "", notes))
    return actions


def _reject(item: MatchItem, src: Path | None, reason: str, notes: list[str] | None = None) -> RenameAction:
    item.planned_name = None
    return RenameAction(item, src or Path(), src or Path(), ActionStatus.SKIP, reason, notes or [])


def _free_name(folder: Path, base: str, ext: str, claimed: set[str]) -> Path | None:
    """依次尝试「base (1)ext」「base (2)ext」…，返回第一个空闲的名字。"""
    for number in range(1, 10_000):
        candidate = folder / f"{base} ({number}){ext}"
        if _claim_key(candidate.name) not in claimed and not (candidate.exists() or candidate.is_symlink()):
            return candidate
    return None


def apply_plan(actions: list[RenameAction], journal_dir: Path) -> BatchResult:
    """执行计划中的待执行操作。每改一个文件名就立刻写一条记录，中途出错也能撤销已完成的部分。"""
    batch_id = f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    result = BatchResult(batch_id=batch_id)
    if any(action.runnable for action in actions):
        journal = RenameJournal(journal_dir)
        journal.write(event="batch_start", batch_id=batch_id, planned=sum(action.runnable for action in actions))
    for action in actions:
        if action.runnable:
            reason = _rename(action.src, action.dst)
            if reason:
                action.status, action.reason = ActionStatus.FAILED, reason
            else:
                action.status = ActionStatus.DONE
                action.item.renamed_to = action.dst
            journal.write(
                event="rename",
                batch_id=batch_id,
                status=action.status.value,
                src=str(action.src),
                dst=str(action.dst),
                reason=action.reason,
            )
        bucket = {
            ActionStatus.DONE: result.renamed,
            ActionStatus.NOOP: result.noop,
            ActionStatus.SKIP: result.skipped,
            ActionStatus.FAILED: result.failed,
        }[action.status]
        bucket.append(action)
    if result.renamed or result.failed:
        journal.write(event="batch_end", batch_id=batch_id, renamed=len(result.renamed), failed=len(result.failed))
        log.info("重命名完成：%s（批次 %s）", result.summary, batch_id)
    return result


def _rename(src: Path, dst: Path) -> str | None:
    """执行改名：成功返回 None，失败返回原因。执行前再核对一次文件状态。"""
    try:
        if not src.is_file():
            return "源文件不存在（可能已被移动或改名）"
        if _occupied(dst, src):
            return f"目标文件名「{dst.name}」已被其他文件占用"
        os.rename(src, dst)
    except OSError as exc:
        return f"系统错误：{exc}"
    return None


# ---------- 日志与撤销 ----------


@dataclass
class BatchRecord:
    """日志中记录的一个重命名批次。"""

    batch_id: str
    started: str  # 开始时间
    renamed: list[tuple[str, str]]  # 成功的改名 [(原路径, 新路径)]，按执行顺序
    failed: int = 0
    undone: bool = False


class RenameJournal:
    """追加写的改名记录（每行一个 JSON 对象），用于撤销和事后追溯。"""

    def __init__(self, directory: Path) -> None:
        self.path = Path(directory) / JOURNAL_NAME

    def write(self, **event: object) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"time": datetime.now().isoformat(timespec="seconds"), **event}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def batches(self) -> list[BatchRecord]:
        """按时间顺序读出全部批次；损坏的行跳过。"""
        if not self.path.is_file():
            return []
        records: dict[str, BatchRecord] = {}
        order: list[str] = []
        with self.path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or not event.get("batch_id"):
                    continue
                batch_id = event["batch_id"]
                record = records.get(batch_id)
                if record is None:
                    record = records[batch_id] = BatchRecord(batch_id, str(event.get("time", "")), [])
                    order.append(batch_id)
                kind = event.get("event")
                if kind == "rename":
                    if event.get("status") == ActionStatus.DONE.value:
                        record.renamed.append((str(event.get("src")), str(event.get("dst"))))
                    else:
                        record.failed += 1
                elif kind == "batch_undone":
                    record.undone = True
        return [records[batch_id] for batch_id in order]

    def last_undoable(self) -> BatchRecord | None:
        """最近一个成功改过名、且还没有被撤销的批次。"""
        for record in reversed(self.batches()):
            if record.renamed and not record.undone:
                return record
        return None


@dataclass
class UndoResult:
    """一次撤销的结果。"""

    batch: BatchRecord | None
    restored: list[tuple[Path, Path]] = field(default_factory=list)  # (撤销前的路径, 恢复后的原路径)
    skipped: list[tuple[Path, str]] = field(default_factory=list)  # (路径, 未能恢复的原因)

    @property
    def summary(self) -> str:
        if self.batch is None:
            return "没有可以撤销的重命名记录"
        parts = [f"已恢复 {len(self.restored)} 个文件的原名"]
        if self.skipped:
            parts.append(f"{len(self.skipped)} 个无法恢复")
        return "，".join(parts)


def undo_last(journal_dir: Path) -> UndoResult:
    """撤销最近一次重命名：把该批次改过名的文件改回原名。"""
    journal = RenameJournal(journal_dir)
    batch = journal.last_undoable()
    if batch is None:
        return UndoResult(batch=None)
    result = UndoResult(batch=batch)
    for original_text, current_text in reversed(batch.renamed):  # 按执行的逆序恢复，互换文件名的情形也能还原
        original, current = Path(original_text), Path(current_text)
        reason = None
        if not current.is_file():
            reason = "文件已不存在（可能又被改名或移动）"
        elif _occupied(original, current):
            reason = f"原文件名「{original.name}」已被其他文件占用"
        else:
            reason = _rename(current, original)
            if reason is None:
                result.restored.append((current, original))
        if reason:
            result.skipped.append((current, reason))
        journal.write(
            event="undo", batch_id=batch.batch_id, status="ok" if reason is None else "skipped",
            src=str(current), dst=str(original), reason=reason or "",
        )
    journal.write(event="batch_undone", batch_id=batch.batch_id, restored=len(result.restored), skipped=len(result.skipped))
    log.info("撤销完成（批次 %s）：%s", batch.batch_id, result.summary)
    return result


# ---------- 导出 ----------


def export_results(items: Iterable[MatchItem], path: Path) -> int:
    """把匹配结果导出为 CSV（带 BOM，Excel 可直接打开），返回写入的行数。"""
    rows = []
    for item in items:
        status = "已重命名" if item.done else STATUS_LABELS[item.effective_status]
        best = item.best
        rows.append(
            [
                item.shot.index,
                item.shot.sheet,
                item.shot.cell or "",
                item.shot.target_name,
                status,
                "" if best is None or item.manual_file else best.confidence,
                "" if best is None else best.inliers,
                "" if best is None else f"{best.coverage:.0%}",
                str(item.matched_path or ""),
                item.planned_name or "",
                "；".join(item.issues + item.shot.warnings),
            ]
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["序号", "工作表", "单元格", "目标文件名", "状态", "置信度", "内点数", "覆盖率", "匹配文件", "计划文件名", "问题"])
        writer.writerows(rows)
    return len(rows)
