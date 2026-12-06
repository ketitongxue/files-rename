"""SIFT 特征提取：把图片转换成可用于匹配的特征点和描述子。

候选图片的特征会按「文件内容哈希 + 提取参数」缓存到磁盘，重复匹配时不必重新计算；
文件改名不会导致缓存失效。
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np

from .imaging import decode_image, resize_max_side
from .models import MediaFile

log = logging.getLogger(__name__)

CACHE_VERSION = "sift-v1"  # 提取方式变化时递增，旧缓存自动失效
DESCRIPTOR_SIZE = 128


@dataclass
class Features:
    """一张图片的 SIFT 特征。"""

    points: np.ndarray  # (N, 2) float32，特征点坐标 (x, y)
    descriptors: np.ndarray  # (N, 128) float32，描述子
    width: int
    height: int
    incomplete: bool = False  # 图片文件不完整（被截断），特征只覆盖了能读出的部分

    @property
    def count(self) -> int:
        return len(self.descriptors)

    @property
    def empty(self) -> bool:
        return len(self.descriptors) == 0


def content_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


class FeatureExtractor:
    """SIFT 特征提取器。线程安全。"""

    def __init__(
        self,
        *,
        max_side: int = 1024,
        max_features: int = 1500,
        cache_dir: Path | None = None,
        workers: int | None = None,
    ) -> None:
        self.max_side = max_side  # 提取前把图片缩到最长边不超过该值（像素）
        self.max_features = max_features  # 每张图片最多保留的特征点数（保留响应最强的）
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.workers = workers or min(4, os.cpu_count() or 1)
        self.cache_hits = 0
        self.cache_misses = 0
        self._local = threading.local()
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 计算 ----------

    def _sift(self) -> cv2.SIFT:
        sift = getattr(self._local, "sift", None)
        if sift is None:
            sift = cv2.SIFT_create(nfeatures=self.max_features)
            self._local.sift = sift
        return sift

    def compute(self, image: np.ndarray, max_side: int | None = None) -> Features:
        """对一张 BGR 图片提取特征。max_side 为 None 时使用提取器的默认值。"""
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        gray = resize_max_side(gray, self.max_side if max_side is None else max_side)
        keypoints, descriptors = self._sift().detectAndCompute(gray, None)
        height, width = gray.shape[:2]
        if descriptors is None:
            return Features(np.zeros((0, 2), np.float32), np.zeros((0, DESCRIPTOR_SIZE), np.float32), width, height)
        points = np.float32([kp.pt for kp in keypoints]).reshape(-1, 2)
        descriptors = np.ascontiguousarray(descriptors, dtype=np.float32)
        return Features(points, descriptors, width, height)

    def extract_bytes(self, data: bytes, max_side: int | None = None, name: str = "") -> Features | None:
        """提取图片字节的特征（用于 Excel 截图，不缓存）。无法解码时返回 None。"""
        image, incomplete = decode_image(data, name)
        if image is None:
            return None
        features = self.compute(image, max_side=max_side)
        features.incomplete = incomplete
        return features

    def extract_file(self, path: Path) -> Features | None:
        """提取图片文件的特征，结果写入磁盘缓存。无法读取或解码时返回 None。"""
        try:
            data = path.read_bytes()
        except OSError as exc:
            log.warning("无法读取文件 %s：%s", path, exc)
            return None
        cache_path = self._cache_path(data)
        if cache_path is not None:
            cached = _load_cache(cache_path)
            if cached is not None:
                self.cache_hits += 1
                return cached
            self.cache_misses += 1
        image, incomplete = decode_image(data, f"图片文件「{path.name}」")
        if image is None:
            return None
        features = self.compute(image)
        features.incomplete = incomplete
        if cache_path is not None:
            _save_cache(cache_path, features)
        return features

    def extract_files(
        self,
        files: Iterable[MediaFile | Path],
        *,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[Path, Features | None]:
        """多线程提取一批文件的特征。

        返回 {路径: 特征}，无法解码的文件对应的值为 None。
        progress(done, total) 在每个文件处理完后调用；cancel 被置位后尽快停止，未处理的文件不在结果中。
        """
        paths = [item.path if isinstance(item, MediaFile) else Path(item) for item in files]
        result: dict[Path, Features | None] = {}
        total = len(paths)
        if not total:
            return result
        done = 0
        if self.workers > 1:
            executor = ThreadPoolExecutor(max_workers=self.workers, initializer=_single_threaded_cv)
        else:
            executor = ThreadPoolExecutor(max_workers=1)
        with executor:
            futures = {executor.submit(self.extract_file, path): path for path in paths}
            for future in as_completed(futures):
                if cancel is not None and cancel.is_set():
                    for pending in futures:
                        pending.cancel()
                    break
                path = futures[future]
                try:
                    result[path] = future.result()
                except Exception:  # 单个文件出错不影响其余文件
                    log.exception("提取特征失败：%s", path)
                    result[path] = None
                done += 1
                if progress is not None:
                    progress(done, total)
        return result

    # ---------- 缓存 ----------

    def _cache_path(self, data: bytes) -> Path | None:
        if self.cache_dir is None:
            return None
        digest = content_hash(data)
        return self.cache_dir / digest[:2] / f"{digest}-{self.max_side}-{self.max_features}-{CACHE_VERSION}.npz"

    def clear_cache(self) -> None:
        """删除全部特征缓存。"""
        if self.cache_dir is not None:
            if self.cache_dir.is_dir():
                shutil.rmtree(self.cache_dir)
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def cache_size_bytes(self) -> int:
        if not self.cache_dir or not self.cache_dir.is_dir():
            return 0
        return sum(path.stat().st_size for path in self.cache_dir.rglob("*.npz"))


def _single_threaded_cv() -> None:
    """线程池里每个线程只让 OpenCV 用一个内部线程，避免线程数过度膨胀。"""
    cv2.setNumThreads(1)


def _save_cache(path: Path, features: Features) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再原子替换，中途退出不会留下半截缓存。
        # np.savez 要求文件名以 .npz 结尾，否则会再追加一次后缀。
        temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp.npz")
        np.savez(
            temp,
            points=features.points,
            descriptors=features.descriptors,
            size=np.array([features.width, features.height]),
            incomplete=np.array(features.incomplete),
        )
        os.replace(temp, path)
    except OSError as exc:
        log.warning("写入特征缓存失败：%s", exc)


def _load_cache(path: Path) -> Features | None:
    if not path.is_file():
        return None
    try:
        with np.load(path) as archive:
            size = archive["size"]
            return Features(
                points=archive["points"],
                descriptors=archive["descriptors"],
                width=int(size[0]),
                height=int(size[1]),
                incomplete="incomplete" in archive and bool(archive["incomplete"]),
            )
    except Exception:  # 缓存损坏：删掉后重新计算
        log.warning("特征缓存已损坏，将重新计算：%s", path)
        try:
            path.unlink()
        except OSError:
            pass
        return None
