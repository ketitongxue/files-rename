"""应用数据目录（日志、特征缓存）的位置，Windows / macOS / Linux 通用。"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "files_rename"


def app_data_dir() -> Path:
    """应用数据目录：Windows 在 %LOCALAPPDATA%，macOS 在 ~/Library/Application Support，其他系统在 ~/.local/share。"""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / APP_NAME


def log_dir() -> Path:
    """运行日志和改名记录所在目录，不存在时创建。"""
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    """SIFT 特征缓存目录，不存在时创建。"""
    path = app_data_dir() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_logging(level: int = logging.INFO) -> Path | None:
    """把日志同时输出到终端和轮转文件，返回日志文件路径；日志文件写不了时返回 None。重复调用没有副作用。"""
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, RotatingFileHandler):
            return Path(handler.baseFilename)
    root.setLevel(level)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    # 终端输出被重定向到文件时，中文 Windows 默认用 GBK 编码；遇到编不了的字符（如文件名里的表情）改用转义，不报错
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="backslashreplace")
            except (ValueError, OSError):
                pass  # 流不支持重新配置时保持原样，不影响使用
    if sys.stderr is not None:  # 打包成不带控制台的程序时没有终端，只写日志文件
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)
    try:
        file_path = log_dir() / "app.log"
        file_handler = RotatingFileHandler(file_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError as exc:  # 日志只是辅助功能，写不了不能挡住程序启动
        logging.getLogger(__name__).warning("日志文件无法创建，这次运行不写日志文件：%s", exc)
        return None
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    return file_path
