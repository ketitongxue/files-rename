"""重命名的测试：计划生成、重名处理、执行、日志、撤销、导出。"""

from __future__ import annotations

import csv
import json
import sys

import pytest

import helpers as h
from files_rename.core.models import EmbeddedImage, MatchItem
from files_rename.core.renamer import (
    ActionStatus,
    ConflictPolicy,
    RenameJournal,
    apply_plan,
    build_plan,
    export_results,
    undo_last,
)


def touch(path, content=b"x"):
    path.write_bytes(content)
    return path


def plan_one(tmp_path, files, target, **kwargs):
    for name in files:
        touch(tmp_path / name)
    item = h.make_item(tmp_path / files[0], target)
    action = build_plan([item], **kwargs)[0]
    return item, action


def statuses(actions):
    return [action.status for action in actions]


# ---------- 计划 ----------


def test_plan_keeps_original_extension(tmp_path):
    item, action = plan_one(tmp_path, ["IMG_0001.JPG"], "张三")
    assert (action.src.name, action.dst.name, action.status) == ("IMG_0001.JPG", "张三.JPG", ActionStatus.READY)
    assert item.planned_name == "张三.JPG"


def test_plan_replaces_extension_written_in_target(tmp_path):
    _, action = plan_one(tmp_path, ["IMG_0001.jpg"], "张三.png")
    assert action.dst.name == "张三.jpg"
    assert action.notes == ["目标文件名的扩展名「.png」与原文件「.jpg」不同，已保留原扩展名"]


def test_plan_only_covers_included_items(tmp_path):
    a, b, c = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg"), touch(tmp_path / "c.jpg")
    skipped = h.make_item(a, "甲", included=False)
    done = h.make_item(b, "乙")
    done.renamed_to = b
    included = h.make_item(c, "丙")
    actions = build_plan([skipped, done, included])
    assert [action.src for action in actions] == [c]


def test_plan_skips_items_without_file_or_name(tmp_path):
    src = touch(tmp_path / "a.jpg")
    no_name = h.make_item(src, "  ")
    no_file = h.make_item(None, "乙")
    actions = build_plan([no_name, no_file])
    assert statuses(actions) == [ActionStatus.SKIP, ActionStatus.SKIP]
    assert [action.reason for action in actions] == ["缺少目标文件名", "没有匹配的文件"]


def test_noop_when_file_already_has_target_name(tmp_path):
    src = touch(tmp_path / "张三.jpg")
    item = h.make_item(src, "张三.jpg")
    action = build_plan([item])[0]
    assert action.status is ActionStatus.NOOP and action.dst == action.src
    result = apply_plan([action], tmp_path / "logs")
    assert result.renamed == [] and result.noop == [action]
    assert src.exists() and not (tmp_path / "logs").exists()


def test_case_only_rename_is_allowed(tmp_path):
    src = touch(tmp_path / "photo.jpg")
    item = h.make_item(src, "PHOTO")
    action = build_plan([item])[0]
    assert action.status is ActionStatus.READY and action.dst.name == "PHOTO.jpg"
    apply_plan([action], tmp_path / "logs")
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".jpg"] == ["PHOTO.jpg"]


def test_conflict_with_existing_file_gets_suffix(tmp_path):
    src = touch(tmp_path / "IMG_0001.jpg")
    existing = touch(tmp_path / "张三.jpg", b"existing")
    item = h.make_item(src, "张三")
    action = build_plan([item])[0]
    assert action.dst.name == "张三 (1).jpg"
    assert action.notes == ["目标文件名「张三.jpg」已被占用，改为「张三 (1).jpg」"]
    assert item.planned_name == "张三 (1).jpg"

    apply_plan([action], tmp_path / "logs")
    assert existing.read_bytes() == b"existing" and (tmp_path / "张三 (1).jpg").exists()


def test_conflict_policy_skip(tmp_path):
    src = touch(tmp_path / "IMG_0001.jpg")
    touch(tmp_path / "张三.jpg", b"existing")
    item = h.make_item(src, "张三")
    action = build_plan([item], ConflictPolicy.SKIP)[0]
    assert action.status is ActionStatus.SKIP
    assert action.reason == "目标文件名「张三.jpg」已被占用"
    assert item.planned_name is None


def test_suffix_skips_numbers_already_taken(tmp_path):
    src = touch(tmp_path / "IMG_0001.jpg")
    touch(tmp_path / "张三.jpg")
    touch(tmp_path / "张三 (1).jpg")
    item = h.make_item(src, "张三")
    assert build_plan([item])[0].dst.name == "张三 (2).jpg"


def test_duplicate_targets_inside_one_plan(tmp_path):
    a, b, c = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg"), touch(tmp_path / "c.jpg")
    items = [h.make_item(a, "合影"), h.make_item(b, "合影"), h.make_item(c, "合影")]
    actions = build_plan(items)
    assert [action.dst.name for action in actions] == ["合影.jpg", "合影 (1).jpg", "合影 (2).jpg"]
    assert [item.planned_name for item in items] == ["合影.jpg", "合影 (1).jpg", "合影 (2).jpg"]


def test_duplicate_targets_with_skip_policy_keeps_only_the_first(tmp_path):
    a, b = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg")
    actions = build_plan([h.make_item(a, "合影"), h.make_item(b, "合影")], ConflictPolicy.SKIP)
    assert statuses(actions) == [ActionStatus.READY, ActionStatus.SKIP]


def test_name_comparison_ignores_case(tmp_path):
    src = touch(tmp_path / "IMG_0001.jpg")
    touch(tmp_path / "ABC.JPG")
    assert build_plan([h.make_item(src, "abc")])[0].dst.name == "abc (1).jpg"


@pytest.mark.skipif(sys.platform.startswith("win"), reason="Windows 的文件系统把 é 的两种写法当成两个不同的名字，不会互相占用")
def test_name_comparison_ignores_unicode_form(tmp_path):
    """macOS 的文件系统把 é 的两种写法（单个字符，或 e 加组合重音符）当成同一个名字，所以算重名。"""
    src = touch(tmp_path / "IMG_0002.jpg")
    touch(tmp_path / "cafe\u0301.jpg")  # 磁盘上的 é 是「e + 组合重音符」（NFD）
    action = build_plan([h.make_item(src, "caf\u00e9")])[0]  # Excel 里的 é 是单个字符（NFC）
    assert action.dst.name == "caf\u00e9 (1).jpg"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="只有 Windows 的文件系统区分 é 的两种写法")
def test_unicode_forms_are_different_names_on_windows(tmp_path):
    """Windows 上「café.jpg」不会被「cafe + 组合重音符.jpg」占用，直接用目标文件名，不加序号。"""
    src = touch(tmp_path / "IMG_0002.jpg")
    touch(tmp_path / "cafe\u0301.jpg")
    action = build_plan([h.make_item(src, "caf\u00e9")])[0]
    assert action.dst.name == "caf\u00e9.jpg"


def test_same_source_cannot_be_renamed_twice(tmp_path):
    src = touch(tmp_path / "a.jpg")
    other = touch(tmp_path / "b.jpg")
    actions = build_plan([h.make_item(src, "甲"), h.make_item(src, "乙"), h.make_item(other, "丙")])
    assert statuses(actions) == [ActionStatus.READY, ActionStatus.SKIP, ActionStatus.READY]
    assert actions[1].reason == "同一个文件被多条记录选中，只能改一次名"


def test_invalid_characters_are_noted(tmp_path):
    src = touch(tmp_path / "IMG_0001.jpg")
    item = h.make_item(src, '张三: 2024/01')
    action = build_plan([item])[0]
    assert action.dst.name == "张三_ 2024_01.jpg"
    assert any("不允许的字符" in note for note in action.notes)


# ---------- 执行 ----------


def test_apply_plan_renames_files_and_records_journal(tmp_path):
    a, b = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg")
    items = [h.make_item(a, "张三"), h.make_item(b, "李四")]
    actions = build_plan(items)
    result = apply_plan(actions, tmp_path / "logs")

    assert result.summary == "成功改名 2 个"
    assert statuses(result.renamed) == [ActionStatus.DONE, ActionStatus.DONE]
    assert all(item.done for item in items)
    assert not a.exists() and not b.exists()
    assert (tmp_path / "张三.jpg").read_bytes() == b"x" and (tmp_path / "李四.jpg").exists()

    events = [json.loads(line) for line in (tmp_path / "logs" / "renames.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events] == ["batch_start", "rename", "rename", "batch_end"]
    assert all(event["batch_id"] == result.batch_id for event in events)
    assert [(event["src"], event["dst"], event["status"]) for event in events[1:3]] == [
        (str(a), str(tmp_path / "张三.jpg"), "done"),
        (str(b), str(tmp_path / "李四.jpg"), "done"),
    ]


def test_apply_plan_reports_failures_without_stopping(tmp_path):
    a = touch(tmp_path / "a.jpg")
    b = touch(tmp_path / "b.jpg")
    c = touch(tmp_path / "c.jpg")
    items = [h.make_item(a, "甲"), h.make_item(b, "乙"), h.make_item(c, "丙")]
    actions = build_plan(items)
    a.unlink()  # 计划生成后文件被移走
    touch(tmp_path / "乙.jpg", b"other")  # 目标名被别的文件占用
    result = apply_plan(actions, tmp_path / "logs")

    assert result.summary == "成功改名 1 个，失败 2 个"
    assert [action.reason for action in result.failed] == [
        "源文件不存在（可能已被移动或改名）",
        "目标文件名「乙.jpg」已被其他文件占用",
    ]
    assert not any(item.done for item in items[:2]) and items[2].done
    assert (tmp_path / "乙.jpg").read_bytes() == b"other" and b.exists() and (tmp_path / "丙.jpg").exists()


def test_apply_plan_with_nothing_to_do_writes_no_journal(tmp_path):
    result = apply_plan([], tmp_path / "logs")
    assert result.summary == "成功改名 0 个"
    assert not (tmp_path / "logs").exists()


# ---------- 撤销 ----------


def test_undo_restores_original_names(tmp_path):
    a, b = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg")
    apply_plan(build_plan([h.make_item(a, "张三 (1)"), h.make_item(b, "李四")]), tmp_path / "logs")

    result = undo_last(tmp_path / "logs")
    assert result.batch is not None
    assert result.summary == "已恢复 2 个文件的原名"
    assert result.restored == [(tmp_path / "李四.jpg", b), (tmp_path / "张三 (1).jpg", a)]  # 逆序恢复
    assert a.read_bytes() == b"x" and b.exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["a.jpg", "b.jpg"]


def test_undo_happens_once_per_batch(tmp_path):
    a = touch(tmp_path / "a.jpg")
    apply_plan(build_plan([h.make_item(a, "张三")]), tmp_path / "logs")
    assert undo_last(tmp_path / "logs").restored
    again = undo_last(tmp_path / "logs")
    assert again.batch is None and again.restored == []
    assert again.summary == "没有可以撤销的重命名记录"


def test_undo_only_touches_the_latest_batch(tmp_path):
    a, b = touch(tmp_path / "a.jpg"), touch(tmp_path / "b.jpg")
    apply_plan(build_plan([h.make_item(a, "张三")]), tmp_path / "logs")
    apply_plan(build_plan([h.make_item(b, "李四")]), tmp_path / "logs")

    assert undo_last(tmp_path / "logs").restored == [(tmp_path / "李四.jpg", b)]
    assert (tmp_path / "张三.jpg").exists() and not a.exists()
    assert undo_last(tmp_path / "logs").restored == [(tmp_path / "张三.jpg", a)]


def test_undo_skips_files_that_cannot_be_restored(tmp_path):
    a = touch(tmp_path / "a.jpg")
    b = touch(tmp_path / "b.jpg")
    c = touch(tmp_path / "c.jpg")
    apply_plan(build_plan([h.make_item(a, "甲"), h.make_item(b, "乙"), h.make_item(c, "丙")]), tmp_path / "logs")

    (tmp_path / "乙.jpg").unlink()  # 文件又被动过
    touch(tmp_path / "a.jpg", b"new")  # 原名被新文件占用
    result = undo_last(tmp_path / "logs")

    assert result.restored == [(tmp_path / "丙.jpg", c)]
    assert result.skipped == [
        (tmp_path / "乙.jpg", "文件已不存在（可能又被改名或移动）"),
        (tmp_path / "甲.jpg", "原文件名「a.jpg」已被其他文件占用"),
    ]
    assert (tmp_path / "a.jpg").read_bytes() == b"new" and (tmp_path / "甲.jpg").exists()
    assert result.summary == "已恢复 1 个文件的原名，2 个无法恢复"


def test_undo_survives_a_corrupt_journal_line(tmp_path):
    a = touch(tmp_path / "a.jpg")
    apply_plan(build_plan([h.make_item(a, "张三")]), tmp_path / "logs")
    journal = tmp_path / "logs" / "renames.jsonl"
    journal.write_text("{not json\n" + journal.read_text(encoding="utf-8"), encoding="utf-8")
    assert undo_last(tmp_path / "logs").restored == [(tmp_path / "张三.jpg", a)]


def test_journal_ignores_foreign_events(tmp_path):
    journal = RenameJournal(tmp_path)
    journal.write(event="batch_start", batch_id="b1")
    journal.write(event="rename", batch_id="b1", status="failed", src="x", dst="y", reason="boom")
    journal.write(event="rename", batch_id="b1", status="done", src=str(tmp_path / "a"), dst=str(tmp_path / "b"))
    journal.write(event="noise")
    record = journal.last_undoable()
    assert (record.batch_id, record.failed, record.renamed, record.undone) == ("b1", 1, [(str(tmp_path / "a"), str(tmp_path / "b"))], False)


# ---------- 导出 ----------


def test_export_results_writes_csv(tmp_path):
    item = h.make_item(tmp_path / "a.jpg", "张三", confidence=93.5)
    item.issues.append("另有内容相似的文件")
    item.shot.cell = "B2"
    plain = MatchItem(shot=EmbeddedImage(index=2, sheet="名单", data=b"", source="xl/media/image2.png", fmt="png"))
    target = tmp_path / "out" / "结果.csv"
    assert export_results([item, plain], target) == 2

    with target.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:6] == ["序号", "工作表", "单元格", "目标文件名", "状态", "置信度"]
    assert rows[1][2:8] == ["B2", "张三", "已匹配", "93.5", "50", "50%"]
    assert rows[1][8] == str(tmp_path / "a.jpg") and rows[1][10] == "另有内容相似的文件"
    assert rows[2][4] == "未找到"
