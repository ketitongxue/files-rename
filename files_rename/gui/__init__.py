"""图形界面（tkinter / ttk，Python 标准库自带，Windows 和 macOS 通用）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _point_tcl_to_its_library() -> None:
    """告诉 Tcl 它自带的脚本库在哪里。

    用 uv 安装的 Python 在虚拟环境里以 python -m 或脚本方式启动时，Tk 可能找不到自带的脚本库，
    报错「Can't find a usable init.tcl」。脚本库其实在基础解释器的 lib 目录下，这里显式指定。
    其他安装方式（如 python.org 的官方版本）没有这个目录，不做任何改动。
    """
    if os.environ.get("TCL_LIBRARY"):
        return
    import tkinter

    libraries = Path(sys.base_prefix) / "lib"
    tcl_library = libraries / f"tcl{tkinter.TclVersion}"
    if (tcl_library / "init.tcl").is_file():
        os.environ["TCL_LIBRARY"] = str(tcl_library)
    tk_library = libraries / f"tk{tkinter.TkVersion}"
    if (tk_library / "tk.tcl").is_file() and not os.environ.get("TK_LIBRARY"):
        os.environ["TK_LIBRARY"] = str(tk_library)


_point_tcl_to_its_library()
