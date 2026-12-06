"""主窗口：选择文件 → 匹配 → 核对并勾选 → 确认重命名 → 可撤销。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from openpyxl.utils import get_column_letter

from ..core.excel import ExcelReadError, ExcelWorkbook, load_workbook_images
from ..core.imaging import decode_image_bytes, read_image_file
from ..core.matcher import MatchSettings
from ..core.models import STATUS_LABELS, MatchItem, MatchStatus
from ..core.paths import cache_dir, log_dir
from ..core.pipeline import MatchRun, PipelineOptions, mark_conflicts, run_matching
from ..core.renamer import (
    ActionStatus,
    BatchResult,
    ConflictPolicy,
    RenameAction,
    RenameJournal,
    UndoResult,
    apply_plan,
    build_plan,
    export_results,
    undo_last,
)
from .dialogs import PlanDialog
from .preview import PreviewPane
from .worker import BackgroundWorker

log = logging.getLogger(__name__)

EXCEL_FILETYPES = [("Excel 工作簿", "*.xlsx *.xlsm"), ("所有文件", "*.*")]
IMAGE_FILETYPES = [
    ("图片文件", "*.jpg *.jpeg *.png *.bmp *.gif *.tif *.tiff *.webp *.heic *.heif"),
    ("所有文件", "*.*"),
]
FILTERS = ("全部", "已勾选", "需要处理")
POLICY_LABELS = {ConflictPolicy.SUFFIX: "自动加序号", ConflictPolicy.SKIP: "跳过该条"}
POLICIES = {label: policy for policy, label in POLICY_LABELS.items()}
AUTO_COLUMN_LABEL = "自动识别"

# 结果表的列：(标识, 标题, 宽度, 是否随窗口拉伸)
COLUMNS = (
    ("sel", "✓", 40, False),
    ("idx", "序号", 46, False),
    ("cell", "单元格", 64, False),
    ("target", "目标文件名", 180, True),
    ("status", "状态", 90, False),
    ("conf", "置信度", 64, False),
    ("matched", "匹配的文件", 200, True),
    ("planned", "将重命名为", 180, True),
    ("issues", "说明", 320, True),
)
SELECT_COLUMN, TARGET_COLUMN, MATCHED_COLUMN = "#1", "#4", "#7"
# 人工指定文件之后不再适用的说明
_AUTO_MATCH_NOTES = ("个候选文件得分接近", "另有内容相似的文件")


class MainWindow(tk.Tk):
    """应用主窗口。logs_dir 和 features_cache_dir 用于指定数据目录（测试时重定向到临时目录）。"""

    def __init__(self, *, logs_dir: Path | None = None, features_cache_dir: Path | None = None) -> None:
        super().__init__()
        self.logs_dir = logs_dir or log_dir()
        self.features_cache_dir = features_cache_dir or cache_dir()
        self.workbook: ExcelWorkbook | None = None
        self.run: MatchRun | None = None
        self.items: list[MatchItem] = []
        self.plan: list[RenameAction] = []
        self.media_dir: Path | None = None
        self.worker = BackgroundWorker(self)
        self._column_choices: list[int | None] = [None]
        self._item_by_index: dict[int, MatchItem] = {}
        self._idle_widgets: list[tuple[ttk.Widget, str]] = []  # (控件, 空闲时的状态)，匹配进行中会被禁用

        self.title("图片自动重命名")
        self.minsize(1080, 700)
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        width, height = min(1320, screen_w - 80), min(960, screen_h - 100)
        left, top = max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 2 - 20)
        self.geometry(f"{width}x{height}+{left}+{top}")

        self.excel_var = tk.StringVar()
        self.folder_var = tk.StringVar()
        self.name_column_var = tk.StringVar(value=AUTO_COLUMN_LABEL)
        self.recursive_var = tk.BooleanVar(value=True)
        self.threshold_var = tk.StringVar(value=str(int(MatchSettings().confidence_threshold)))
        self.policy_var = tk.StringVar(value=POLICY_LABELS[ConflictPolicy.SUFFIX])
        self.filter_var = tk.StringVar(value=FILTERS[0])
        self.status_var = tk.StringVar(value="请选择 Excel 文件和图片文件夹，然后点击「开始匹配」。")
        self.summary_var = tk.StringVar(value="尚未匹配。")

        self._build_window()
        self._build_menu()
        self._bind_events()
        self._set_busy(False)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ 界面搭建

    def _build_window(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)  # 结果表 / 预览 / 日志共用的区域
        self._build_inputs().grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        self._build_progress().grid(row=1, column=0, sticky="ew", padx=10, pady=2)
        # 三个区域放在可拖动分隔条的面板里：屏幕小时结果表仍能保持可用，用户也可以自行调整
        self.paned = ttk.Panedwindow(self, orient="vertical")
        self.paned.add(self._build_results(), weight=3)
        self.paned.add(self._build_preview(), weight=0)
        self.paned.add(self._build_log(), weight=1)
        self.paned.grid(row=2, column=0, sticky="nsew", padx=10, pady=4)
        self._build_actions().grid(row=3, column=0, sticky="ew", padx=10, pady=(4, 10))
        self._paned_height = 0
        self.paned.bind("<Configure>", self._on_paned_resized)
        self.after_idle(self._layout_panes)

    def _on_paned_resized(self, event) -> None:
        """窗口大小明显改变时重新分配三个区域；用户拖动分隔条不会触发（面板自身大小不变）。"""
        if self._paned_height and abs(event.height - self._paned_height) > 40:
            self.after_idle(self._layout_panes)

    def _layout_panes(self) -> None:
        """按窗口高度分配结果表、预览和日志的空间：预览保持能完整显示的高度，日志露出几行，其余留给结果表。"""
        total = self.paned.winfo_height()
        if total <= 1:  # 窗口还没完成布局，稍后再试
            self.after(60, self._layout_panes)
            return
        self._paned_height = total
        log_height = min(110, max(70, total * 0.13))
        preview_height = min(262, max(200, total * 0.42))  # 足够放下图片、三行说明和按钮
        results_height = max(150, total - preview_height - log_height)
        self.paned.sashpos(0, round(results_height))
        self.paned.sashpos(1, round(results_height + preview_height))

    def _build_inputs(self) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(self, text="① 选择 Excel 文件和图片文件夹", padding=(12, 6))
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Excel 文件：").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.excel_var).grid(row=0, column=1, sticky="ew", pady=3, ipady=2)
        self._add_idle(ttk.Button(frame, text="浏览…", command=self.choose_excel)).grid(row=0, column=2, padx=(8, 0), sticky="w")

        ttk.Label(frame, text="文件名列：").grid(row=1, column=0, sticky="w")
        self.name_column_box = self._add_idle(ttk.Combobox(frame, textvariable=self.name_column_var, state="readonly", width=42))
        self.name_column_box.grid(row=1, column=1, sticky="w", pady=3)
        self.name_column_box.bind("<<ComboboxSelected>>", lambda _event: self.on_name_column_change())
        self.column_reason = ttk.Label(frame, text="选择 Excel 后会自动识别文件名所在的列，也可以手动更改。", foreground="#5a5a5a")
        self.column_reason.grid(row=1, column=2, sticky="w", padx=(12, 0))

        ttk.Label(frame, text="图片文件夹：").grid(row=2, column=0, sticky="w")
        folder_row = ttk.Frame(frame)
        folder_row.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(3, 0))
        ttk.Entry(folder_row, textvariable=self.folder_var, width=24).pack(side="left", fill="x", expand=True, ipady=2)
        self._add_idle(ttk.Button(folder_row, text="浏览…", command=self.choose_folder)).pack(side="left", padx=(8, 0))

        options = ttk.Frame(folder_row)
        options.pack(side="left", padx=(18, 0))
        ttk.Checkbutton(options, text="包含子文件夹", variable=self.recursive_var).pack(side="left")
        ttk.Label(options, text="　可信置信度 ≥").pack(side="left")
        ttk.Spinbox(options, from_=30, to=99, width=4, textvariable=self.threshold_var).pack(side="left", padx=(6, 0))
        ttk.Label(options, text="　重名时：").pack(side="left")
        ttk.Combobox(options, textvariable=self.policy_var, values=list(POLICY_LABELS.values()), state="readonly", width=10).pack(
            side="left", padx=(6, 0)
        )
        return frame

    def _build_progress(self) -> ttk.Frame:
        frame = ttk.Frame(self, padding=(12, 2))
        self.match_button = ttk.Button(frame, text="▶ 开始匹配", command=self.start_matching)
        self.match_button.pack(side="left")
        self.cancel_button = ttk.Button(frame, text="取消", command=self.cancel_matching)
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.progress = ttk.Progressbar(frame, mode="determinate", length=240)
        self.progress.pack(side="left", padx=14)
        ttk.Label(frame, textvariable=self.status_var).pack(side="left", fill="x", expand=True)
        return frame

    def _build_results(self) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(self, text="② 核对匹配结果（勾选的条目会被重命名）", padding=(10, 6))
        toolbar = ttk.Frame(frame)
        toolbar.pack(fill="x", pady=(0, 6))
        ttk.Label(toolbar, textvariable=self.summary_var).pack(side="left")
        ttk.Button(toolbar, text="勾选全部可信项", command=self.select_confident).pack(side="right")
        ttk.Button(toolbar, text="全部取消", command=self.select_none).pack(side="right", padx=(0, 6))
        filter_box = ttk.Combobox(toolbar, textvariable=self.filter_var, values=FILTERS, state="readonly", width=8)
        filter_box.pack(side="right", padx=(0, 6))
        filter_box.bind("<<ComboboxSelected>>", lambda _event: self.refresh_table())
        ttk.Label(toolbar, text="显示：").pack(side="right")

        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=[column[0] for column in COLUMNS], show="headings", selectmode="browse")
        for key, title, width, stretch in COLUMNS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=36, stretch=stretch, anchor="center" if key in ("sel", "idx", "conf") else "w")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.tag_configure("warn", background="#fff3d4", foreground="#6b4a00")
        self.tree.tag_configure("muted", background="#eeeeee", foreground="#888888")
        self.tree.tag_configure("done", background="#e2f2e2", foreground="#1e6b2e")

        hint = "提示：点击第一列或按空格键勾选 / 取消；双击「目标文件名」修改名称；右键可手动指定文件。置信度低于阈值的匹配不会自动勾选。"
        ttk.Label(frame, text=hint, foreground="#5a5a5a").pack(fill="x", pady=(4, 0))
        return frame

    def _build_preview(self) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(self, text="③ 预览（核对截图与匹配到的文件是否对应）", padding=(8, 4))
        self.preview = PreviewPane(frame, box_height=160)
        self.preview.pack(fill="x")
        bar = self.preview.button_bar
        self._add_idle(
            ttk.Button(bar, text="手动指定文件…", command=lambda: self.assign_file_dialog(self.selected_item()))
        ).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="清除手动指定", command=lambda: self.clear_manual_file(self.selected_item())).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="换一个候选", command=lambda: self.use_next_candidate(self.selected_item())).pack(side="left", padx=(8, 0))
        return frame

    def _build_log(self) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(self, text="运行日志", padding=(8, 4))
        self.log_text = tk.Text(frame, height=5, wrap="word", state="disabled", relief="flat", background="#f5f5f5")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)
        return frame

    def _build_actions(self) -> ttk.Frame:
        frame = ttk.Frame(self, padding=(12, 8))
        ttk.Button(frame, text="导出结果 CSV…", command=self.export_csv).pack(side="left")
        ttk.Button(frame, text="打开日志文件夹", command=self.open_log_folder).pack(side="left", padx=(8, 0))
        self.undo_button = ttk.Button(frame, text="撤销上次重命名", command=self.undo_last_rename)
        self.undo_button.pack(side="right", padx=(8, 0))
        self.rename_button = ttk.Button(frame, text="执行重命名", command=self.confirm_and_rename)
        self.rename_button.pack(side="right")
        return frame

    def _build_menu(self) -> None:
        self.context_menu = tk.Menu(self, tearoff=0)
        self.context_menu.add_command(label="手动指定文件…", command=lambda: self.assign_file_dialog(self.selected_item()))
        self.context_menu.add_command(label="清除手动指定", command=lambda: self.clear_manual_file(self.selected_item()))
        self.context_menu.add_command(label="换一个候选文件", command=lambda: self.use_next_candidate(self.selected_item()))
        self.context_menu.add_separator()
        self.context_menu.add_command(label="修改目标文件名…", command=lambda: self.edit_target(self.selected_item()))
        self.context_menu.add_command(label="勾选 / 取消勾选", command=lambda: self.toggle_selected())

    def _bind_events(self) -> None:
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self.show_preview())
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Button-2>", self._on_tree_menu)
        self.tree.bind("<Button-3>", self._on_tree_menu)

    def _add_idle(self, widget) -> object:
        """登记一个只在空闲时可用的控件，匹配进行中会被禁用。返回这个控件。"""
        self._idle_widgets.append((widget, str(widget.cget("state"))))  # cget() 返回的是 Tk 对象，转成字符串保存
        return widget

    # ------------------------------------------------------------------ 输入

    def reset(self) -> None:
        """清空全部输入和结果，恢复到刚启动时的状态。匹配进行中不能清空。"""
        if self.worker.busy:
            raise RuntimeError("匹配还在进行，不能清空")
        self.workbook = None
        self.run, self.items, self.plan, self.media_dir = None, [], [], None
        self._column_choices = [None]
        self._item_by_index = {}
        self.excel_var.set("")
        self.folder_var.set("")
        self.name_column_box.configure(values=())
        self.name_column_var.set(AUTO_COLUMN_LABEL)
        self.column_reason.configure(text="选择 Excel 后会自动识别文件名所在的列，也可以手动更改。")
        self.recursive_var.set(True)
        self.threshold_var.set(str(int(MatchSettings().confidence_threshold)))
        self.policy_var.set(POLICY_LABELS[ConflictPolicy.SUFFIX])
        self.filter_var.set(FILTERS[0])
        self.status_var.set("请选择 Excel 文件和图片文件夹，然后点击「开始匹配」。")
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.preview.shot_box.clear()
        self.preview.file_box.clear()
        self.preview.set_detail("")
        self.refresh_table()
        self._set_busy(False)

    def choose_excel(self) -> None:
        path = filedialog.askopenfilename(title="选择 Excel 文件", filetypes=EXCEL_FILETYPES, parent=self)
        if path:
            self.load_excel(Path(path))

    def choose_folder(self) -> None:
        path = filedialog.askdirectory(title="选择图片所在的文件夹", mustexist=True, parent=self)
        if path:
            self.folder_var.set(path)

    def load_excel(self, path: Path) -> bool:
        """读取 Excel 中的截图，并让用户选择目标文件名所在的列。"""
        try:
            workbook = load_workbook_images(path)
            workbook.assign_target_names()
        except ExcelReadError as exc:
            messagebox.showerror("无法读取 Excel", str(exc), parent=self)
            return False
        self.workbook = workbook
        self.excel_var.set(str(path))
        options = workbook.column_options()
        self._column_choices = [None] + [column for column, _ in options]
        auto = workbook.name_column_reason.removeprefix("自动识别：") if workbook.name_column is not None else "未能识别，请手动选择"
        self.name_column_box.configure(values=[f"{AUTO_COLUMN_LABEL}（{auto}）"] + [label for _, label in options])
        self.name_column_var.set(self.name_column_box["values"][0])
        self.column_reason.configure(text=workbook.name_column_reason or "")
        self._log(f"已读取 {path.name}：{len(workbook.images)} 张截图。")
        for warning in workbook.warnings:
            self._log("提示：" + warning)
        if self.items:
            self.clear_results("Excel 文件已更换，请重新匹配。")
        return True

    def on_name_column_change(self) -> None:
        """用户更改文件名列后，立即按新列重新关联目标文件名。"""
        if self.workbook is None:
            return
        column = self._selected_column()
        self.workbook.assign_target_names(column)
        if column is None:
            self.column_reason.configure(text=self.workbook.name_column_reason)
        else:
            self.column_reason.configure(text=f"使用 {get_column_letter(column)} 列作为目标文件名。")
        if self.items:
            self.clear_results("文件名列已更换，请重新匹配。")

    def _selected_column(self) -> int | None:
        index = self.name_column_box.current()
        if not 0 <= index < len(self._column_choices):
            return None
        return self._column_choices[index]

    def _threshold(self) -> float:
        try:
            value = int(self.threshold_var.get())
        except ValueError:
            return MatchSettings().confidence_threshold
        return min(99, max(30, value))

    def _policy(self) -> ConflictPolicy:
        return POLICIES.get(self.policy_var.get(), ConflictPolicy.SUFFIX)

    # ------------------------------------------------------------------ 匹配

    def start_matching(self) -> bool:
        """读取 Excel、扫描文件夹并匹配。匹配在后台线程进行，完成后结果填入表格。"""
        excel_text, folder_text = self.excel_var.get().strip(), self.folder_var.get().strip()
        excel = Path(excel_text) if excel_text else None
        folder = Path(folder_text) if folder_text else None
        if excel is None or not excel.is_file():
            self._warn("请先选择存在的 Excel 文件。")
            return False
        if folder is None or not folder.is_dir():
            self._warn("请先选择存在的图片文件夹。")
            return False
        if self.workbook is None or self.workbook.path != excel:
            if not self.load_excel(excel):
                return False
        if self.worker.busy:
            return False
        self.media_dir = folder
        options = PipelineOptions(
            name_column=self._selected_column(),
            recursive=self.recursive_var.get(),
            settings=MatchSettings(confidence_threshold=self._threshold()),
            cache_dir=self.features_cache_dir,
        )
        self._set_busy(True)
        self._log(f"开始匹配：{excel.name} ↔ {folder}")
        self.worker.run(
            lambda report, cancel: run_matching(excel, folder, options, progress=report, cancel=cancel),
            on_progress=self._on_progress,
            on_done=self._on_matched,
            on_error=self._on_failed,
        )
        return True

    def cancel_matching(self) -> None:
        self.worker.cancel()
        self.status_var.set("正在取消…")

    def _on_progress(self, stage: str, done: int, total: int) -> None:
        if total:
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=total, value=done)
            self.status_var.set(f"{stage}：{done} / {total}")
        else:
            self.progress.configure(mode="indeterminate")
            self.progress.start(14)
            self.status_var.set(stage)

    def _on_matched(self, run: MatchRun) -> None:
        self._set_busy(False)
        self.run = run
        self.items = run.items
        self._log_run(run)
        self.filter_var.set(FILTERS[0])
        self.refresh_table()

    def _on_failed(self, exc: BaseException) -> None:
        self._set_busy(False)
        log.exception("匹配失败")
        self.status_var.set("匹配失败。")
        messagebox.showerror("匹配失败", str(exc) or type(exc).__name__, parent=self)

    def _log_run(self, run: MatchRun) -> None:
        for warning in run.warnings:
            self._log("提示：" + warning)
        if run.cancelled:
            self._log("匹配已取消。")
            self.status_var.set("匹配已取消。")
            return
        elapsed = sum(run.timings.values())
        counts = Counter(item.status for item in run.items)
        self._log(
            f"匹配完成，用时 {elapsed:.1f} 秒：已匹配 {counts[MatchStatus.MATCHED]} 条，置信度低 {counts[MatchStatus.LOW]} 条，"
            f"多个候选 {counts[MatchStatus.AMBIGUOUS]} 条，未找到 {counts[MatchStatus.UNMATCHED]} 条，"
            f"截图无法识别 {counts[MatchStatus.BAD_IMAGE]} 条；默认勾选 {sum(item.included for item in run.items)} 条。"
        )
        if run.cache_note:
            self._log(run.cache_note + "。")
        self.status_var.set(f"匹配完成，用时 {elapsed:.1f} 秒。请核对下方结果，确认后点击「执行重命名」。")

    def clear_results(self, message: str) -> None:
        self.run, self.items, self.plan = None, [], []
        self.refresh_table()
        self.status_var.set(message)

    # ------------------------------------------------------------------ 结果表

    def refresh_table(self) -> None:
        """按当前的筛选条件重建结果表，并重新计算重命名计划。"""
        self.plan = build_plan(self.items, self._policy()) if self.items else []
        actions = {id(action.item): action for action in self.plan}
        selected = [iid for iid in self.tree.selection()]
        self.tree.delete(*self.tree.get_children())
        self._item_by_index = {}
        for item in self.items:
            if not self._visible(item):
                continue
            self._item_by_index[item.shot.index] = item
            action = actions.get(id(item))
            self.tree.insert(
                "",
                "end",
                iid=f"row{item.shot.index}",
                values=self._row_values(item, action),
                tags=self._tags(item, action),
            )
        still_there = [iid for iid in selected if self.tree.exists(iid)]
        if still_there:
            self.tree.selection_set(still_there)
        self._update_summary()
        if still_there:
            self.show_preview()
        else:
            self.preview.shot_box.clear()
            self.preview.file_box.clear()
            self.preview.set_detail("")

    def _after_change(self) -> None:
        """勾选、改名等小改动之后：原地更新各行和汇总，不重建表格，选中行和滚动位置保持不变。"""
        self.plan = build_plan(self.items, self._policy())
        actions = {id(action.item): action for action in self.plan}
        for item in self.items:
            iid = f"row{item.shot.index}"
            if self.tree.exists(iid):
                action = actions.get(id(item))
                self.tree.item(iid, values=self._row_values(item, action), tags=self._tags(item, action))
        self._update_summary()

    def _visible(self, item: MatchItem) -> bool:
        name = self.filter_var.get()
        if name == "已勾选":
            return item.included
        if name == "需要处理":
            action = next((entry for entry in self.plan if entry.item is item), None)
            return not item.done and (item.effective_status is not MatchStatus.MATCHED or bool(item.issues) or (action is not None and not action.runnable))
        return True

    def _row_values(self, item: MatchItem, action: RenameAction | None) -> tuple:
        if item.done:
            status, planned = "已改名", item.renamed_to.name
        else:
            status = STATUS_LABELS[item.effective_status]
            if action is None:
                planned = "—"
            elif action.runnable or action.status is ActionStatus.NOOP:
                planned = action.dst.name
            else:
                planned = f"不执行：{action.reason}"
        if item.manual_file is not None:
            confidence = "手动"
        else:
            confidence = f"{item.best.confidence:.0f}" if item.best is not None else "—"
        path = item.renamed_to or item.matched_path
        notes = item.issues + (action.notes if action is not None else [])
        return (
            "☑" if item.included else "☐",
            item.shot.index,
            item.shot.cell or "",
            item.shot.target_name,
            status,
            confidence,
            self._display_path(path),
            planned,
            "；".join(notes),
        )

    def _tags(self, item: MatchItem, action: RenameAction | None) -> tuple[str, ...]:
        if item.done:
            return ("done",)
        if item.effective_status in (MatchStatus.UNMATCHED, MatchStatus.BAD_IMAGE):
            return ("muted",)
        if item.issues or (action is not None and action.status is ActionStatus.SKIP):
            return ("warn",)
        return ()

    def _display_path(self, path: Path | None) -> str:
        if path is None:
            return "—"
        if self.media_dir is not None:
            try:
                return path.relative_to(self.media_dir).as_posix()
            except ValueError:
                pass
        return str(path)

    def _update_summary(self) -> None:
        runnable = sum(action.runnable for action in self.plan)
        if self.items:
            counts = Counter(item.effective_status for item in self.items)
            parts = [
                f"共 {len(self.items)} 条",
                f"已勾选 {sum(item.included for item in self.items)} 条",
                f"将重命名 {runnable} 个文件",
            ]
            for status, label in (
                (MatchStatus.LOW, "置信度低"),
                (MatchStatus.AMBIGUOUS, "多个候选"),
                (MatchStatus.UNMATCHED, "未找到"),
                (MatchStatus.BAD_IMAGE, "无法识别"),
            ):
                if counts[status]:
                    parts.append(f"{label} {counts[status]}")
            if any(item.done for item in self.items):
                parts.append(f"已改名 {sum(item.done for item in self.items)}")
            self.summary_var.set("　｜　".join(parts))
        else:
            self.summary_var.set("尚未匹配。")
        state = "normal" if runnable and not self.worker.busy else "disabled"
        self.rename_button.configure(text=f"执行重命名（{runnable}）", state=state)

    # ------------------------------------------------------------------ 预览

    def selected_item(self) -> MatchItem | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return self._item_by_index.get(int(selection[0].removeprefix("row")))

    def select_item(self, item: MatchItem) -> None:
        """选中某一行并显示预览。"""
        iid = f"row{item.shot.index}"
        if self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.tree.see(iid)
        self.show_preview()

    def show_preview(self) -> None:
        item = self.selected_item()
        if item is None:
            self.preview.shot_box.clear()
            self.preview.file_box.clear()
            self.preview.set_detail("")
            return
        shot = item.shot
        self.preview.shot_box.show(f"shot:{shot.index}:{len(shot.data)}", lambda: decode_image_bytes(shot.data))
        path = item.renamed_to or item.matched_path
        self.preview.file_box.show(str(path) if path is not None else None, lambda: self._load_file(path))
        self.preview.set_detail(self._detail_text(item))

    @staticmethod
    def _load_file(path: Path | None):
        if path is None or not path.is_file():
            return None
        return read_image_file(path)

    def _detail_text(self, item: MatchItem) -> str:
        """预览区下方的说明：控制在三行以内，保证窄窗口下也能完整显示。"""
        shot = item.shot
        location = f"{shot.sheet}!{shot.cell}" if shot.cell else "未定位到单元格"
        head = f"第 {shot.index} 条　{location}　目标文件名「{shot.target_name or '（空）'}」"
        if item.done:
            return f"{head}　→　已重命名为 {item.renamed_to.name}"
        if item.manual_file is not None:
            match = f"　→　手动指定：{self._display_path(item.manual_file)}"
        elif item.best is not None:
            best = item.best
            match = f"　→　{self._display_path(best.file.path)}（内点 {best.inliers}，覆盖率 {best.coverage:.0%}，置信度 {best.confidence:.0f}）"
        else:
            match = "　→　没有找到匹配的文件"
        lines = [head + match]
        notable = [candidate for candidate in item.alternatives if candidate.confidence >= 10]
        if notable:  # 得分极低的候选只是随机噪声，不显示
            lines.append("其他候选：" + "、".join(f"{candidate.file.path.name}（{candidate.confidence:.0f}）" for candidate in notable[:4]))
        if item.issues:
            lines.append("⚠ " + "；".join(item.issues))
        return "\n".join(lines)

    def _on_tree_click(self, event) -> str | None:
        if self.tree.identify_region(event.x, event.y) != "cell" or self.tree.identify_column(event.x) != SELECT_COLUMN:
            return None
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        self.tree.selection_set(iid)
        item = self.selected_item()
        if item is not None:
            self.set_included(item, not item.included)
        return "break"  # 勾选列上的点击不再交给默认的选中处理

    def _on_tree_double_click(self, event) -> str | None:
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        self.tree.selection_set(iid)
        item = self.selected_item()
        if item is None:
            return None
        column = self.tree.identify_column(event.x)
        if column == TARGET_COLUMN:
            self.edit_target(item)
        elif column == MATCHED_COLUMN:
            self.assign_file_dialog(item)
        return "break"

    def _on_tree_space(self, _event) -> str:
        self.toggle_selected()
        return "break"  # 不让空格键滚动表格

    def _on_tree_menu(self, event) -> str | None:
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()
        return "break"

    def toggle_selected(self) -> None:
        item = self.selected_item()
        if item is not None:
            self.set_included(item, not item.included)

    def set_included(self, item: MatchItem, included: bool) -> bool:
        """勾选或取消勾选一条记录。勾选时，原先使用同一个文件的记录会被自动取消（一个文件只能改一次名）。"""
        if item.done:
            return False
        if included and item.matched_path is None:
            self._log(f"第 {item.shot.index} 条没有匹配的文件，请先手动指定文件。")
            return False
        if included and not item.shot.target_name.strip():
            self._log(f"第 {item.shot.index} 条缺少目标文件名，请先双击「目标文件名」填写。")
            return False
        if included:
            for other in self.items:
                if other is not item and other.included and other.matched_path == item.matched_path:
                    other.included = False
        item.included = included
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()
        return True

    def select_confident(self) -> None:
        """勾选全部自动匹配且置信度可信的条目，其余取消勾选。"""
        for item in self.items:
            item.included = item.effective_status is MatchStatus.MATCHED and bool(item.shot.target_name.strip())
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()

    def select_none(self) -> None:
        for item in self.items:
            item.included = False
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()

    def set_target_name(self, item: MatchItem, name: str) -> None:
        """修改一条记录的目标文件名。"""
        if item.done:
            return
        item.shot.target_name = name.strip()
        item.issues = [text for text in item.issues if text != "缺少目标文件名"]
        if not item.shot.target_name:
            item.issues.append("缺少目标文件名")
            item.included = False
        elif item.effective_status is MatchStatus.MATCHED and not item.issues:
            item.included = True  # 补上文件名后，原本可信的匹配自动勾选
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()

    def edit_target(self, item: MatchItem | None) -> None:
        if item is None or item.done:
            return
        name = simpledialog.askstring(
            "修改目标文件名",
            f"第 {item.shot.index} 条记录的目标文件名（不需要写扩展名，会沿用原文件的扩展名）：",
            initialvalue=item.shot.target_name,
            parent=self,
        )
        if name is not None:
            self.set_target_name(item, name)

    def assign_file(self, item: MatchItem, path: Path) -> None:
        """为一条记录手动指定对应的文件（以最后一次指定为准）。自动匹配的结果仍然保留。"""
        if item.done:
            return
        item.manual_file = Path(path)
        item.issues = [text for text in item.issues if not any(note in text for note in _AUTO_MATCH_NOTES)]
        item.included = bool(item.shot.target_name.strip())
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()

    def assign_file_dialog(self, item: MatchItem | None) -> None:
        if item is None or item.done:
            return
        options = {"initialdir": str(self.media_dir) if self.media_dir else None}
        path = filedialog.askopenfilename(title=f"为第 {item.shot.index} 条记录指定对应的文件", filetypes=IMAGE_FILETYPES, parent=self, **options)
        if path:
            self.assign_file(item, Path(path))

    def clear_manual_file(self, item: MatchItem | None) -> None:
        """清除手动指定，恢复为自动匹配的结果。"""
        if item is None or item.done or item.manual_file is None:
            return
        item.manual_file = None
        item.included = item.status is MatchStatus.MATCHED and bool(item.shot.target_name.strip())
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()

    def use_next_candidate(self, item: MatchItem | None) -> bool:
        """把匹配文件换成下一个候选（置信度从高到低依次循环）。"""
        if item is None or item.done or not item.alternatives:
            return False
        ranked = ([item.best] if item.best is not None else []) + item.alternatives
        paths = [candidate.file.path for candidate in ranked]
        # 还没有手动选择过时，从最优候选的下一个开始；选到最后一个再循环回最优候选
        current = paths.index(item.manual_file) if item.manual_file in paths else 0
        chosen = ranked[(current + 1) % len(ranked)]
        self.assign_file(item, chosen.file.path)
        return True

    # ------------------------------------------------------------------ 重命名与撤销

    def confirm_and_rename(self) -> bool:
        """弹出确认框逐条列出操作，用户确认后执行重命名。"""
        self.plan = build_plan(self.items, self._policy())
        if not any(action.runnable for action in self.plan):
            messagebox.showinfo("没有可重命名的条目", "请先勾选要重命名的记录：每一条都需要有匹配的文件和目标文件名。", parent=self)
            return False
        if not PlanDialog(self, self.plan).confirmed:
            return False
        result = self.perform_rename()
        summary = result.summary + "。"
        if result.failed:
            summary += "\n\n未能改名：\n" + "\n".join(f"{action.src.name}：{action.reason}" for action in result.failed[:8])
        messagebox.showinfo("重命名完成", summary, parent=self)
        return True

    def perform_rename(self) -> BatchResult:
        """按当前勾选状态执行重命名（不弹确认框），并刷新结果表。"""
        self.plan = build_plan(self.items, self._policy())
        result = apply_plan(self.plan, self.logs_dir)
        for action in result.skipped + result.failed:
            self._log(f"第 {action.item.shot.index} 条未执行：{action.reason}")
        self._log(f"重命名完成：{result.summary}（记录文件 {RenameJournal(self.logs_dir).path.name}）。")
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()
        return result

    def undo_last_rename(self) -> bool:
        """撤销最近一次重命名：确认后把文件改回原名。"""
        batch = RenameJournal(self.logs_dir).last_undoable()
        if batch is None:
            messagebox.showinfo("撤销重命名", "没有可以撤销的重命名记录。", parent=self)
            return False
        started = batch.started.replace("T", " ")
        question = (
            f"将撤销 {started} 进行的重命名，把 {len(batch.renamed)} 个文件改回原来的名字。\n\n"
            "之后又被改动过的文件不会被覆盖。继续吗？"
        )
        if not messagebox.askyesno("撤销重命名", question, parent=self):
            return False
        result = self.perform_undo()
        summary = result.summary + "。"
        if result.skipped:
            summary += "\n\n" + "\n".join(f"{path.name}：{reason}" for path, reason in result.skipped[:8])
        messagebox.showinfo("撤销完成" if result.restored else "撤销", summary, parent=self)
        return True

    def perform_undo(self) -> UndoResult:
        """执行撤销（不弹确认框），并让相关记录恢复到可再次重命名的状态。"""
        result = undo_last(self.logs_dir)
        restored = {current for current, _ in result.restored}
        for item in self.items:
            if item.renamed_to in restored:
                item.renamed_to, item.planned_name = None, None
        mark_conflicts(self.items)
        self._after_change()
        self.show_preview()
        self._log(f"撤销完成：{result.summary}。")
        for path, reason in result.skipped:
            self._log(f"{path.name} 未能恢复：{reason}")
        return result

    def export_csv(self, path: str | Path | None = None) -> int | None:
        """把匹配结果导出为 CSV 文件，返回行数；用户取消时返回 None。"""
        if path is None:
            chosen = filedialog.asksaveasfilename(
                title="导出匹配结果", defaultextension=".csv", initialfile="匹配结果.csv", filetypes=[("CSV 文件", "*.csv")], parent=self
            )
            if not chosen:
                return None
            path = chosen
        count = export_results(self.items, Path(path))
        self._log(f"已导出 {count} 条结果到 {path}。")
        return count

    def open_log_folder(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(self.logs_dir)])
            elif sys.platform.startswith("win"):
                os.startfile(self.logs_dir)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(self.logs_dir)])
        except OSError as exc:
            messagebox.showerror("无法打开文件夹", f"{exc}\n\n日志目录：{self.logs_dir}", parent=self)

    # ------------------------------------------------------------------ 杂项

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        self.match_button.configure(state=state)
        self.cancel_button.configure(state="normal" if busy else "disabled")
        for widget, idle_state in self._idle_widgets:
            widget.configure(state="disabled" if busy else idle_state)
        if busy:
            self.rename_button.configure(state="disabled")
            self.progress.configure(mode="indeterminate")
            self.progress.start(14)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self._update_summary()

    def _warn(self, message: str) -> None:
        self.status_var.set(message)
        messagebox.showwarning("请检查输入", message, parent=self)

    def _log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{time.strftime('%H:%M:%S')}] {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.worker.busy:
            if not messagebox.askyesno("正在匹配", "匹配还在进行，确定要退出吗？", parent=self):
                return
            self.worker.cancel()
        self.worker.shutdown()
        self.destroy()
