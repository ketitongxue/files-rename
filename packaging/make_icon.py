"""生成程序图标（icon.ico 用于 Windows，icon.icns 用于 macOS）。

用法：python packaging/make_icon.py        （需要 Pillow，任意平台都可以运行）
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).parent
SIZE = 1024  # 先画 4 倍大小再缩小，边缘更平滑
TOP_LEFT = (59, 130, 246)  # 蓝色
BOTTOM_RIGHT = (20, 184, 166)  # 青绿色


def background() -> Image.Image:
    """从左上到右下的渐变，裁成圆角正方形。"""
    axis = np.linspace(0.0, 1.0, SIZE)
    mix = np.add.outer(axis, axis) / 2  # 对角线方向 0 → 1
    channels = [np.asarray(start) + (np.asarray(end) - np.asarray(start)) * mix for start, end in (zip(TOP_LEFT, BOTTOM_RIGHT))]
    gradient = Image.fromarray(np.clip(np.dstack(channels), 0, 255).astype("uint8"), "RGB")
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, SIZE - 1, SIZE - 1), radius=SIZE // 4.5, fill=255)
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    image.paste(gradient, mask=mask)
    return image


def draw(image: Image.Image) -> Image.Image:
    """在渐变底上画一张照片和一个箭头：把图片改成新的名字。"""
    draw = ImageDraw.Draw(image)
    scale = SIZE / 256

    def box(values):
        return tuple(round(value * scale) for value in values)

    # 白色的照片卡片
    draw.rounded_rectangle(box((38, 52, 192, 184)), radius=round(14 * scale), fill=(255, 255, 255))
    # 照片里的内容：天空色块、太阳、山
    draw.rounded_rectangle(box((52, 66, 178, 170)), radius=round(8 * scale), fill=(191, 219, 254))
    draw.ellipse(box((118, 76, 150, 108)), fill=(251, 191, 36))
    draw.polygon([box((52, 170)), box((98, 108)), box((140, 170))], fill=(37, 99, 235))
    draw.polygon([box((112, 170)), box((150, 120)), box((178, 160)), box((178, 170))], fill=(29, 78, 216))
    # 右下角的箭头：从旧名字指向新名字
    draw.rounded_rectangle(box((118, 170, 236, 226)), radius=round(28 * scale), fill=(249, 115, 22))
    shaft_y = 198
    draw.line([box((138, shaft_y)), box((206, shaft_y))], fill=(255, 255, 255), width=round(14 * scale))
    draw.polygon([box((196, 178)), box((226, shaft_y)), box((196, 218))], fill=(255, 255, 255))
    return image


def main() -> None:
    icon = draw(background()).resize((256, 256), Image.LANCZOS)
    icon.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.save(HERE / "icon.icns")
    print("已生成", HERE / "icon.ico", "和", HERE / "icon.icns")


if __name__ == "__main__":
    main()
