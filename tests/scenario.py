"""端到端测试用的完整场景：一个 Excel 文件 + 一个图片文件夹。

场景中刻意包含了各种需要人工处理的情况：
空的目标文件名、重复的目标文件名、两条截图对应同一个文件、截图对应的文件不在文件夹里、
无法识别的截图、损坏的图片文件、视频文件、子文件夹里的图片。
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import cv2
import numpy as np
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage

import helpers as h

# 文件夹里的图片：文件名 → 合成照片的 seed
TOP_PHOTOS = {f"IMG_{i:04d}.jpg": 500 + i for i in range(1, 9)}
SUB_PHOTOS = {f"IMG_{i:04d}.jpg": 510 + i for i in range(101, 103)}
MISSING_SEED = 777  # 截图对应的照片不在文件夹里

# Excel 的行：(截图说明, 目标文件名)。截图说明见 _screenshot()。
ROWS = [
    ("scale:IMG_0001.jpg", "张三"),
    ("crop:IMG_0002.jpg", "李四"),
    ("scale:IMG_0003.jpg", ""),  # 缺少目标文件名
    ("scale:IMG_0101.jpg", "王五"),  # 图片在子文件夹里
    ("scale:IMG_0004.jpg", "赵六"),
    ("crop:IMG_0005.jpg", "赵六"),  # 目标文件名重复
    ("scale:MISSING", "孙七"),  # 截图对应的文件不在文件夹里
    ("scale:IMG_0001.jpg", "周八"),  # 与第 1 行是同一张截图，匹配到同一个文件
    ("blank", "吴九"),  # 纯色截图，没有特征点
]
HEADER = ("序号", "截图", "目标文件名")


def photo(seed: int) -> np.ndarray:
    return h.synth_photo(seed, 960, 640)


def _screenshot(spec: str) -> bytes:
    """按说明生成一张模拟截图（JPEG）。"""
    if spec == "blank":
        return h.encode(np.full((240, 320, 3), 200, np.uint8), ".jpg")
    kind, _, name = spec.partition(":")
    if name == "MISSING":
        img = photo(MISSING_SEED)
    else:
        seed = {**TOP_PHOTOS, **SUB_PHOTOS}[name]
        img = photo(seed)
    if kind == "scale":
        shot = h.scale(img, 0.3)
    else:
        shot = h.crop(img, 0.15, 0.1, 0.5, 0.6)
    return h.encode(shot, ".jpg", 80)


def build_scenario(root: Path) -> tuple[Path, Path]:
    """在 root 下生成 Excel 文件和照片文件夹，返回 (Excel 路径, 照片文件夹路径)。"""
    root.mkdir(parents=True, exist_ok=True)
    folder = root / "照片"
    (folder / "旅行").mkdir(parents=True)
    for name, seed in TOP_PHOTOS.items():
        (folder / name).write_bytes(h.encode(photo(seed), ".jpg", 85))
    for name, seed in SUB_PHOTOS.items():
        (folder / "旅行" / name).write_bytes(h.encode(photo(seed), ".jpg", 85))
    (folder / "IMG_9999.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 64)  # 损坏的图片
    (folder / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)  # 视频，暂不支持
    (folder / "说明.txt").write_text("不是图片", encoding="utf-8")

    excel = root / "名单.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "名单"
    ws.append(list(HEADER))
    for i, (spec, name) in enumerate(ROWS, start=1):
        ws.cell(row=i + 1, column=1, value=i)
        if name:
            ws.cell(row=i + 1, column=3, value=name)
        image = XLImage(io.BytesIO(_screenshot(spec)))
        image.anchor = f"B{i + 1}"
        ws.add_image(image)
    wb.save(excel)
    return excel, folder


def copy_scenario(source: Path, target: Path) -> tuple[Path, Path]:
    """把已生成的场景复制一份（重命名测试会改动文件，每个测试都需要干净的副本）。"""
    import shutil

    shutil.copytree(source, target)
    return target / "名单.xlsx", target / "照片"


def main(argv: list[str] | None = None) -> int:
    """命令行入口：python tests/scenario.py <目录>，生成一份可以直接在界面里打开的示例。"""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("用法：python tests/scenario.py <示例目录>")
        return 2
    excel, folder = build_scenario(Path(args[0]))
    print("已生成示例。启动程序后选择下面两项，然后点击「开始匹配」：")
    print(f"  Excel 文件： {excel}")
    print(f"  图片文件夹：{folder}")
    print(
        "预期结果：9 条记录中 5 条自动勾选；其余各条分别演示了缺少文件名、重名、两条记录对应同一张照片、"
        "照片不在文件夹里、截图无法识别这几种情况。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
