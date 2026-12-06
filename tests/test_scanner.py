"""文件夹扫描与图片加载的测试。"""

from __future__ import annotations

import io
import logging

import cv2
import numpy as np
import pytest
from PIL import Image

import helpers as h
from files_rename.core.imaging import (
    decode_image,
    decode_image_bytes,
    encode_png,
    fit_box,
    read_image_file,
    resize_max_side,
    sniff_image_format,
)
from files_rename.core.models import MediaKind
from files_rename.core.scanner import natural_key, scan_media


def touch(path, content=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ---------- 扫描 ----------


@pytest.fixture
def media_tree(tmp_path):
    root = tmp_path / "照片"
    files = [
        touch(root / "IMG_10.jpg"),
        touch(root / "IMG_2.jpg"),
        touch(root / "IMG_1.PNG"),
        touch(root / "旅游" / "风景.jpeg"),
        touch(root / "旅游" / "二级" / "a.bmp"),
        touch(root / "旅游" / "二级" / "v.mp4"),
        touch(root / "说明.txt"),
        touch(root / "表格.xlsx"),
        touch(root / ".隐藏.jpg"),
        touch(root / ".隐藏目录" / "x.jpg"),
        touch(root / "旅游" / ".DS_Store"),
    ]
    return root, files


def test_scan_is_recursive_and_sorts_naturally(media_tree):
    root, _ = media_tree
    result = scan_media(root)
    # 先按文件夹路径排序（二级 < 风景），文件夹内按文件名自然排序
    assert [f.path.name for f in result.files] == ["IMG_1.PNG", "IMG_2.jpg", "IMG_10.jpg", "a.bmp", "风景.jpeg"]
    assert all(f.kind is MediaKind.IMAGE for f in result.files)
    assert result.videos == 1
    assert result.others == 2  # 说明.txt、表格.xlsx（.DS_Store 是隐藏文件，已跳过）
    assert result.unreadable == []


def test_scan_top_level_only(media_tree):
    root, _ = media_tree
    result = scan_media(root, recursive=False)
    assert [f.path.name for f in result.files] == ["IMG_1.PNG", "IMG_2.jpg", "IMG_10.jpg"]


def test_scan_hidden_entries_are_skipped_unless_requested(media_tree):
    root, _ = media_tree
    assert scan_media(root).others == 2  # .DS_Store 是隐藏文件，默认跳过
    assert scan_media(root, include_hidden=True).others == 3
    names = [f.path.name for f in scan_media(root, include_hidden=True).files]
    assert ".隐藏.jpg" in names and "x.jpg" in names


def test_scan_extension_matching_is_case_insensitive_and_keeps_original(tmp_path):
    touch(tmp_path / "A.JpG")
    touch(tmp_path / "b.TIFF")
    touch(tmp_path / "c.WebP")
    touch(tmp_path / "d.HEIC")
    touch(tmp_path / "e.jpgx")
    touch(tmp_path / "f.jpg.txt")
    result = scan_media(tmp_path)
    assert [f.path.name for f in result.files] == ["A.JpG", "b.TIFF", "c.WebP", "d.HEIC"]
    assert [f.ext for f in result.files] == [".JpG", ".TIFF", ".WebP", ".HEIC"]


def test_scan_does_not_follow_symlinked_directories(tmp_path):
    real = touch(tmp_path / "真实" / "a.jpg")
    touch(tmp_path / "入口", content=b"")
    (tmp_path / "入口").unlink()
    try:
        (tmp_path / "入口").symlink_to(real.parent, target_is_directory=True)
    except OSError as exc:  # Windows 的普通账户默认不允许创建符号链接
        pytest.skip(f"当前系统不允许创建符号链接：{exc}")
    result = scan_media(tmp_path)
    assert [f.path for f in result.files] == [real]


def test_scan_missing_folder_raises(tmp_path):
    with pytest.raises(NotADirectoryError):
        scan_media(tmp_path / "不存在")


def test_natural_key():
    assert sorted(["IMG_10.jpg", "IMG_2.jpg", "img_1.jpg"], key=natural_key) == ["img_1.jpg", "IMG_2.jpg", "IMG_10.jpg"]


# ---------- 格式识别与解码 ----------


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"\x89PNG\r\n\x1a\n" + bytes(20), "png"),
        (b"\xff\xd8\xff\xe0" + bytes(20), "jpeg"),
        (b"GIF89a" + bytes(20), "gif"),
        (b"BM" + bytes(20), "bmp"),
        (b"RIFF" + bytes(4) + b"WEBP" + bytes(20), "webp"),
        (b"II*\x00" + bytes(20), "tiff"),
        (b"MM\x00*" + bytes(20), "tiff"),
        (bytes(4) + b"ftypheic" + bytes(20), "heic"),
        (b"\x01\x00\x00\x00" + bytes(36) + b" EMF" + bytes(20), "emf"),
        (b"\xd7\xcd\xc6\x9a" + bytes(20), "wmf"),
        (b"not an image at all........", ""),
        (b"short", ""),
        (b"", ""),
    ],
)
def test_sniff_image_format(data, expected):
    assert sniff_image_format(data) == expected


def test_decode_png_jpeg_bmp_tiff_webp():
    img = h.synth_photo(3, 120, 90, shapes=4)
    for ext in (".png", ".jpg", ".bmp", ".tiff", ".webp"):
        decoded = decode_image_bytes(h.encode(img, ext))
        assert decoded is not None and decoded.shape == img.shape, ext
        assert np.abs(decoded.astype(int) - img.astype(int)).mean() < (12 if ext == ".jpg" else 2), ext


def test_decode_gray_palette_and_16bit_images_become_bgr():
    gray = (np.arange(30 * 40).reshape(30, 40) % 256).astype(np.uint8)
    palette = cv2.applyColorMap(gray, cv2.COLORMAP_JET)
    indexed = np.array(Image.fromarray(palette[:, :, ::-1]).convert("P"))
    wide = (gray.astype(np.uint16) * 257)
    for img, mode in ((gray, "L"), (indexed, "P"), (wide, "I;16")):
        pil = Image.fromarray(img).convert(mode) if mode != "L" else Image.fromarray(img)
        buffer = io.BytesIO()
        pil.save(buffer, "PNG")
        decoded = decode_image_bytes(buffer.getvalue())
        assert decoded is not None and decoded.ndim == 3 and decoded.shape[2] == 3, mode


def test_decode_applies_exif_orientation():
    img = np.zeros((100, 200, 3), np.uint8)
    img[:50] = (0, 0, 255)  # 上半部分是红色
    exif = Image.Exif()
    exif[0x0112] = 6  # 需要顺时针旋转 90°
    buffer = io.BytesIO()
    Image.fromarray(img[:, :, ::-1]).save(buffer, "JPEG", quality=95, exif=exif.tobytes())

    decoded = decode_image_bytes(buffer.getvalue())
    assert decoded.shape[:2] == (200, 100)
    assert decoded[:, 60:, 2].mean() > 200 and decoded[:, :40].max() == 0  # 红色区域转到了右侧


def test_decode_failure_returns_none():
    assert decode_image_bytes(b"") is None
    assert decode_image_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 30) is None
    assert decode_image_bytes(b"\xff\xd8\xff\xe0" + bytes(64)) is None  # 只有文件头，没有任何图像数据
    assert decode_image_bytes(b"not an image at all........") is None


def test_incomplete_file_is_decoded_as_far_as_possible(caplog):
    """拷贝或下载中断的图片在看图软件里能打开，这里也要尽量读出，并说明文件不完整。"""
    img = h.synth_photo(1, 160, 120, shapes=6)
    complete = h.encode(img, ".jpg")

    with caplog.at_level(logging.WARNING, logger="files_rename.core.imaging"):
        full, complete_flag = decode_image(complete, "图片文件「IMG_1.jpg」")
        truncated, incomplete = decode_image(complete[: len(complete) // 2], "图片文件「IMG_1.jpg」")
    assert full is not None and complete_flag is False
    assert truncated is not None and incomplete is True and truncated.shape == img.shape
    assert np.abs(truncated[:20].astype(int) - img[:20].astype(int)).mean() < 20  # 前半段与完整文件一致
    messages = [record.getMessage() for record in caplog.records]
    assert any("IMG_1.jpg" in message and "不完整" in message for message in messages)
    assert sum("不完整" in message for message in messages) == 1  # 完整的文件不提示


def test_read_image_file_handles_non_ascii_path(tmp_path):
    path = touch(tmp_path / "中文 目录" / "张三 的照片.jpg", h.encode(h.synth_photo(2, 64, 48), ".jpg"))
    img = read_image_file(path)
    assert img is not None and img.shape[:2] == (48, 64)
    assert read_image_file(tmp_path / "不存在.jpg") is None


# ---------- 缩放 ----------


def test_resize_max_side():
    img = np.zeros((300, 600, 3), np.uint8)
    assert resize_max_side(img, 1000) is img  # 足够小时原样返回
    assert resize_max_side(img, 300).shape[:2] == (150, 300)
    assert resize_max_side(img, 37).shape[:2] == (18, 37)


def test_fit_box_never_upscales():
    small = np.zeros((10, 20, 3), np.uint8)
    assert fit_box(small, 300, 200) is small
    assert fit_box(np.zeros((400, 200, 3), np.uint8), 300, 200).shape[:2] == (200, 100)
    assert fit_box(np.zeros((1, 5000, 3), np.uint8), 300, 200).shape[:2] == (1, 300)


def test_encode_png_roundtrip():
    img = h.synth_photo(5, 40, 30, shapes=2)
    assert decode_image_bytes(encode_png(img)).shape == img.shape
