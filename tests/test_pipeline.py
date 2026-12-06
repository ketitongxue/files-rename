"""端到端测试：从 Excel 和文件夹出发，走完匹配 → 确认 → 重命名 → 撤销的完整流程。"""

from __future__ import annotations

import re
import threading

import pytest

import helpers as h
import scenario
from files_rename.core.excel import ExcelReadError
from files_rename.core.pipeline import MatchRun, PipelineOptions, run_matching
from files_rename.core.renamer import apply_plan, build_plan, undo_last
from files_rename.core.matcher import MatchSettings
from files_rename.core.models import MatchStatus
from openpyxl import Workbook

ROW_NAMES = [name or "(空)" for _, name in scenario.ROWS]


def by_name(run: MatchRun, name: str):
    """按目标文件名取结果行；名称重复时取第一行。"""
    return next(item for item in run.items if item.shot.target_name == name or (not name and not item.shot.target_name))


def run(excel, folder, **kwargs):
    return run_matching(excel, folder, PipelineOptions(**kwargs))


# ---------- 匹配 ----------


def test_run_identifies_files_and_flags_problems(scene):
    excel, folder = scene
    result = run(excel, folder)
    folder_prefix = str(folder)

    assert result.cancelled is False
    assert result.name_column == 3 and "目标文件名" in result.name_column_reason
    assert [item.shot.target_name for item in result.items] == [name for _, name in scenario.ROWS]

    zhang, li, blank, wang = (by_name(result, name) for name in ("张三", "李四", "", "王五"))
    assert zhang.status is MatchStatus.MATCHED and zhang.matched_path.name == "IMG_0001.jpg"
    assert zhang.best.confidence > 85 and zhang.best.inliers > 40
    assert li.status is MatchStatus.MATCHED and li.matched_path.name == "IMG_0002.jpg"
    assert wang.status is MatchStatus.MATCHED
    assert str(wang.matched_path).startswith(folder_prefix) and wang.matched_path.parent.name == "旅行"

    assert blank.status is MatchStatus.MATCHED and blank.included is False
    assert "缺少目标文件名" in blank.issues

    zhaos = [item for item in result.items if item.shot.target_name == "赵六"]
    assert len(zhaos) == 2 and all(item.status is MatchStatus.MATCHED and item.included for item in zhaos)
    assert "目标文件名与第 6 条记录重复" in zhaos[0].issues
    assert "目标文件名与第 5 条记录重复" in zhaos[1].issues
    assert {item.matched_path.name for item in zhaos} == {"IMG_0004.jpg", "IMG_0005.jpg"}

    sun = by_name(result, "孙七")
    assert sun.status in (MatchStatus.LOW, MatchStatus.UNMATCHED) and sun.included is False

    zhou = by_name(result, "周八")
    assert zhou.status is MatchStatus.MATCHED and zhou.matched_path == zhang.matched_path
    # 同一个文件被两条记录匹配：只保留靠前的一条，另一条取消勾选并说明原因
    assert (zhang.included, zhou.included) == (True, False)
    assert "同一文件也是第 8 条记录的匹配结果，请核对" in zhang.issues
    assert zhou.issues == ["同一文件已由第 1 条记录使用"]

    wu = by_name(result, "吴九")
    assert wu.status is MatchStatus.BAD_IMAGE and "特征点太少" in wu.issues[0]

    assert result.scan.videos == 1 and result.scan.others == 1
    assert [path.name for path in result.unreadable_files] == ["IMG_9999.jpg"]
    assert any("1 个图片文件无法读取或解码" in warning for warning in result.warnings)
    assert any("1 个视频" in warning for warning in result.warnings)
    assert set(result.timings) >= {"读取 Excel", "扫描文件夹", "提取截图特征", "提取文件特征", "匹配"}


def test_runs_are_deterministic(scene):
    excel, folder = scene
    first, second = run(excel, folder), run(excel, folder)
    assert [(i.status, i.matched_path) for i in first.items] == [(i.status, i.matched_path) for i in second.items]
    assert [i.best.confidence if i.best else None for i in first.items] == [i.best.confidence if i.best else None for i in second.items]


def test_feature_cache_speeds_up_repeated_runs(scene, tmp_path):
    excel, folder = scene
    options = PipelineOptions(cache_dir=tmp_path / "cache", workers=1)
    first = run_matching(excel, folder, options)
    second = run_matching(excel, folder, options)
    assert first.cache_note == "" and second.cache_note.startswith("特征缓存命中 10/11")  # 损坏的文件无法缓存
    assert second.timings["提取文件特征"] < first.timings["提取文件特征"]
    assert [(i.status, i.matched_path) for i in first.items] == [(i.status, i.matched_path) for i in second.items]


def test_incomplete_photo_is_still_matched_and_reported(scene, tmp_path):
    """拷贝或下载中断的照片只保留了前半段：仍然尽量匹配，同时提示用户文件不完整（命中缓存时也提示）。"""
    excel, folder = scene
    truncated = folder / "IMG_0001.jpg"
    data = truncated.read_bytes()
    truncated.write_bytes(data[: len(data) // 2])
    options = PipelineOptions(cache_dir=tmp_path / "cache", workers=1)
    result = run_matching(excel, folder, options)

    zhang = by_name(result, "张三")
    assert zhang.status is MatchStatus.MATCHED and zhang.matched_path.name == "IMG_0001.jpg" and zhang.confidence > 80
    assert result.incomplete_files == [truncated]
    assert any("1 个图片文件不完整" in warning and "IMG_0001.jpg" in warning for warning in result.warnings)

    cached = run_matching(excel, folder, options)
    assert cached.incomplete_files == [truncated]
    assert any("1 个图片文件不完整" in warning for warning in cached.warnings)


def test_unreadable_warning_names_the_files(scene):
    excel, folder = scene
    result = run(excel, folder)
    unreadable = next(warning for warning in result.warnings if "无法读取或解码" in warning)
    assert "IMG_9999.jpg" in unreadable
    assert result.incomplete_files == []


def test_progress_is_reported_per_stage(scene):
    excel, folder = scene
    calls = []
    run_matching(excel, folder, PipelineOptions(), progress=lambda stage, done, total: calls.append((stage, done, total)))
    stages = [stage for stage, _, _ in calls]
    assert stages[0] == "扫描文件夹"
    counts = {stage: [done for s, done, _ in calls if s == stage] for stage in set(stages)}
    assert counts["提取截图特征"] == list(range(1, len(scenario.ROWS) + 1))
    assert counts["提取文件特征"][0] == 0 and counts["提取文件特征"][-1] == 11
    assert counts["匹配"][-1] == len(scenario.ROWS) - 1  # 纯色截图不参与匹配


def test_cancellation_stops_early(scene):
    excel, folder = scene
    cancel = threading.Event()

    def progress(stage, done, total):
        if stage == "提取文件特征" and done >= 1:
            cancel.set()

    result = run_matching(excel, folder, PipelineOptions(workers=1), progress=progress, cancel=cancel)
    assert result.cancelled is True
    assert len(result.items) == len(scenario.ROWS)  # 已读到的截图仍在，但都没有匹配结果
    assert all(item.best is None and not item.included for item in result.items)
    assert not any(item.status is MatchStatus.MATCHED for item in result.items)


def test_name_column_can_be_chosen_explicitly(scene):
    excel, folder = scene
    result = run(excel, folder, name_column="A")
    assert result.name_column == 1
    assert [item.shot.target_name for item in result.items] == [str(i) for i in range(1, len(scenario.ROWS) + 1)]
    assert all(item.shot.name_cell.startswith("A") for item in result.items)


def test_recursive_option(scene):
    excel, folder = scene
    assert len(run(excel, folder, recursive=False).scan.files) == 9  # 8 张正常图片 + 1 个损坏的 .jpg
    assert len(run(excel, folder).scan.files) == 11  # 再加上子文件夹里的 2 张


def test_confidence_threshold_changes_what_is_preselected(scene):
    excel, folder = scene
    result = run(excel, folder, settings=MatchSettings(confidence_threshold=101))
    assert result.count(MatchStatus.LOW) == 8 and not result.selected  # 7 行本已匹配 + 1 行本就置信度低


def test_folder_without_images(scene, tmp_path):
    excel, _ = scene
    empty = tmp_path / "空文件夹"
    empty.mkdir()
    result = run(excel, empty)
    assert result.items and all(item.status is MatchStatus.UNMATCHED for item in result.items)
    assert "文件夹中没有找到图片文件。" in result.warnings


def test_missing_inputs_raise(scene, tmp_path):
    excel, folder = scene
    with pytest.raises(NotADirectoryError):
        run(excel, tmp_path / "不存在")
    with pytest.raises(ExcelReadError):
        run(tmp_path / "不存在.xlsx", folder)


def test_excel_without_images(tmp_path):
    excel = tmp_path / "无图.xlsx"
    Workbook().save(excel)
    result = run(excel, tmp_path)
    assert result.items == [] and result.scan is None
    assert result.warnings == ["Excel 中没有找到内嵌图片。"]


def test_undecodable_screenshot_is_reported(tmp_path):
    """截图文件本身损坏时，这一行标记为无法识别，其余行照常匹配。"""
    import test_excel

    folder = tmp_path / "照片"
    folder.mkdir()
    photo = h.synth_photo(31, 320, 240, details=60)
    (folder / "a.jpg").write_bytes(h.encode(photo, ".jpg"))
    good = ("image1.png", h.tiny_png(32))
    cells = [
        h.s_cell("A1", "名称"),
        h.s_cell("A2", "可用"),
        ("B2", '<c r="B2" t="e" vm="1"><v>#VALUE!</v></c>'),
        h.s_cell("A3", "损坏"),
        ("B3", '<c r="B3" t="e" vm="2"><v>#VALUE!</v></c>'),
    ]
    parts = test_excel.excel365_parts(cells)
    parts["xl/media/image1.png"] = h.encode(h.scale(photo, 0.5), ".png")
    parts["xl/media/image2.jpeg"] = b"\xff\xd8\xff\xe0" + b"\x00" * 64  # 文件头是 JPEG，内容损坏
    excel = tmp_path / "test.xlsx"
    excel.write_bytes(h.build_xlsx(parts))

    result = run(excel, folder)
    assert [(item.shot.target_name, item.status) for item in result.items] == [
        ("可用", MatchStatus.MATCHED),
        ("损坏", MatchStatus.BAD_IMAGE),
    ]
    assert result.items[0].matched_path.name == "a.jpg" and result.items[0].included
    assert result.items[1].issues == ["截图无法解码"]


def test_incell_excel_matches_folder_images(tmp_path):
    """Excel 365「置于单元格内」的图片同样能走完匹配流程。"""
    import test_excel

    folder = tmp_path / "照片"
    folder.mkdir()
    for i in (1, 2):
        (folder / f"IMG_000{i}.jpg").write_bytes(h.encode(h.synth_photo(40 + i, 640, 480), ".jpg"))
    parts = test_excel.excel365_parts(test_excel.incell_cells())
    parts["xl/media/image1.png"] = h.encode(h.scale(h.synth_photo(41, 640, 480), 0.4), ".png")
    parts["xl/media/image2.jpeg"] = h.encode(h.crop(h.synth_photo(42, 640, 480), 0.2, 0.2, 0.6, 0.6), ".jpg")
    excel = tmp_path / "test.xlsx"
    excel.write_bytes(h.build_xlsx(parts))

    result = run(excel, folder)
    assert [(i.shot.target_name, i.matched_path.name) for i in result.items] == [
        ("张三", "IMG_0001.jpg"),
        ("李四", "IMG_0002.jpg"),
    ]
    assert all(item.status is MatchStatus.MATCHED and item.included for item in result.items)


# ---------- 重命名 ----------


def test_plan_rename_and_undo_round_trip(scene, tmp_path):
    excel, folder = scene
    result = run(excel, folder)
    logs = tmp_path / "logs"

    plan = build_plan(result.selected)
    assert [(a.src.name, a.dst.name, a.status.value) for a in plan] == [
        ("IMG_0001.jpg", "张三.jpg", "ready"),
        ("IMG_0002.jpg", "李四.jpg", "ready"),
        ("IMG_0101.jpg", "王五.jpg", "ready"),
        ("IMG_0004.jpg", "赵六.jpg", "ready"),
        ("IMG_0005.jpg", "赵六 (1).jpg", "ready"),
    ]
    assert not (folder / "李四.jpg").exists()  # 生成计划不会改动文件

    batch = apply_plan(plan, logs)
    assert batch.summary == "成功改名 5 个"
    assert (folder / "张三.jpg").exists() and (folder / "李四.jpg").exists()
    assert (folder / "旅行" / "王五.jpg").exists()
    assert (folder / "赵六.jpg").exists() and (folder / "赵六 (1).jpg").exists()
    assert not (folder / "IMG_0002.jpg").exists()
    assert sum(item.done for item in result.items) == 5
    assert by_name(result, "张三").renamed_to == folder / "张三.jpg"

    undo = undo_last(logs)
    assert undo.summary == "已恢复 5 个文件的原名"
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.jpg")) == sorted(
        [*scenario.TOP_PHOTOS, *("旅行/" + name for name in scenario.SUB_PHOTOS), "IMG_9999.jpg"]
    )


def test_conflict_notes_follow_the_current_selection(scene):
    """冲突说明随勾选状态变化：取消其中一条后，另一条不再提示重名。"""
    from files_rename.core.pipeline import mark_conflicts

    excel, folder = scene
    result = run(excel, folder)
    zhaos = [item for item in result.items if item.shot.target_name == "赵六"]
    zhaos[1].included = False
    mark_conflicts(result.items)
    assert not any("目标文件名" in text for text in zhaos[0].issues)
    assert mark_conflicts(result.items) is None and len(zhaos[0].issues) == 0  # 重复调用不会叠加说明
    zhaos[1].included = True
    mark_conflicts(result.items)
    assert "目标文件名与第 6 条记录重复" in zhaos[0].issues


def test_renaming_keeps_original_extension(scene):
    excel, folder = scene
    result = run(excel, folder)
    for item in result.items:
        item.shot.target_name += ".png"  # 目标文件名里写了另一种扩展名
    plan = build_plan(result.selected)
    assert all(action.dst.suffix == ".jpg" for action in plan)
    assert all(any("保留原扩展名" in note for note in action.notes) for action in plan)


def test_duplicate_target_names_get_suffixes(scene, tmp_path):
    excel, folder = scene
    result = run(excel, folder)
    plan = {action.src.name: action.dst.name for action in build_plan(result.selected)}
    assert plan["IMG_0004.jpg"] == "赵六.jpg" and plan["IMG_0005.jpg"] == "赵六 (1).jpg"
