"""SIFT 特征提取的测试：提取结果、磁盘缓存、多线程与取消。"""

from __future__ import annotations

import hashlib
import threading

import numpy as np
import pytest

import helpers as h
from files_rename.core.features import CACHE_VERSION, FeatureExtractor, content_hash
from files_rename.core.models import MediaKind, MediaFile


@pytest.fixture
def photo():
    return h.synth_photo(11)


def write_photo(path, seed, size=(640, 480), ext=".png"):
    width, height = size
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(h.encode(h.synth_photo(seed, width, height), ext))
    return path


# ---------- 提取 ----------


def test_features_have_expected_shape_and_type(photo):
    features = FeatureExtractor().compute(photo)
    assert features.descriptors.dtype == np.float32 and features.descriptors.shape[1] == 128
    assert features.points.dtype == np.float32 and features.points.shape[1] == 2
    assert features.count == len(features.points) == len(features.descriptors)
    assert features.count > 500  # 纹理丰富的图片应能提取到大量特征点
    assert (features.width, features.height) == (960, 640)
    # 特征点坐标都在图片范围内
    assert features.points[:, 0].min() >= 0 and features.points[:, 0].max() < 960
    assert features.points[:, 1].min() >= 0 and features.points[:, 1].max() < 640


def test_compute_is_deterministic(photo):
    extractor = FeatureExtractor()
    first, second = extractor.compute(photo), extractor.compute(photo)
    assert np.array_equal(first.points, second.points)
    assert np.array_equal(first.descriptors, second.descriptors)


def test_large_images_are_downscaled(photo):
    big = h.scale(photo, 4)  # 3840x2560
    features = FeatureExtractor(max_side=1024).compute(big)
    assert (features.width, features.height) == (1024, 683)
    uncapped = FeatureExtractor().compute(big, max_side=4000)
    assert (uncapped.width, uncapped.height) == (3840, 2560)


def test_feature_count_is_capped(photo):
    uncapped = FeatureExtractor(max_features=0).compute(photo).count
    assert uncapped > 800
    # OpenCV 的 nfeatures 只是近似上限，实际数量可能略有出入
    assert 180 <= FeatureExtractor(max_features=200).compute(photo).count <= 220


def test_blank_image_has_no_features():
    features = FeatureExtractor().compute(np.full((200, 300, 3), 128, np.uint8))
    assert features.empty and features.count == 0
    assert features.descriptors.shape == (0, 128)


def test_extract_bytes_decodes_and_returns_none_for_garbage(photo):
    extractor = FeatureExtractor()
    features = extractor.extract_bytes(h.encode(photo, ".jpg", 90))
    assert features is not None and features.count > 300
    assert extractor.extract_bytes(b"not an image") is None
    assert extractor.extract_bytes(b"") is None


# ---------- 缓存 ----------


def test_extract_file_caches_by_content(tmp_path, photo):
    path = write_photo(tmp_path / "IMG_0001.JPG", 21, ext=".jpg")
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1)

    first = extractor.extract_file(path)
    assert extractor.cache_hits == 0 and extractor.cache_misses == 1
    second = extractor.extract_file(path)
    assert extractor.cache_hits == 1 and extractor.cache_misses == 1
    assert np.array_equal(first.points, second.points) and np.array_equal(first.descriptors, second.descriptors)
    assert extractor.cache_size_bytes() > 0


def test_cache_survives_rename_and_ignores_path(tmp_path):
    original = write_photo(tmp_path / "IMG_0001.JPG", 31, ext=".jpg")
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1)
    first = extractor.extract_file(original)
    renamed = original.with_name("张三 的照片.JPG")
    original.rename(renamed)
    second = extractor.extract_file(renamed)
    assert extractor.cache_misses == 1 and extractor.cache_hits == 1
    assert np.array_equal(first.descriptors, second.descriptors)


def test_cache_is_per_parameters(tmp_path):
    path = write_photo(tmp_path / "a.png", 41)
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1, max_features=100)
    extractor.extract_file(path)
    other = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1, max_features=50)
    assert other.extract_file(path).count <= 60
    assert other.cache_misses == 1  # 参数不同，不能复用旧缓存
    assert extractor.extract_file(path).count >= 90
    assert extractor.cache_hits == 1


def test_corrupt_cache_file_is_recomputed(tmp_path):
    path = write_photo(tmp_path / "a.png", 51)
    cache_dir = tmp_path / "cache"
    extractor = FeatureExtractor(cache_dir=cache_dir, workers=1)
    first = extractor.extract_file(path)
    cache_file = next(cache_dir.rglob(f"*-{CACHE_VERSION}.npz"))
    cache_file.write_bytes(b"broken")
    second = extractor.extract_file(path)
    assert np.array_equal(first.descriptors, second.descriptors)
    assert extractor.cache_misses == 2


def test_undecodable_file_is_not_cached_and_returns_none(tmp_path):
    path = tmp_path / "坏图.jpg"
    path.write_bytes(b"\xff\xd8\xff" + b"\x00" * 40)
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1)
    assert extractor.extract_file(path) is None
    assert extractor.extract_file(tmp_path / "不存在.jpg") is None
    assert extractor.cache_size_bytes() == 0


def test_incomplete_photo_is_flagged_and_the_flag_survives_cache(tmp_path):
    """不完整的照片（被截断）仍然提取特征，并带上「不完整」标记；命中缓存时标记不能丢。"""
    path = write_photo(tmp_path / "IMG_0001.JPG", 61, ext=".jpg")
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1)
    first = extractor.extract_file(path)
    assert first is not None and first.count > 100 and first.incomplete is True
    second = extractor.extract_file(path)
    assert extractor.cache_hits == 1 and second.incomplete is True
    assert np.array_equal(first.descriptors, second.descriptors)

    complete = write_photo(tmp_path / "IMG_0002.JPG", 61, ext=".jpg")
    assert extractor.extract_file(complete).incomplete is False


def test_clear_cache(tmp_path):
    path = write_photo(tmp_path / "a.png", 61)
    extractor = FeatureExtractor(cache_dir=tmp_path / "cache", workers=1)
    extractor.extract_file(path)
    assert extractor.cache_size_bytes() > 0
    extractor.clear_cache()
    assert extractor.cache_size_bytes() == 0
    extractor.extract_file(path)
    assert extractor.cache_misses == 2


def test_content_hash_is_stable():
    digest = content_hash(b"abc")
    assert len(digest) == 32 and digest == hashlib.blake2b(b"abc", digest_size=16).hexdigest()
    assert content_hash(b"abc") != content_hash(b"abd")


# ---------- 批量提取 ----------


def test_extract_files_matches_single_results(tmp_path):
    paths = [write_photo(tmp_path / f"IMG_{i:04d}.jpg", 100 + i, size=(320, 240), ext=".jpg") for i in range(12)]
    (tmp_path / "坏图.jpg").write_bytes(b"broken")
    paths.append(tmp_path / "坏图.jpg")
    extractor = FeatureExtractor(workers=4)
    results = extractor.extract_files([MediaFile(p, MediaKind.IMAGE) for p in paths])
    assert set(results) == set(paths)
    for path in paths:
        expected = FeatureExtractor().extract_file(path)
        if expected is None:
            assert results[path] is None
        else:
            assert np.array_equal(results[path].descriptors, expected.descriptors), path


def test_extract_files_reports_progress(tmp_path):
    paths = [write_photo(tmp_path / f"{i}.png", 200 + i, size=(160, 120)) for i in range(6)]
    calls = []
    results = FeatureExtractor(workers=3).extract_files(paths, progress=lambda done, total: calls.append((done, total)))
    assert len(results) == 6
    assert calls[0] == (1, 6) and calls[-1] == (6, 6)
    assert [done for done, _ in calls] == list(range(1, 7))


def test_extract_files_stops_when_cancelled(tmp_path):
    paths = [write_photo(tmp_path / f"{i}.jpg", 300 + i, size=(640, 480), ext=".jpg") for i in range(40)]
    cancel = threading.Event()
    done = [0]

    def on_progress(done_count, total):
        done[0] = done_count
        cancel.set()

    results = FeatureExtractor(workers=2).extract_files(paths, progress=on_progress, cancel=cancel)
    assert len(results) < len(paths)  # 取消后不再处理剩余文件
    assert len(results) >= 1


def test_no_cache_directory_means_no_disk_writes(tmp_path, photo):
    path = write_photo(tmp_path / "a.png", 71)
    FeatureExtractor(workers=1).extract_file(path)
    assert [p.name for p in tmp_path.iterdir()] == ["a.png"]
