#!/bin/bash
# 在 macOS 上打包成 dist/files-rename.app。用法：bash packaging/build_macos.sh
#
# 依赖用 packaging 目录外的虚拟环境来装：有 uv 就用 uv，没有就用 pip。
# 打出来的 .app 只能用于与打包机器相同芯片的 Mac（Apple 芯片或 Intel）。

set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON="$(command -v python3)"
echo "==== 图片自动重命名：打包 macOS 版（使用 ${PYTHON}）===="

if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PYTHON" -e ".[build]"
else
    "$PYTHON" -m pip install -e ".[build]"
fi

"$PYTHON" -m PyInstaller --clean --noconfirm packaging/files_rename.spec
rm -f dist/files-rename  # PyInstaller 还会留下一个同名的单文件程序；.app 里已经有自己的一份，用不到它
echo "打包完成：dist/files-rename.app"

echo "自检："
./dist/files-rename.app/Contents/MacOS/files-rename --selfcheck
