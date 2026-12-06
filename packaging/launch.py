"""PyInstaller 的入口脚本。

不能直接拿 files_rename/__main__.py 来打包：它里面有相对导入（from .app import main），
作为独立脚本运行时不知道自己属于哪个包，导入会失败。
"""

from files_rename.app import main

if __name__ == "__main__":
    raise SystemExit(main())
