# -*- coding: utf-8 -*-
"""PyInstaller 打包配置：把程序和全部依赖打成一个不带控制台窗口的可执行文件。

    pyinstaller --clean --noconfirm packaging/files_rename.spec

Windows 上生成 dist/files-rename.exe（单个文件，双击即可运行）；
macOS 上生成 dist/files-rename.app。
一般不用直接执行上面的命令，运行 packaging/build_windows.bat 或 packaging/build_macos.sh，
它们会先准备好打包用的环境，再打包并自检。
"""

import sys
from pathlib import Path

PACKAGING_DIR = Path(SPECPATH)
PROJECT_ROOT = PACKAGING_DIR.parent
ICON = PACKAGING_DIR / ("icon.ico" if sys.platform.startswith("win") else "icon.icns")

a = Analysis(
    [str(PACKAGING_DIR / "launch.py")],
    pathex=[str(PROJECT_ROOT)],  # 让 PyInstaller 找到项目里的 files_rename 包
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 用不到的大块头明确排除，免得被打包环境里碰巧装着的其他库带进来
    excludes=["matplotlib", "pandas", "scipy", "IPython", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# onefile：scripts、binaries、datas 都放进 EXE，生成单个可执行文件
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="files-rename",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # 不压缩：启动更快，也不容易被杀毒软件误判
    console=False,  # 图形界面程序，不显示黑色终端窗口（出错时会弹窗说明）
    icon=str(ICON) if ICON.is_file() else None,
)

if sys.platform == "darwin":
    app = BUNDLE(
        exe,
        name="files-rename.app",
        icon=str(ICON) if ICON.is_file() else None,
        bundle_identifier="local.files-rename",
        info_plist={
            "CFBundleDisplayName": "图片自动重命名",
            "CFBundleName": "图片自动重命名",
            "NSHighResolutionCapable": True,
        },
    )
