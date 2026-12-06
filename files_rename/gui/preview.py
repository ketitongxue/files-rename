"""图片预览：按方框大小等比缩放显示，并缓存最近显示过的图片。"""

from __future__ import annotations

import tkinter as tk
from collections import OrderedDict
from tkinter import ttk
from typing import Callable

import numpy as np

from ..core.imaging import encode_png, fit_box

MIN_BOX_WIDTH, MAX_BOX_WIDTH = 260, 640


class ImageBox(ttk.Frame):
    """固定大小的方框，显示一张图片；没有图片时显示占位文字。"""

    def __init__(self, parent, width: int, height: int, placeholder: str, cache_size: int = 48) -> None:
        super().__init__(parent, width=width, height=height, padding=4)
        self.pack_propagate(False)  # 保持方框大小不随图片变化
        self.placeholder = placeholder
        self.inner_width, self.inner_height = width - 12, height - 12
        self._size = (width, height)
        self._label = ttk.Label(self, anchor="center", justify="center", text=placeholder, relief="solid", borderwidth=1)
        self._label.pack(fill="both", expand=True)
        self._photo = None  # 必须保存引用，否则图片会被回收
        self._key: str | None = None
        self._loader: Callable[[], np.ndarray | None] | None = None
        self._cache: OrderedDict[str, tk.PhotoImage] = OrderedDict()
        self._cache_size = cache_size

    def show(self, key: str | None, loader: Callable[[], np.ndarray | None]) -> None:
        """显示 key 对应的图片。图片用 loader() 按需加载；同一个 key 不会重复加载。"""
        if key is None:
            self.clear()
            return
        self._loader = loader
        if key != self._key:
            self._render(key)

    def resize(self, width: int, height: int) -> None:
        """调整方框大小，并按新尺寸重新显示当前图片。"""
        if (width, height) == self._size:
            return
        self._size = (width, height)
        self.configure(width=width, height=height)
        self.inner_width, self.inner_height = width - 12, height - 12
        self._cache.clear()  # 缓存的图片是按旧尺寸缩放的
        if self._key is not None:
            key, self._key = self._key, None
            self._render(key)

    def clear(self, text: str | None = None) -> None:
        self._photo, self._key, self._loader = None, None, None
        self._label.configure(image="", text=text or self.placeholder)

    def _render(self, key: str) -> None:
        photo = self._cache.get(key)
        if photo is None:
            image = self._loader() if self._loader is not None else None
            if image is None:
                self._photo, self._key = None, key
                self._label.configure(image="", text="（无法显示图片）")
                return
            fitted = fit_box(image, self.inner_width, self.inner_height)
            photo = tk.PhotoImage(data=encode_png(fitted), format="png")
            self._cache[key] = photo
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        self._photo, self._key = photo, key
        self._label.configure(image=photo, text="")


class PreviewPane(ttk.Frame):
    """左右并排显示 Excel 截图和匹配到的文件，下方是详细信息。方框宽度随窗口宽度变化。"""

    def __init__(self, parent, box_height: int = 170) -> None:
        super().__init__(parent, padding=(8, 4))
        self.box_height = box_height
        self._last_width = 0
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text="Excel 里的截图", anchor="center").grid(row=0, column=0, sticky="ew")
        ttk.Label(self, text="匹配到的文件", anchor="center").grid(row=0, column=1, sticky="ew")
        self.shot_box = ImageBox(self, 420, box_height, "（选择一行查看截图）")
        self.shot_box.grid(row=1, column=0, pady=(2, 0))
        self.file_box = ImageBox(self, 420, box_height, "（没有匹配的文件）")
        self.file_box.grid(row=1, column=1, pady=(2, 0))
        bottom = ttk.Frame(self)
        bottom.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.button_bar = ttk.Frame(bottom)  # 调用方把操作按钮放在这里
        self.button_bar.pack(side="right", anchor="n")
        self.detail = ttk.Label(bottom, text="", justify="left", anchor="nw")
        self.detail.pack(side="left", fill="x", expand=True, anchor="n")
        self.bind("<Configure>", self._on_resize)

    def set_detail(self, text: str) -> None:
        self.detail.configure(text=text)

    def _on_resize(self, _event) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._last_width) < 12:
            return
        self._last_width = width
        box_width = max(MIN_BOX_WIDTH, min(MAX_BOX_WIDTH, (width - 40) // 2))
        for box in (self.shot_box, self.file_box):
            box.resize(box_width, self.box_height)
        self.detail.configure(wraplength=max(200, width - self.button_bar.winfo_reqwidth() - 32))
