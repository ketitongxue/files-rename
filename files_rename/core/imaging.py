"""图片加载、格式识别与预览缩放。"""

from __future__ import annotations

import io
import logging
import threading
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

_pillow_lock = threading.Lock()  # Pillow 的「容忍截断」是全局开关，多线程解码时不能同时改它


def _quiet_opencv() -> None:
    """关闭 OpenCV 的终端日志（例如损坏文件解码失败时的报错），改由本模块记录。

    OpenCV 4.x 与 5.x 的日志接口不同；都不可用时也不影响功能。
    """
    try:
        opencv_logging = cv2.utils.logging  # type: ignore[attr-defined]
        if hasattr(opencv_logging, "setLogLevel"):
            opencv_logging.setLogLevel(opencv_logging.LOG_LEVEL_ERROR)
        else:
            opencv_logging.setLevel(opencv_logging.LogLevel.ERROR)
    except Exception:
        pass


_quiet_opencv()


def sniff_image_format(data: bytes) -> str:
    """根据文件头判断图片格式；无法识别时返回空字符串。"""
    if len(data) < 12:
        return ""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data.startswith(b"BM"):
        return "bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if data[4:8] == b"ftyp":
        return "heic"
    if len(data) > 44 and data[40:44] == b" EMF":
        return "emf"
    if data[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00"):
        return "wmf"
    return ""


def _decode_with_pillow(data: bytes, *, lenient: bool = False) -> np.ndarray | None:
    """用 Pillow 解码，返回 BGR。

    用于 OpenCV 解不了的图片：HEIC 等格式，以及不完整的文件。
    lenient 为 True 时容忍截断的文件：能读出的部分照常解码，其余部分留空。拷贝或下载中断的照片在
    看图软件里通常也能打开，这里和它们保持一致，免得出现「照片明明能看，却怎么都匹配不上」。
    """
    try:
        from PIL import Image, ImageFile, ImageOps
    except ImportError:
        return None
    try:
        with _pillow_lock:
            previous = ImageFile.LOAD_TRUNCATED_IMAGES
            ImageFile.LOAD_TRUNCATED_IMAGES = previous or lenient
            try:
                with Image.open(io.BytesIO(data)) as im:
                    rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
            finally:
                ImageFile.LOAD_TRUNCATED_IMAGES = previous
    except Exception:
        return None
    if rgb.size == 0:
        return None
    return np.ascontiguousarray(rgb[:, :, ::-1])


_heic_hint_shown = False


def decode_image(data: bytes, name: str = "") -> tuple[np.ndarray | None, bool]:
    """把图片字节解码为 BGR 彩色图，返回 (图片, 文件是否不完整)；完全无法解码时图片为 None。

    依次尝试 OpenCV、Pillow、Pillow 宽容模式（容忍截断）。前两步都失败而第三步成功，说明文件不完整，
    调用方可以据此提醒用户。name 是这个文件在日志里的叫法。
    """
    global _heic_hint_shown
    if not data:
        return None, False
    if sniff_image_format(data) == "heic" and not _heic_hint_shown:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except Exception:  # 未安装，或动态库加载失败
            _heic_hint_shown = True
            log.warning("检测到 HEIC/HEIF 图片，但未安装 HEIC 支持。请执行：pip install pillow-heif")
    try:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        img = None
    if img is None or img.size == 0:
        img = _decode_with_pillow(data)
    if img is not None:
        return img, False
    img = _decode_with_pillow(data, lenient=True)
    if img is None:
        return None, False
    log.warning("%s不完整（可能是拷贝或下载中断），已按能读出的部分处理。", name or "图片文件")
    return img, True


def decode_image_bytes(data: bytes, name: str = "") -> np.ndarray | None:
    """把图片字节解码为 BGR 彩色图；失败返回 None。只关心图片内容时用这个函数。

    JPEG 会自动按 EXIF 方向摆正，与看图软件、截图里看到的方向一致。
    HEIC/HEIF 依赖可选的 pillow-heif，未安装时解码失败并给出一次提示。
    """
    return decode_image(data, name)[0]


def read_image_file(path: Path) -> np.ndarray | None:
    """读取并解码图片文件。

    用 Python 读取字节再交给 OpenCV 解码，这样 Windows 下的中文路径也能正常处理
    （cv2.imread 在 Windows 上不支持非 ASCII 路径）。
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        log.warning("无法读取文件 %s：%s", path, exc)
        return None
    return decode_image_bytes(data, f"图片文件「{path.name}」")


def resize_max_side(img: np.ndarray, max_side: int) -> np.ndarray:
    """等比缩放，使最长边不超过 max_side；已经足够小时原样返回。"""
    height, width = img.shape[:2]
    longest = max(height, width)
    if longest <= max_side:
        return img
    scale = max_side / longest
    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(img, new_size, interpolation=cv2.INTER_AREA)


def fit_box(img: np.ndarray, box_w: int, box_h: int) -> np.ndarray:
    """等比缩放到正好能放进 box_w × box_h 的方框内（不放大）。"""
    height, width = img.shape[:2]
    scale = min(box_w / width, box_h / height, 1.0)
    if scale >= 1.0:
        return img
    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(img, new_size, interpolation=cv2.INTER_AREA)


def encode_png(img: np.ndarray) -> bytes:
    """编码为 PNG 字节，供界面显示。"""
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else b""
