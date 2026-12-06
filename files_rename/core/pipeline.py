"""流程编排：读取 Excel → 扫描文件夹 → 提取特征 → 匹配 → 生成待人工确认的匹配结果。"""

from __future__ import annotations

import logging
import threading
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .excel import load_workbook_images
from .features import FeatureExtractor, Features
from .matcher import Matcher, MatchSettings, QueryResult
from .models import Candidate, MatchItem, MatchStatus, MediaFile
from .scanner import ScanResult, scan_media

log = logging.getLogger(__name__)

Progress = Callable[[str, int, int], None]  # 回调：(阶段说明, 已完成数, 总数)

MIN_QUERY_FEATURES = 8  # 截图的特征点少于此数时无法做几何验证


@dataclass
class PipelineOptions:
    name_column: str | int | None = None  # Excel 中目标文件名所在列（列号 / 字母 / 标题）；None 表示自动识别
    recursive: bool = True  # 是否扫描子文件夹
    include_hidden: bool = False  # 是否包含隐藏文件
    settings: MatchSettings = field(default_factory=MatchSettings)
    max_side: int = 1024  # 候选图片提取特征前的最长边
    query_max_side: int = 1600  # 截图提取特征前的最长边
    max_features: int = 1500  # 每张图片最多保留的特征点数
    workers: int | None = None  # 提取特征使用的线程数；None 表示自动
    cache_dir: Path | None = None  # 特征缓存目录；None 表示不缓存


@dataclass
class MatchRun:
    """一次匹配的完整结果。"""

    items: list[MatchItem]
    scan: ScanResult | None = None
    warnings: list[str] = field(default_factory=list)
    name_column: int | None = None
    name_column_reason: str = ""
    unreadable_files: list[Path] = field(default_factory=list)
    incomplete_files: list[Path] = field(default_factory=list)  # 被截断、只解出了部分内容的图片文件
    timings: dict[str, float] = field(default_factory=dict)
    cache_note: str = ""
    cancelled: bool = False

    def count(self, status: MatchStatus) -> int:
        return sum(1 for item in self.items if item.status is status)

    @property
    def selected(self) -> list[MatchItem]:
        return [item for item in self.items if item.included]


class _Stopwatch:
    def __init__(self) -> None:
        self.last = time.perf_counter()
        self.timings: dict[str, float] = {}

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.timings[name] = round(now - self.last, 3)
        self.last = now


def run_matching(
    excel_path: str | Path,
    media_dir: str | Path,
    options: PipelineOptions | None = None,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> MatchRun:
    """执行一次完整的匹配。不改动任何文件。

    Excel 文件无法读取时抛出 ExcelReadError；文件夹不存在时抛出 NotADirectoryError。
    """
    options = options or PipelineOptions()
    cancel = cancel or threading.Event()
    report: Progress = progress or (lambda *_args: None)
    watch = _Stopwatch()
    run = MatchRun(items=[])

    book = load_workbook_images(excel_path)
    run.warnings.extend(book.warnings)
    run.name_column = book.assign_target_names(options.name_column)
    run.name_column_reason = book.name_column_reason
    if run.name_column is None and book.images:
        run.warnings.append(book.name_column_reason)
    run.items = [MatchItem(shot=image) for image in book.images]
    items = run.items
    watch.lap("读取 Excel")
    if not items:
        run.timings = watch.timings
        return run

    report("扫描文件夹", 0, 0)
    run.scan = scan_media(media_dir, recursive=options.recursive, include_hidden=options.include_hidden)
    scan = run.scan
    if scan.unreadable:
        run.warnings.append(f"有 {len(scan.unreadable)} 个文件夹无法访问，已跳过：{_list_names(scan.unreadable, 3, scan.root)}。")
    if scan.videos:
        run.warnings.append(f"文件夹中有 {scan.videos} 个视频；视频匹配将在后续版本支持，本次已跳过。")
    watch.lap("扫描文件夹")
    if not scan.files:
        run.warnings.append("文件夹中没有找到图片文件。")
        run.timings = watch.timings
        return run

    extractor = FeatureExtractor(
        max_side=options.max_side,
        max_features=options.max_features,
        cache_dir=options.cache_dir,
        workers=options.workers,
    )

    queries: list[Features | None] = []
    for done, item in enumerate(items, start=1):
        features = extractor.extract_bytes(item.shot.data, max_side=options.query_max_side, name=f"Excel 第 {item.shot.index} 张截图")
        if features is None:
            item.status = MatchStatus.BAD_IMAGE
            item.issues.append("截图无法解码")
        elif features.count < MIN_QUERY_FEATURES:
            item.status = MatchStatus.BAD_IMAGE
            item.issues.append(f"截图特征点太少（{features.count} 个），无法可靠匹配")
        if features is not None and features.incomplete:
            item.issues.append("截图文件不完整，已按能读出的部分处理")
        queries.append(features)
        report("提取截图特征", done, len(items))
    watch.lap("提取截图特征")
    if cancel.is_set():
        run.cancelled, run.timings = True, watch.timings
        return run

    report("提取文件特征", 0, len(scan.files))
    features_by_path = extractor.extract_files(
        scan.files, progress=lambda done, total: report("提取文件特征", done, total), cancel=cancel
    )
    if cancel.is_set():
        run.cancelled, run.timings = True, watch.timings
        return run
    candidates = [media for media in scan.files if features_by_path.get(media.path) is not None]
    run.unreadable_files = [media.path for media in scan.files if features_by_path.get(media.path) is None]
    if run.unreadable_files:
        run.warnings.append(
            f"有 {len(run.unreadable_files)} 个图片文件无法读取或解码，已跳过：{_list_names(run.unreadable_files, 5, scan.root)}。"
        )
    run.incomplete_files = [media.path for media in candidates if features_by_path[media.path].incomplete]
    if run.incomplete_files:
        run.warnings.append(
            f"有 {len(run.incomplete_files)} 个图片文件不完整（可能是拷贝或下载中断），已按能读出的部分处理："
            f"{_list_names(run.incomplete_files, 5, scan.root)}。"
        )
    if extractor.cache_hits:
        total = extractor.cache_hits + extractor.cache_misses
        run.cache_note = f"特征缓存命中 {extractor.cache_hits}/{total}"
    watch.lap("提取文件特征")

    active = [i for i, features in enumerate(queries) if features is not None and features.count >= MIN_QUERY_FEATURES]
    if candidates and active:
        report("匹配", 0, len(active))
        matcher = Matcher(options.settings)
        results = matcher.match_all(
            [queries[i] for i in active],
            [features_by_path[media.path] for media in candidates],
            progress=lambda done, total: report("匹配", done, total),
            cancel=cancel,
        )
        if cancel.is_set():
            run.cancelled, run.timings = True, watch.timings
            return run
        for index, result in zip(active, results):
            _fill_item(items[index], result, candidates, matcher)
    watch.lap("匹配")

    mark_conflicts(items)
    run.timings = watch.timings
    return run


def _fill_item(item: MatchItem, result: QueryResult, candidates: list[MediaFile], matcher: Matcher) -> None:
    """把一张截图的匹配得分写进结果行，并确定状态、默认是否勾选。"""
    scores = [
        Candidate(file=candidates[score.index], inliers=score.inliers, good=score.good, coverage=score.coverage, confidence=score.confidence)
        for score in result.scores
    ]
    item.best = scores[0] if scores else None
    item.alternatives = scores[1:]

    if not scores:
        item.status = MatchStatus.UNMATCHED
    elif matcher.is_ambiguous(result):
        item.status = MatchStatus.AMBIGUOUS
        close = [candidate for candidate in item.alternatives if candidate.inliers >= matcher.settings.ambiguity_ratio * item.best.inliers]
        names = "、".join(candidate.file.path.name for candidate in close)
        item.issues.append(f"有 {len(close) + 1} 个候选文件得分接近：{item.best.file.path.name}、{names}")
    elif matcher.is_confident(result.scores[0]):
        item.status = MatchStatus.MATCHED
        similar = [candidate for candidate in item.alternatives if matcher.is_confident(candidate)]
        if similar:
            names = "、".join(f"{candidate.file.path.name}（{candidate.confidence:.0f} 分）" for candidate in similar)
            item.issues.append(f"另有内容相似的文件：{names}，请核对预览")
    else:
        item.status = MatchStatus.LOW

    if not item.shot.target_name.strip():
        item.issues.append("缺少目标文件名")
    item.included = item.status is MatchStatus.MATCHED and bool(item.shot.target_name.strip())


_CONFLICT_ISSUE_PREFIXES = ("同一文件", "目标文件名与第")


def mark_conflicts(items: list[MatchItem]) -> None:
    """标记跨行的问题。可以重复调用，每次按当前的勾选状态重新计算。

    - 多条记录匹配到同一个文件：一个文件只能改一次名。同时勾选了多条时只保留置信度最高的一条，
      其余取消勾选，并在说明里指明文件归哪一条使用；
    - 多条勾选的记录目标文件名相同：提示重名（执行时按重名策略加序号或跳过）。
    """
    for item in items:
        item.issues = [text for text in item.issues if not text.startswith(_CONFLICT_ISSUE_PREFIXES)]

    by_file: dict[Path, list[MatchItem]] = defaultdict(list)
    by_name: dict[str, list[MatchItem]] = defaultdict(list)
    for item in items:
        if item.done:
            continue
        path = item.matched_path
        # 置信度低的行，它的最佳候选基本是随机的，不参与「同一个文件」的判断，除非用户勾选了它
        trusted = item.effective_status in (MatchStatus.MATCHED, MatchStatus.AMBIGUOUS, MatchStatus.MANUAL)
        if path is not None and (item.included or trusted):
            by_file[path].append(item)
        key = _name_key(item.shot.target_name)
        if key and item.included:
            by_name[key].append(item)

    def numbers(rows: list[MatchItem]) -> str:
        return "、".join(str(row.shot.index) for row in rows)

    for group in by_file.values():
        if len(group) < 2:
            continue
        selected = [item for item in group if item.included]
        if len(selected) > 1:
            keep = max(selected, key=lambda item: (item.confidence or 0.0, -item.shot.index))
            for item in selected:
                if item is not keep:
                    item.included = False
            selected = [keep]
        for item in group:
            others = [row for row in group if row is not item]
            if item in selected:
                item.issues.append(f"同一文件也是第 {numbers(others)} 条记录的匹配结果，请核对")
            elif selected:
                item.issues.append(f"同一文件已由第 {numbers(selected)} 条记录使用")
            else:
                item.issues.append(f"同一文件也被第 {numbers(others)} 条记录匹配，请只勾选其中一条")
    for group in by_name.values():
        if len(group) > 1:
            for item in group:
                others = [row for row in group if row is not item]
                item.issues.append(f"目标文件名与第 {numbers(others)} 条记录重复")


def _list_names(entries, limit: int, root: Path | None = None) -> str:
    """把一组文件或文件夹写成简短的说明：相对 root 显示，最多列出 limit 个，其余用数量概括。"""
    shown = []
    for entry in entries[:limit]:
        if root is not None:
            try:
                entry = Path(entry).relative_to(root)
            except ValueError:
                entry = Path(entry).name
        shown.append(str(entry))
    return "、".join(shown) + (f" 等 {len(entries)} 个" if len(entries) > limit else "")


def _name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).strip().casefold()
