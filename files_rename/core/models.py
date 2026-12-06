"""核心数据模型：与界面无关的纯数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class MediaKind(str, Enum):
    IMAGE = "image"
    VIDEO = "video"


# 支持的媒体扩展名（统一小写）。视频目前只扫描、不参与匹配，为后续版本预留。
MEDIA_EXTENSIONS: dict[str, MediaKind] = {
    ".jpg": MediaKind.IMAGE,
    ".jpeg": MediaKind.IMAGE,
    ".png": MediaKind.IMAGE,
    ".bmp": MediaKind.IMAGE,
    ".gif": MediaKind.IMAGE,
    ".tif": MediaKind.IMAGE,
    ".tiff": MediaKind.IMAGE,
    ".webp": MediaKind.IMAGE,
    ".heic": MediaKind.IMAGE,
    ".heif": MediaKind.IMAGE,
    ".mp4": MediaKind.VIDEO,
    ".mov": MediaKind.VIDEO,
    ".m4v": MediaKind.VIDEO,
    ".avi": MediaKind.VIDEO,
    ".mkv": MediaKind.VIDEO,
    ".wmv": MediaKind.VIDEO,
    ".flv": MediaKind.VIDEO,
    ".webm": MediaKind.VIDEO,
    ".3gp": MediaKind.VIDEO,
    ".mts": MediaKind.VIDEO,
    ".m2ts": MediaKind.VIDEO,
}

IMAGE_EXTENSIONS = frozenset(e for e, k in MEDIA_EXTENSIONS.items() if k is MediaKind.IMAGE)
VIDEO_EXTENSIONS = frozenset(e for e, k in MEDIA_EXTENSIONS.items() if k is MediaKind.VIDEO)


def media_kind(path: Path) -> MediaKind | None:
    """按扩展名判断文件类型；不是媒体文件时返回 None。"""
    return MEDIA_EXTENSIONS.get(path.suffix.lower())


@dataclass(frozen=True)
class MediaFile:
    """待匹配的本地媒体文件。"""

    path: Path
    kind: MediaKind

    @property
    def ext(self) -> str:
        """原始扩展名（含点，保留大小写）。"""
        return self.path.suffix


class Placement(str, Enum):
    """Excel 内嵌图片的放置方式。"""

    FLOATING = "floating"  # 浮动图片（drawing 锚点）
    INCELL = "incell"      # 置于单元格内
    UNPLACED = "unplaced"  # 未能定位到单元格


PLACEMENT_LABELS = {
    Placement.FLOATING: "浮动图片",
    Placement.INCELL: "单元格内图片",
    Placement.UNPLACED: "未定位",
}

# OpenCV 无法解码、也无法匹配的图片格式
UNDECODABLE_FORMATS = frozenset({"emf", "wmf"})


@dataclass
class EmbeddedImage:
    """Excel 工作簿中的一张内嵌截图。"""

    index: int  # 展示用序号（从 1 开始）
    sheet: str
    data: bytes
    source: str  # 图片在 xlsx 包内的路径，如 xl/media/image1.png
    fmt: str = ""  # 嗅探出的图片格式（png / jpeg / emf ...），无法识别时为 ""
    placement: Placement = Placement.FLOATING
    cell: str | None = None  # 锚点或所在单元格，如 "B5"
    row: int | None = None  # 单元格行号（从 1 开始）
    col: int | None = None  # 单元格列号（从 1 开始）
    target_name: str = ""  # 目标文件名，可在结果表中修改
    name_cell: str | None = None  # 目标文件名所在单元格
    warnings: list[str] = field(default_factory=list)


class MatchStatus(str, Enum):
    """一条截图的匹配状态。"""

    MATCHED = "matched"  # 找到文件且置信度达到阈值
    LOW = "low"  # 找到候选但置信度不足
    AMBIGUOUS = "ambiguous"  # 多个文件难分伯仲
    UNMATCHED = "unmatched"  # 没有找到候选
    BAD_IMAGE = "bad_image"  # 截图无法解码或特征太少
    MANUAL = "manual"  # 人工指定了文件


STATUS_LABELS = {
    MatchStatus.MATCHED: "已匹配",
    MatchStatus.LOW: "置信度低",
    MatchStatus.AMBIGUOUS: "多个候选",
    MatchStatus.UNMATCHED: "未找到",
    MatchStatus.BAD_IMAGE: "截图无法识别",
    MatchStatus.MANUAL: "手动指定",
}


@dataclass
class Candidate:
    """一张截图与一个候选文件的匹配得分。"""

    file: MediaFile
    inliers: int  # RANSAC 几何验证后的内点数
    good: int  # 比率筛选后的初步匹配数
    coverage: float  # 内点数 / min(截图特征数, 候选图特征数)
    confidence: float  # 0-100


@dataclass
class MatchItem:
    """结果表中的一行：一张截图及其匹配结果。"""

    shot: EmbeddedImage
    best: Candidate | None = None
    alternatives: list[Candidate] = field(default_factory=list)  # 其他候选，按置信度降序
    status: MatchStatus = MatchStatus.UNMATCHED  # 自动匹配得出的状态
    issues: list[str] = field(default_factory=list)  # 需要人工处理的问题
    included: bool = False  # 用户是否勾选执行
    manual_file: Path | None = None  # 人工指定的文件；有值时优先于 best
    planned_name: str | None = None  # 计划阶段写入：最终文件名（含扩展名）
    renamed_to: Path | None = None  # 已重命名时的新路径

    @property
    def effective_status(self) -> MatchStatus:
        """界面和导出使用的状态：人工指定了文件时为「手动指定」。"""
        return MatchStatus.MANUAL if self.manual_file is not None else self.status

    @property
    def done(self) -> bool:
        return self.renamed_to is not None

    @property
    def confidence(self) -> float | None:
        return self.best.confidence if self.best is not None else None

    @property
    def target_name(self) -> str:
        return self.shot.target_name

    @property
    def matched_path(self) -> Path | None:
        if self.manual_file is not None:
            return self.manual_file
        if self.best is not None:
            return self.best.file.path
        return None
