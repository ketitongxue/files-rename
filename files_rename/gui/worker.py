"""后台任务：在界面线程之外执行耗时操作，再把进度和结果安全地送回界面线程。

Tkinter 的控件只能在主线程操作，所以后台线程不直接碰控件，
而是把消息放进队列，由主线程定时取出来处理。
"""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from typing import Any, Callable

log = logging.getLogger(__name__)


class BackgroundWorker:
    """同一时刻只运行一个任务。"""

    def __init__(self, root: tk.Misc, poll_interval: int = 60) -> None:
        self.poll_interval = poll_interval  # 主线程检查消息队列的间隔（毫秒）
        self._root = root
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._poll_id: str | None = None
        self._on_progress: Callable[..., None] = lambda *_args: None
        self._on_done: Callable[[Any], None] = lambda _result: None
        self._on_error: Callable[[BaseException], None] = lambda _exc: None

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def run(self, work: Callable, *, on_progress=None, on_done=None, on_error=None) -> None:
        """启动后台任务。

        work(progress, cancel) 在后台线程执行：progress(*args) 汇报进度，cancel 是请求取消的信号
        （threading.Event）；返回值交给 on_done，抛出的异常交给 on_error。
        on_progress、on_done、on_error 都在主线程里调用。
        """
        if self.busy:
            raise RuntimeError("已有任务在运行")
        self._cancel = threading.Event()
        self._on_progress = on_progress or (lambda *_args: None)
        self._on_done: Callable[[Any], None] = on_done or (lambda _result: None)
        self._on_error: Callable[[BaseException], None] = on_error or (lambda _exc: None)

        def target() -> None:
            try:
                result = work(lambda *args: self._queue.put(("progress", args)), self._cancel)
            except BaseException as exc:  # 后台线程的异常必须带回主线程，否则会无声丢失
                log.exception("后台任务失败")
                self._queue.put(("error", exc))
            else:
                self._queue.put(("done", result))

        self._thread = threading.Thread(target=target, name="files-rename-worker", daemon=True)
        self._thread.start()
        self._schedule_poll()

    def cancel(self) -> None:
        """请求取消当前任务；任务需要自行检查 cancel 信号才会停下。"""
        self._cancel.set()

    def shutdown(self) -> None:
        """关闭窗口前调用：停止轮询消息队列。"""
        self.cancel()
        if self._poll_id is not None:
            try:
                self._root.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None

    def _schedule_poll(self) -> None:
        self._poll_id = self._root.after(self.poll_interval, self._poll)

    def _poll(self) -> None:
        self._poll_id = None
        while True:
            try:
                kind, payload = self._queue.get_nowait()
            except queue.Empty:
                self._schedule_poll()
                return
            if kind == "progress":
                self._on_progress(*payload)
                continue
            self._thread = None
            if kind == "done":
                self._on_done(payload)
            else:
                self._on_error(payload)
            return
