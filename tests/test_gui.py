"""图形界面的测试：用真实的 Tk 窗口驱动完整流程（没有图形环境时自动跳过）。"""

from __future__ import annotations

import csv
import threading
import time
import tkinter as tk
from pathlib import Path

import pytest
from openpyxl import Workbook

import scenario
from files_rename.core.models import MatchStatus
from files_rename.core.pipeline import MatchRun
from files_rename.gui import main_window as main_window_module
from files_rename.gui.dialogs import PlanDialog
from files_rename.gui.main_window import MainWindow


def pump(app, predicate, timeout=60.0) -> None:
    """反复处理界面事件直到条件满足：后台任务的结果要靠事件循环送回界面线程。"""
    deadline = time.time() + timeout
    while not predicate():
        app.update()
        if time.time() > deadline:
            raise TimeoutError("等待界面操作超时")
        time.sleep(0.01)
    app.update()


def state(widget) -> str:
    """控件的当前状态。cget() 返回的是 Tcl 对象，比较前要转成字符串。"""
    return str(widget.cget("state"))


def row(app, item):
    return app.tree.item(f"row{item.shot.index}", "values")


def confident(values, status="已匹配") -> bool:
    """结果行是不是「status」这个状态，并且置信度在 95 分以上。

    不比较具体的分数：不同系统上 OpenCV 的计算结果有个位数的差异（同一个场景在 macOS 上是 99，
    在 Windows 上可能是 98）。
    """
    return values[4] == status and values[5].isdigit() and int(values[5]) >= 95


def by_name(app, name):
    return next(item for item in app.items if item.shot.target_name == name)


def match_all(app, excel, folder):
    """在界面里走完「选择文件 + 开始匹配」，返回结果行。"""
    app.excel_var.set(str(excel))
    app.folder_var.set(str(folder))
    assert app.start_matching() is True
    pump(app, lambda: not app.worker.busy)
    return app.items


def close(app) -> None:
    app.worker.shutdown()
    app.destroy()


@pytest.fixture(scope="session")
def window(tmp_path_factory):
    """整个测试会话只创建这一个窗口。

    同一个进程里反复创建、销毁 Tk 窗口会让事件循环卡死（tkinter 的已知限制），
    所以各测试共用一个窗口，由 app 夹具在每个测试前恢复初始状态。
    """
    data_dir = tmp_path_factory.mktemp("gui")
    try:
        app = MainWindow(logs_dir=data_dir / "logs", features_cache_dir=data_dir / "cache")
    except tk.TclError as exc:
        pytest.skip(f"没有可用的图形环境：{exc}")
    app.withdraw()  # 默认不显示测试窗口
    yield app
    close(app)


@pytest.fixture
def app(window):
    window.reset()
    yield window


@pytest.fixture
def messages(monkeypatch):
    """记录界面弹出的消息框（测试时不真的弹窗）。"""
    shown = []

    class Recorder:
        def __getattr__(self, name):
            return lambda *args, **kwargs: shown.append((name, args)) or True

    monkeypatch.setattr(main_window_module, "messagebox", Recorder())
    return shown


# ---------- 输入 ----------


def test_window_opens_with_idle_controls(app):
    assert state(app.match_button) == "normal"
    assert state(app.cancel_button) == "disabled"
    assert state(app.rename_button) == "disabled"
    assert app.tree.get_children() == ()
    assert app.summary_var.get() == "尚未匹配。"


def test_missing_inputs_are_reported(app, messages):
    assert app.start_matching() is False
    assert messages[-1][0] == "showwarning" and "Excel" in messages[-1][1][1]
    app.excel_var.set("/不存在的文件.xlsx")
    assert app.start_matching() is False
    app.excel_var.set("")
    app.folder_var.set(str(app.logs_dir))
    assert app.start_matching() is False


def test_unreadable_excel_shows_error(app, messages, tmp_path):
    bad = tmp_path / "坏表格.xlsx"
    bad.write_text("这不是 Excel 文件", encoding="utf-8")
    assert app.load_excel(bad) is False
    assert messages[-1][0] == "showerror" and ".xlsx" in messages[-1][1][1]
    assert app.workbook is None


def test_load_excel_offers_name_columns(app, scene):
    excel, _ = scene
    assert app.load_excel(excel) is True
    assert app.excel_var.get() == str(excel)
    labels = list(app.name_column_box["values"])
    assert labels[0].startswith("自动识别") and labels[3] == "C 列 · 目标文件名"
    assert app.name_column_var.get() == labels[0] and app._selected_column() is None
    assert "目标文件名" in app.column_reason.cget("text")

    app.name_column_box.current(1)  # 改用 A 列「序号」
    app.on_name_column_change()
    assert app._selected_column() == 1
    assert [image.target_name for image in app.workbook.images] == [str(i) for i in range(1, len(scenario.ROWS) + 1)]
    assert "A 列" in app.column_reason.cget("text")


def test_changing_excel_clears_previous_results(app, scene, tmp_path):
    excel, folder = scene
    assert match_all(app, excel, folder)
    other = tmp_path / "另一个.xlsx"
    Workbook().save(other)
    assert app.load_excel(other) is True
    assert app.items == [] and app.tree.get_children() == ()
    assert "重新匹配" in app.status_var.get()


# ---------- 匹配 ----------


def test_matching_fills_table_and_plan(app, scene):
    excel, folder = scene
    items = match_all(app, excel, folder)
    assert app.run is not None and len(items) == len(scenario.ROWS) == len(app.tree.get_children())
    assert [row(app, item)[0] for item in items] == ["☑", "☑", "☐", "☑", "☑", "☑", "☐", "☐", "☐"]

    zhang = by_name(app, "张三")
    zhang_values = row(app, zhang)
    assert confident(zhang_values) and zhang_values[3] == "张三"
    assert zhang_values[6:9] == ("IMG_0001.jpg", "张三.jpg", "同一文件也是第 8 条记录的匹配结果，请核对")
    assert app.tree.item("row1", "tags") == ("warn",)
    assert row(app, by_name(app, "王五"))[6] == "旅行/IMG_0101.jpg"
    assert row(app, by_name(app, "孙七"))[4] == "置信度低"
    assert row(app, by_name(app, "吴九"))[4] == "截图无法识别"
    assert app.tree.item("row9", "tags") == ("muted",)

    assert (app.rename_button.cget("text"), state(app.rename_button)) == ("执行重命名（5）", "normal")
    assert "共 9 条" in app.summary_var.get() and "将重命名 5 个文件" in app.summary_var.get()
    assert state(app.match_button) == "normal" and state(app.name_column_box) == "readonly"
    assert "匹配完成" in app.status_var.get() and "匹配完成" in app.log_text.get("1.0", "end")
    assert any("1 个视频" in line for line in app.log_text.get("1.0", "end").splitlines())


def test_controls_are_disabled_while_matching(app, scene, monkeypatch):
    excel, folder = scene
    app.excel_var.set(str(excel))
    app.folder_var.set(str(folder))
    app.load_excel(excel)
    gate = threading.Event()
    original = main_window_module.run_matching

    def slow_matching(*args, **kwargs):
        gate.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(main_window_module, "run_matching", slow_matching)
    assert app.start_matching() is True
    pump(app, lambda: app.worker.busy)
    assert state(app.match_button) == "disabled"
    assert state(app.cancel_button) == "normal"
    assert state(app.name_column_box) == "disabled"
    assert all(state(widget) == "disabled" for widget, _ in app._idle_widgets)
    assert app.start_matching() is False  # 匹配进行中不能重复启动

    gate.set()
    pump(app, lambda: not app.worker.busy)
    assert state(app.match_button) == "normal"
    assert state(app.cancel_button) == "disabled"
    assert all(state(widget) == idle_state for widget, idle_state in app._idle_widgets)


def test_cancel_stops_matching(app, scene, monkeypatch):
    excel, folder = scene
    app.excel_var.set(str(excel))
    app.folder_var.set(str(folder))

    def slow_matching(_excel, _folder, _options, *, progress, cancel):
        for _ in range(500):
            if cancel.is_set():
                return MatchRun(items=[], cancelled=True)
            time.sleep(0.01)
        raise AssertionError("没有收到取消请求")

    monkeypatch.setattr(main_window_module, "run_matching", slow_matching)
    app.start_matching()
    pump(app, lambda: app.worker.busy)
    app.cancel_matching()
    pump(app, lambda: not app.worker.busy)
    assert app.run.cancelled is True
    assert "已取消" in app.status_var.get() and "匹配已取消" in app.log_text.get("1.0", "end")
    assert state(app.match_button) == "normal"


def test_matching_failure_is_reported(app, scene, monkeypatch, messages):
    def broken(*_args, **_kwargs):
        raise RuntimeError("磁盘读不出来")

    monkeypatch.setattr(main_window_module, "run_matching", broken)
    excel, folder = scene
    app.excel_var.set(str(excel))
    app.folder_var.set(str(folder))
    app.start_matching()
    pump(app, lambda: not app.worker.busy)
    assert messages[-1][0] == "showerror" and "磁盘读不出来" in messages[-1][1][1]
    assert state(app.match_button) == "normal"


def test_progress_is_shown_during_matching(app, scene, monkeypatch):
    excel, folder = scene
    stages = []
    original = app._on_progress

    def recording(stage, done, total):
        stages.append((stage, done, total))
        original(stage, done, total)

    monkeypatch.setattr(app, "_on_progress", recording)
    match_all(app, excel, folder)
    assert stages[0][0] == "扫描文件夹"
    assert ("提取截图特征", len(scenario.ROWS), len(scenario.ROWS)) in stages
    assert ("匹配", len(scenario.ROWS) - 1, len(scenario.ROWS) - 1) in stages
    assert "匹配完成" in app.status_var.get()


# ---------- 人工调整 ----------


def test_toggling_and_editing_update_the_plan(app, scene):
    excel, folder = scene
    match_all(app, excel, folder)

    blank = next(item for item in app.items if not item.shot.target_name)
    assert app.set_included(blank, True) is False  # 没有目标文件名不能勾选
    assert "缺少目标文件名" in app.log_text.get("1.0", "end")

    app.set_target_name(blank, "新人")
    assert blank.included is True
    blank_values = row(app, blank)
    assert confident(blank_values) and blank_values[3] == "新人"
    assert blank_values[6:9] == ("IMG_0003.jpg", "新人.jpg", "")

    zhou, zhang = by_name(app, "周八"), by_name(app, "张三")
    assert app.set_included(zhou, True) is True  # 同一个文件以最后一次选择为准
    assert (zhou.included, zhang.included) == (True, False)
    assert row(app, zhou)[8] == "同一文件也是第 1 条记录的匹配结果，请核对"
    assert row(app, zhang)[8] == "同一文件已由第 8 条记录使用"
    assert app.rename_button.cget("text") == "执行重命名（6）"

    app.select_none()
    assert not any(item.included for item in app.items)
    assert state(app.rename_button) == "disabled"
    # 都没勾选时仍然提示两条记录对应同一个文件；没勾选的行不再提示目标文件名重复
    assert row(app, zhou)[8] == "同一文件也被第 1 条记录匹配，请只勾选其中一条"
    assert row(app, zhang)[8] == "同一文件也被第 8 条记录匹配，请只勾选其中一条"
    assert not any(item.issues for item in app.items if item.shot.target_name == "赵六")

    app.select_confident()
    assert sum(item.included for item in app.items) == 6  # 起了名字的「新人」这条也被勾选
    assert app.rename_button.cget("text") == "执行重命名（6）"

    app.set_target_name(blank, "")  # 清空名称后自动取消勾选
    assert blank.included is False and "缺少目标文件名" in row(app, blank)[8]
    assert app.rename_button.cget("text") == "执行重命名（5）"


def test_filter_views(app, scene):
    excel, folder = scene
    match_all(app, excel, folder)
    assert len(app.tree.get_children()) == len(scenario.ROWS)

    app.filter_var.set("已勾选")
    app.refresh_table()
    assert len(app.tree.get_children()) == 5

    app.filter_var.set("需要处理")
    app.refresh_table()
    names = {item.shot.target_name for item in app._item_by_index.values()}
    assert {"张三", "孙七", "吴九", ""} <= names  # 有问题说明或未匹配的行
    assert not {"李四", "王五"} & names  # 干净利落的匹配不需要处理


def test_manual_file_assignment(app, scene):
    excel, folder = scene
    match_all(app, excel, folder)

    sun = by_name(app, "孙七")  # 置信度低
    app.assign_file(sun, folder / "IMG_0006.jpg")
    assert sun.effective_status is MatchStatus.MANUAL and sun.included
    assert row(app, sun)[4:8] == ("手动指定", "手动", "IMG_0006.jpg", "孙七.jpg")
    app.select_item(sun)
    assert "手动指定：IMG_0006.jpg" in app.preview.detail.cget("text")

    li = by_name(app, "李四")
    automatic = li.matched_path
    assert app.use_next_candidate(li) is True
    assert li.matched_path != automatic and li.manual_file == li.matched_path
    assert li.best.file.path == automatic  # 自动匹配的结果保留
    assert row(app, li)[4] == "手动指定"
    assert app.use_next_candidate(li) is True
    assert li.matched_path != automatic

    app.clear_manual_file(li)
    assert li.manual_file is None and li.effective_status is MatchStatus.MATCHED and li.matched_path == automatic
    assert confident(row(app, li))


# ---------- 重命名与撤销 ----------


def test_rename_and_undo_through_window(app, scene, tmp_path):
    excel, folder = scene
    app.logs_dir = tmp_path / "logs"  # 用一个空的日志目录，不受其他测试留下的改名记录影响
    match_all(app, excel, folder)

    result = app.perform_rename()
    assert result.summary == "成功改名 5 个"
    zhang = by_name(app, "张三")
    assert confident(row(app, zhang), "已改名") and row(app, zhang)[6:8] == ("张三.jpg", "张三.jpg")
    assert app.tree.item("row1", "tags") == ("done",)
    assert (folder / "张三.jpg").exists() and (folder / "旅行" / "王五.jpg").exists()
    assert (folder / "赵六 (1).jpg").exists() and not (folder / "IMG_0001.jpg").exists()
    assert state(app.rename_button) == "disabled"
    assert app.set_included(zhang, False) is False  # 已改名的记录不能再动
    assert (app.logs_dir / "renames.jsonl").is_file()

    app.select_item(zhang)
    assert "已重命名为 张三.jpg" in app.preview.detail.cget("text")
    assert app.preview.file_box._photo is not None

    undo = app.perform_undo()
    assert undo.summary == "已恢复 5 个文件的原名"
    assert row(app, zhang)[4] == "已匹配" and row(app, zhang)[6] == "IMG_0001.jpg"
    assert (folder / "IMG_0001.jpg").exists() and not (folder / "张三.jpg").exists()
    assert app.rename_button.cget("text") == "执行重命名（5）"


def test_plan_dialog_lists_every_action(app, scene, monkeypatch):
    excel, folder = scene
    match_all(app, excel, folder)
    monkeypatch.setattr(tk.Toplevel, "wait_window", lambda self, window=None: None)

    dialog = PlanDialog(app, app.plan)
    assert dialog.confirmed is False
    rows = [dialog.tree.item(iid, "values") for iid in dialog.tree.get_children()]
    assert [(Path(src).name, Path(dst).name) for src, dst, _note in rows] == [
        ("IMG_0001.jpg", "张三.jpg"),
        ("IMG_0002.jpg", "李四.jpg"),
        ("IMG_0101.jpg", "王五.jpg"),
        ("IMG_0004.jpg", "赵六.jpg"),
        ("IMG_0005.jpg", "赵六 (1).jpg"),
    ]
    assert "将重命名 5 个文件" in dialog.summary.cget("text")
    dialog._confirm()
    assert dialog.confirmed is True

    empty = PlanDialog(app, [])
    assert empty.summary.cget("text") == "将重命名 0 个文件。"
    empty.destroy()


def test_export_csv(app, scene, tmp_path):
    excel, folder = scene
    match_all(app, excel, folder)
    target = tmp_path / "out" / "结果.csv"
    assert app.export_csv(target) == len(scenario.ROWS)
    with target.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][3:6] == ["目标文件名", "状态", "置信度"]
    assert [r[3] for r in rows[1:]] == [name for _, name in scenario.ROWS]


# ---------- 布局 ----------


def test_layout_keeps_every_section_visible(window, scenario_source, tmp_path):
    """显示真实窗口，检查各区域都没有被挤出可视范围，预览区的按钮完整可见。"""
    try:
        window.geometry("1320x900")
        window.deiconify()  # 只有显示出来的窗口才有真实的布局尺寸
        pump(window, lambda: window.paned.sashpos(0) > 0)
        pump(window, lambda: window.paned.winfo_height() > 300)
        excel, folder = scenario.copy_scenario(scenario_source, tmp_path / "场景")
        match_all(window, excel, folder)
        window.select_item(window.items[0])

        for width, height in ((1320, 900), (1100, 720)):
            window.geometry(f"{width}x{height}")
            time.sleep(0.3)
            window.update()
            bottom_limit = window.winfo_height()
            sections = {
                "输入区": window.name_column_box.master,
                "结果表": window.tree,
                "预览区": window.preview,
                "日志": window.log_text,
                "底部按钮": window.rename_button.master,
            }
            for name, widget in sections.items():
                top = widget.winfo_rooty() - window.winfo_rooty()
                assert widget.winfo_height() > 10, f"{width}x{height} 下「{name}」高度不足"
                assert 0 <= top and top + widget.winfo_height() <= bottom_limit, f"{width}x{height} 下「{name}」超出窗口"
            bar = window.preview.button_bar
            assert bar.winfo_ismapped()
            assert bar.winfo_rooty() + bar.winfo_height() <= window.winfo_rooty() + bottom_limit
            assert window.preview.detail.winfo_height() >= window.preview.detail.winfo_reqheight()
    finally:
        window.withdraw()
