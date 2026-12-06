"""递归扫描文件夹中的图片和视频。"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import MediaKind, MediaFile, media_kind

log = logging.getLogger(__name__)

_DIGITS_RE = re.compile(r"(\d+)")


@dataclass
class ScanResult:
    """一次文件夹扫描的结果。"""

    root: Path
    files: list[MediaFile] = field(default_factory=list)  # 图片文件，按路径自然排序
    videos: int = 0  # 视频文件数（暂不参与匹配，为后续版本预留）
    others: int = 0  # 其他类型的文件数
    unreadable: list[str] = field(default_factory=list)  # 无权限访问的文件夹


def natural_key(text: str) -> tuple:
    """用于自然排序的键：IMG_2 排在 IMG_10 前面。"""
    return tuple(int(part) if part.isdigit() else part.lower() for part in _DIGITS_RE.split(text))


def scan_media(root: str | Path, *, recursive: bool = True, include_hidden: bool = False) -> ScanResult:
    """扫描文件夹，返回其中的图片文件。

    只按扩展名判断类型，不打开文件。默认跳过以点开头的隐藏文件和隐藏文件夹，不跟随符号链接目录。
    视频文件只统计数量。
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"文件夹不存在：{root}")

    result = ScanResult(root=root)

    def on_error(error: OSError) -> None:
        result.unreadable.append(getattr(error, "filename", "") or str(error))
        log.warning("无法访问文件夹：%s", error)

    for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
        dirnames[:] = sorted(d for d in dirnames if include_hidden or not d.startswith("."))
        for name in filenames:
            if not include_hidden and name.startswith("."):
                continue
            kind = media_kind(Path(name))
            if kind is None:
                result.others += 1
            elif kind is MediaKind.VIDEO:
                result.videos += 1
            else:
                path = Path(dirpath) / name
                if path.is_file():
                    result.files.append(MediaFile(path=path, kind=kind))
        if not recursive:
            break

    result.files.sort(key=lambda f: natural_key(str(f.path)))
    if result.videos:
        log.info("扫描到 %d 个视频文件；视频匹配将在后续版本支持，本次已跳过", result.videos)
    return result
