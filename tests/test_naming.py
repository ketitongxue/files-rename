"""目标文件名规范化的测试：保留原扩展名、清理非法字符。"""

from __future__ import annotations

import pytest

from files_rename.core.naming import MAX_BASE_BYTES, build_target_name, sanitize_base_name


def name_of(target, ext):
    result = build_target_name(target, ext)
    return None if result is None else result.name


def test_original_extension_is_preserved_with_its_case():
    result = build_target_name("张三", ".JPG")
    assert (result.name, result.base, result.ext) == ("张三.JPG", "张三", ".JPG")
    assert result.notes == []


@pytest.mark.parametrize("ext", [".jpg", ".JPG", ".png", ".jpeg", ".PNG", ".heic", ".mp4"])
def test_extension_in_target_is_replaced_by_original(ext):
    assert name_of(f"李四{ext}", ".jpg") == "李四.jpg"
    assert name_of(f"李四{ext.upper()}", ".jpg") == "李四.jpg"


def test_mismatched_extension_is_reported():
    result = build_target_name("李四.png", ".jpg")
    assert result.name == "李四.jpg"
    assert result.notes == ["目标文件名的扩展名「.png」与原文件「.jpg」不同，已保留原扩展名"]
    assert build_target_name("李四.JPG", ".JPG").notes == []
    assert build_target_name("李四.jpg", ".JPG").notes == []  # 只是大小写不同，不算不一致


@pytest.mark.parametrize("target", ["2.5寸照片", "IMG_001 (2)", "v1.2", "张三.abc", "…"])
def test_dots_that_are_not_media_extensions_are_kept(target):
    assert name_of(target, ".jpg") == target + ".jpg"


@pytest.mark.parametrize("target", ["", "   ", "\t\n", "...", " . "])
def test_empty_names_are_rejected(target):
    assert build_target_name(target, ".jpg") is None


def test_surrounding_whitespace_is_stripped():
    assert name_of("  张三 照片  ", ".jpg") == "张三 照片.jpg"


def test_leading_dot_or_space_is_removed_so_the_file_stays_visible():
    result = build_target_name(".隐藏名", ".jpg")
    assert result.name == "隐藏名.jpg"
    assert result.notes == ["文件名不能以点或空格开头（否则在 macOS / Linux 上会被隐藏），已去掉"]


def test_invalid_characters_are_replaced():
    result = build_target_name('a<b>:c/d\\e|f?g*"h', ".jpg")
    assert result.name == "a_b__c_d_e_f_g__h.jpg"
    assert result.notes == ["文件名中有文件系统不允许的字符，已替换为下划线"]


def test_line_breaks_are_replaced():
    assert name_of("张三\n照片", ".jpg") == "张三_照片.jpg"


def test_trailing_dots_and_spaces_are_removed():
    assert name_of("张三... ", ".jpg") == "张三.jpg"
    assert name_of(" ...张三", ".jpg") == "张三.jpg"


@pytest.mark.parametrize("reserved", ["CON", "con", "PRN", "AUX", "NUL", "com1", "LPT9", "CON.txt"])
def test_windows_reserved_names_are_avoided(reserved):
    result = build_target_name(reserved, ".jpg")
    assert result.name.startswith("_") and result.name.endswith(".jpg")
    assert any("保留名称" in note for note in result.notes)


def test_long_names_are_truncated_by_bytes():
    result = build_target_name("张" * 100, ".jpg")
    assert result.base == "张" * 66  # 198 字节
    assert len(result.base.encode("utf-8")) <= MAX_BASE_BYTES
    assert any("过长" in note for note in result.notes)


def test_truncation_never_splits_a_character():
    notes = []
    base = sanitize_base_name("a" * 199 + "é" + "z" * 20, notes)
    assert base == "a" * 199 and base.encode("utf-8") == b"a" * 199


def test_short_names_are_not_truncated():
    notes = []
    assert sanitize_base_name("张三", notes) == "张三" and notes == []
