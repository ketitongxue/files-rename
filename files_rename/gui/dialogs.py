"""确认对话框。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..core.renamer import RenameAction


class PlanDialog(tk.Toplevel):
    """执行重命名前的确认框：逐条列出「原文件名 → 新文件名」，以及会被跳过的条目和原因。"""

    def __init__(self, parent, actions: list[RenameAction]) -> None:
        super().__init__(parent)
        self.confirmed = False
        self.title("确认重命名")
        self.transient(parent.winfo_toplevel())
        self.geometry(f"{min(960, parent.winfo_screenwidth() - 80)}x{min(520, parent.winfo_screenheight() - 140)}")
        self.minsize(720, 360)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        ready = sum(action.runnable for action in actions)
        skipped = [action for action in actions if not action.runnable]
        summary = f"将重命名 {ready} 个文件。"
        if skipped:
            kinds = {}
            for action in skipped:
                kinds[action.status.value] = kinds.get(action.status.value, 0) + 1
            detail = "，".join(f"{STATUS_NAMES.get(status, status)} {count} 个" for status, count in kinds.items())
            summary += f"另有 {detail}，不会改动。"
        self.summary = ttk.Label(self, text=summary, padding=(12, 10))
        self.summary.grid(row=0, column=0, sticky="ew")

        frame = ttk.Frame(self, padding=(12, 0))
        frame.grid(row=1, column=0, sticky="nsew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        columns = ("src", "dst", "note")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings")
        for key, title, width, stretch in (("src", "原文件名", 300, True), ("dst", "新文件名", 300, True), ("note", "说明", 300, True)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, stretch=stretch, anchor="w")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        for action in actions:
            note = action.reason or "；".join(action.notes)
            self.tree.insert(
                "", "end", values=(str(action.src), str(action.dst) if action.runnable else "—", note), tags=() if action.runnable else ("muted",)
            )
        self.tree.tag_configure("muted", foreground="#8a8a8a")

        buttons = ttk.Frame(self, padding=(12, 10))
        buttons.grid(row=2, column=0, sticky="e")
        ttk.Button(buttons, text="返回修改", command=self._cancel).pack(side="left", padx=(0, 8))
        execute = ttk.Button(buttons, text="确认执行", command=self._confirm, default="active")
        execute.pack(side="left")
        execute.focus_set()
        self.bind("<Escape>", lambda _event: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.grab_set()
        self.wait_window()

    def _confirm(self) -> None:
        self.confirmed = True
        self.destroy()

    def _cancel(self) -> None:
        self.destroy()


STATUS_NAMES = {"noop": "无需改名", "skip": "跳过"}
