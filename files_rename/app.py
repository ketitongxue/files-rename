"""程序入口：启动图形界面，以及打包后的自检命令（files-rename --selfcheck）。"""

from __future__ import annotations

import argparse
import io
import logging
import os
import platform
import stat
import sys
import tempfile
from pathlib import Path

from . import __version__
from .core.paths import cache_dir, log_dir, setup_logging

log = logging.getLogger(__name__)

APP_TITLE = "图片自动重命名"


def _enable_high_dpi_awareness() -> None:
    """Windows 高分屏下让界面按实际缩放比例绘制，避免模糊。"""
    if sys.platform.startswith("win"):
        try:
            from ctypes import windll

            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # 旧系统或没有权限时保持默认，不影响使用
            pass


def _output_is_discarded(stream) -> bool:
    """打印到这个流的东西用户能不能看到。

    看不到的情况有两种：没有这个流（Windows 下不带控制台的程序，sys.stdout / sys.stderr 是 None）；
    或者它指向 /dev/null（macOS 下双击启动的 .app 就是这样）。这时只能弹窗告诉用户。
    """
    if stream is None:
        return True
    if sys.platform.startswith("win"):
        return False  # Windows 把空设备 NUL 也报告成终端，区分不出来；而不带控制台的程序输出流是 None，上面已经判断
    try:
        return stat.S_ISCHR(os.fstat(stream.fileno()).st_mode) and not stream.isatty()
    except (OSError, ValueError, AttributeError):  # 重定向到文件或管道、或者是个替身对象：都当作能看到
        return False


def _fail(message: str) -> None:
    """出错后把原因告诉用户，然后以失败状态退出。有终端就打印，没有终端就弹窗。"""
    log.error("%s", message)
    if not _output_is_discarded(sys.stderr):
        print(message, file=sys.stderr)
    else:
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_TITLE, message, parent=root)
            root.destroy()
        except Exception:  # 连窗口都弹不出来时，原因已经写进日志文件
            pass
    sys.exit(1)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="files-rename", description="按 Excel 内嵌截图自动重命名图片。不带参数时启动图形界面。")
    parser.add_argument("--selfcheck", action="store_true", help="检查运行环境后退出，不启动界面")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """程序入口。返回退出码，0 表示正常结束。"""
    args = _parse_args(argv)
    if args.selfcheck:
        return self_check()
    _enable_high_dpi_awareness()
    log_path = setup_logging()
    try:
        from .gui.main_window import MainWindow
    except ImportError as exc:  # Python 没有带 tkinter
        _fail(
            f"无法启动图形界面：{exc}\n\n"
            "Windows：请用 python.org 的官方安装包重装 Python，并勾选 tcl/tk；\n"
            "macOS（Homebrew 版 Python）：请执行 brew install python-tk。"
        )
    log.info("日志文件：%s", log_path)
    try:
        window = MainWindow()
    except Exception as exc:  # 没有图形环境（例如没有显示器的服务器）
        log.exception("无法创建窗口")
        _fail(f"无法创建窗口：{exc}")
    try:
        window.mainloop()
    except Exception as exc:
        log.exception("程序运行出错")
        _fail(f"程序运行中发生错误，即将退出。\n\n{type(exc).__name__}: {exc}\n\n详细信息见日志：\n{log_path}")
    return 0


# ---------- 自检 ----------


def self_check() -> int:
    """检查运行环境是否齐全：依赖、特征提取、图片解码、读取 Excel、图形界面、数据目录。

    用来确认打包出来的程序在目标电脑上能正常运行：files-rename --selfcheck。
    结果打印到终端；没有终端时（双击启动的程序）弹窗显示，并保存到日志目录。
    全部通过返回 0，否则返回 1。
    """
    checks: list[tuple[bool, str, str]] = []  # (是否通过, 检查项, 说明)

    def run(name: str, action) -> None:
        try:
            detail = action()
        except Exception as exc:
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
        else:
            checks.append((True, name, detail))

    def libraries() -> str:
        import PIL
        import openpyxl

        return f"OpenCV {cv2.__version__}，numpy {np.__version__}，openpyxl {openpyxl.__version__}，Pillow {PIL.__version__}"

    def sift() -> str:
        points = cv2.SIFT_create(nfeatures=500).detect(sample_image, None)
        if len(points) < 50:
            raise RuntimeError(f"测试图上只找到 {len(points)} 个特征点")
        return f"测试图上找到 {len(points)} 个特征点"

    def decode() -> str:
        from .core.imaging import decode_image_bytes

        for extension in (".jpg", ".png"):
            ok, encoded = cv2.imencode(extension, sample_image)
            decoded = decode_image_bytes(encoded.tobytes()) if ok else None
            if decoded is None or decoded.shape != sample_image.shape:
                raise RuntimeError(f"{extension} 图片解码结果不对")
        return "JPEG / PNG 图片可以正常解码"

    def lenient() -> str:
        from .core.imaging import decode_image

        ok, encoded = cv2.imencode(".jpg", sample_image)
        data = encoded.tobytes()
        decoded, incomplete = decode_image(data[: len(data) // 2], "测试图")
        if not ok or decoded is None or not incomplete:
            raise RuntimeError("不完整的图片没有按预期读出能解的部分")
        return "不完整的图片（被截断）可以读出能解的部分"

    def heic() -> str:
        from .core.imaging import decode_image_bytes

        try:
            import pillow_heif
        except ImportError:
            return "未安装 pillow-heif（不影响 JPG / PNG）"
        from PIL import Image

        buffer = io.BytesIO()
        pillow_heif.from_pillow(Image.fromarray(sample_image[:, :, ::-1])).save(buffer, format="HEIF")
        if decode_image_bytes(buffer.getvalue()) is None:
            raise RuntimeError("HEIC 图片解码失败")
        return f"可以解码 HEIC（pillow-heif {pillow_heif.__version__}）"

    def pipeline() -> str:
        """在临时目录里造一个最小场景（两张照片 + 一张带截图的 Excel），走一遍匹配 → 重命名 → 撤销。"""
        from openpyxl import Workbook
        from openpyxl.drawing.image import Image as XLImage

        from .core.pipeline import PipelineOptions, run_matching
        from .core.renamer import apply_plan, build_plan, undo_last

        with tempfile.TemporaryDirectory(prefix="files_rename_selfcheck_") as folder:
            root = Path(folder)
            photos = root / "照片"
            photos.mkdir()
            (photos / "a.jpg").write_bytes(jpg_bytes)
            (photos / "b.jpg").write_bytes(other_jpg_bytes)
            excel_path = root / "自检.xlsx"
            book = Workbook()
            sheet = book.active
            sheet["C1"] = "目标文件名"
            sheet["C2"] = "新名字"
            picture = XLImage(io.BytesIO(screenshot_bytes))  # a.jpg 缩小一半的截图
            picture.anchor = "B2"
            sheet.add_image(picture)
            book.save(excel_path)

            items = run_matching(excel_path, photos, PipelineOptions()).items
            matched = [str(item.matched_path) for item in items]
            if len(items) != 1 or items[0].matched_path is None or items[0].matched_path.name != "a.jpg":
                raise RuntimeError(f"没有匹配到正确的照片：{matched}")
            result = apply_plan(build_plan(items), root / "logs")
            if not (photos / "新名字.jpg").is_file():
                raise RuntimeError(f"重命名没有成功：{result.summary}")
            undo = undo_last(root / "logs")
            if not (photos / "a.jpg").is_file() or (photos / "新名字.jpg").exists():
                raise RuntimeError(f"撤销没有成功：{undo.summary}")
        return "读取 Excel、匹配、重命名、撤销都正常"

    def gui() -> str:
        import files_rename.gui  # 导入时会修正 Tcl 脚本库的位置
        import tkinter as tk

        root = tk.Tk()
        try:
            return f"可以创建窗口（Tk {tk.TkVersion}）"
        finally:
            root.destroy()

    def data_dirs() -> str:
        folder = log_dir()
        probe = folder / ".selfcheck"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        cache_dir()
        return f"日志目录 {folder}"

    try:
        import cv2
        import numpy as np
    except Exception as exc:
        checks.append((False, "图像库", f"{type(exc).__name__}: {exc}"))
    else:
        rng = np.random.default_rng(0)
        # 测试图：随机色块（边角多，特征点就多）加两个纯色图形
        sample_image = cv2.resize(rng.integers(0, 256, (15, 20, 3), dtype=np.uint8), (320, 240), interpolation=cv2.INTER_NEAREST)
        cv2.circle(sample_image, (80, 80), 40, (0, 0, 255), -1)
        cv2.rectangle(sample_image, (180, 120), (300, 220), (0, 255, 0), -1)
        other_image = cv2.resize(rng.integers(0, 256, (15, 20, 3), dtype=np.uint8), (320, 240), interpolation=cv2.INTER_NEAREST)
        jpg_bytes = cv2.imencode(".jpg", sample_image)[1].tobytes()
        other_jpg_bytes = cv2.imencode(".jpg", other_image)[1].tobytes()
        screenshot_bytes = cv2.imencode(".jpg", cv2.resize(sample_image, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))[1].tobytes()
        imaging_log = logging.getLogger("files_rename.core.imaging")
        previous_level = imaging_log.level
        imaging_log.setLevel(logging.ERROR)  # 下面故意用不完整的图片测试，不让它的提示混进自检结果
        run("依赖库", libraries)
        run("SIFT 特征提取", sift)
        run("图片解码", decode)
        run("不完整图片的处理", lenient)
        run("HEIC 照片", heic)
        run("完整流程", pipeline)
        imaging_log.setLevel(previous_level)
    run("图形界面", gui)
    run("数据目录", data_dirs)

    frozen = "是" if getattr(sys, "frozen", False) else "否"
    lines = [f"{APP_TITLE} {__version__} 自检", f"Python {platform.python_version()}，{platform.platform()}，打包版：{frozen}"]
    lines += [f"[{'通过' if ok else '失败'}] {name}" + (f"：{detail}" if detail else "") for ok, name, detail in checks]
    all_ok = all(ok for ok, _, _ in checks)
    lines.append("全部通过。" if all_ok else "有没有通过的检查项，这个环境下程序可能无法正常运行。")
    report = "\n".join(lines)
    if _output_is_discarded(sys.stdout):
        _show_report(report)
    else:
        print(report)
    return 0 if all_ok else 1


def _show_report(text: str) -> None:
    """没有终端可以打印时，把自检结果弹窗显示出来，并在日志目录留一份。"""
    try:
        report_path = log_dir() / "selfcheck.txt"
        report_path.write_text(text, encoding="utf-8")
        text += f"\n\n结果已保存到：{report_path}"
    except OSError:
        pass
    try:
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        root.title(f"{APP_TITLE} 自检")
        root.geometry("760x480")
        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        box = tk.Text(frame, wrap="word", width=84, height=16, relief="flat", background="#f5f5f5")
        box.pack(fill="both", expand=True)
        box.insert("1.0", text)
        box.configure(state="disabled")
        ttk.Button(frame, text="关闭", command=root.destroy).pack(pady=(10, 0))
        root.mainloop()
    except Exception:  # 窗口都弹不出来时，结果只能留在日志目录里
        log.exception("无法显示自检结果")
