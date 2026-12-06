"""目标文件名的规范化：保留原文件的扩展名，处理文件系统不允许的字符。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import MEDIA_EXTENSIONS

# Windows 文件名中不允许出现的字符。macOS 上没有这么多限制，
# 但一并规避，保证改名后的文件拷到 Windows 也能用。
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
# 主文件名的 UTF-8 字节数上限。大多数文件系统限制整个文件名不超过 255 字节，
# 这里给扩展名和重名序号「 (123)」留出余量（一个汉字占 3 字节，200 字节约合 66 个汉字）。
MAX_BASE_BYTES = 200


@dataclass
class TargetName:
    """合成后的最终文件名。"""

    name: str  # 最终文件名（含扩展名）
    base: str  # 主文件名（不含扩展名）
    ext: str  # 原文件的扩展名，含点，保留原有大小写
    notes: list[str] = field(default_factory=list)  # 处理说明，例如替换了非法字符


def build_target_name(target: str, original_ext: str) -> TargetName | None:
    """把 Excel 里的目标文件名与原文件的扩展名合成最终文件名。

    - 目标文件名自带的图片 / 视频扩展名会被去掉，统一使用原文件的扩展名（保留大小写）；
    - 文件系统不允许的字符替换为下划线；
    - 目标文件名为空（或清洗后为空）时返回 None。
    """
    text = target.strip()
    if not text:
        return None
    notes: list[str] = []
    dot = text.rfind(".")
    if dot > 0 and text[dot:].lower() in MEDIA_EXTENSIONS:
        if text[dot:].lower() != original_ext.lower():
            notes.append(f"目标文件名的扩展名「{text[dot:]}」与原文件「{original_ext}」不同，已保留原扩展名")
        text = text[:dot]
    base = sanitize_base_name(text, notes)
    if not base:
        return None
    return TargetName(name=base + original_ext, base=base, ext=original_ext, notes=notes)


def sanitize_base_name(text: str, notes: list[str]) -> str:
    """清洗主文件名：替换非法字符、去掉首尾的点和空格、避开 Windows 保留名称、限制长度。"""
    cleaned = _INVALID_CHARS.sub("_", text)
    if cleaned != text:
        notes.append("文件名中有文件系统不允许的字符，已替换为下划线")
    stripped = cleaned.strip(" .")
    if cleaned.startswith((".", " ")):
        notes.append("文件名不能以点或空格开头（否则在 macOS / Linux 上会被隐藏），已去掉")
    cleaned = stripped
    if not cleaned:
        return ""
    if cleaned.upper().split(".")[0] in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
        notes.append(f"「{text}」是 Windows 的保留名称，已在开头加下划线")
    if len(cleaned.encode("utf-8")) > MAX_BASE_BYTES:
        while cleaned and len(cleaned.encode("utf-8")) > MAX_BASE_BYTES:
            cleaned = cleaned[:-1]
        notes.append(f"文件名过长，已截短到 {MAX_BASE_BYTES} 字节以内")
    return cleaned
