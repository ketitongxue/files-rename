"""程序入口的测试：命令行参数、自检、出错时如何告诉用户。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from files_rename import __version__, app
from files_rename.core import paths

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def fake_log(monkeypatch):
    """测试期间不往真实的数据目录写日志；返回日志路径。"""
    log_path = Path("app.log")
    monkeypatch.setattr(app, "setup_logging", lambda: log_path)
    return log_path


def test_selfcheck_passes_in_a_fresh_process(tmp_path):
    """自检在独立的进程里跑一遍（和用户执行 files-rename --selfcheck 完全一样），数据目录指到临时目录。"""
    env = {**os.environ, "HOME": str(tmp_path), "LOCALAPPDATA": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "xdg")}
    result = subprocess.run(
        [sys.executable, "-m", "files_rename", "--selfcheck"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=PROJECT_ROOT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[失败]" not in result.stdout and result.stdout.rstrip().endswith("全部通过。")
    for name in ("依赖库", "SIFT 特征提取", "图片解码", "不完整图片的处理", "HEIC 照片", "完整流程", "图形界面", "数据目录"):
        assert f"[通过] {name}" in result.stdout
    assert str(tmp_path) in result.stdout  # 数据目录确实被指到了临时目录


def test_version_is_printed(capsys):
    with pytest.raises(SystemExit) as info:
        app.main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == f"files-rename {__version__}"


def test_failure_is_printed_when_there_is_a_terminal(capsys, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *args, **kwargs: pytest.fail("有终端时不应该弹窗"))
    with pytest.raises(SystemExit) as info:
        app._fail("出错了")
    assert info.value.code == 1
    assert capsys.readouterr().err == "出错了\n"


def test_output_is_discarded_only_when_nobody_can_see_it(tmp_path):
    """Windows 下不带控制台的程序没有输出流；macOS 下双击启动的 .app 输出指向 /dev/null。
    这两种情况打印没人看得到，要改弹窗。重定向到文件或管道时照常打印。"""
    assert app._output_is_discarded(None)
    with open(os.devnull, "w") as devnull:
        # Windows 把空设备 NUL 也报告成终端，区分不出来；那里不带控制台的程序输出流是 None，上面已经判断
        assert app._output_is_discarded(devnull) is (not sys.platform.startswith("win"))
    with open(tmp_path / "out.txt", "w") as output:
        assert not app._output_is_discarded(output)
    assert not app._output_is_discarded(sys.stdout)  # pytest 接管的输出


def test_failure_pops_up_a_dialog_without_a_terminal(monkeypatch):
    """双击打包后的程序启动时没有终端，出错只能弹窗。"""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    class FakeRoot:
        def withdraw(self):
            pass

        def destroy(self):
            pass

    shown = []
    monkeypatch.setattr("tkinter.Tk", FakeRoot)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *args, **kwargs: shown.append(args))
    with pytest.raises(SystemExit) as info:
        app._fail("出错了")
    assert info.value.code == 1
    assert shown == [(app.APP_TITLE, "出错了")]


def test_missing_tkinter_is_explained(capsys, monkeypatch, fake_log):
    monkeypatch.setitem(sys.modules, "files_rename.gui.main_window", None)  # 让导入图形界面失败
    with pytest.raises(SystemExit) as info:
        app.main([])
    assert info.value.code == 1
    err = capsys.readouterr().err
    assert "无法启动图形界面" in err and "python.org" in err


def test_main_starts_the_window(caplog, monkeypatch, fake_log):
    created = []

    class FakeWindow:
        def __init__(self):
            created.append(self)

        def mainloop(self):
            pass

    monkeypatch.setattr("files_rename.gui.main_window.MainWindow", FakeWindow)
    with caplog.at_level(logging.INFO, logger="files_rename.app"):
        assert app.main([]) == 0
    assert len(created) == 1
    assert "app.log" in caplog.text  # 告诉用户日志在哪里


def test_crash_inside_the_window_is_reported(capsys, monkeypatch, fake_log):
    class BrokenWindow:
        def mainloop(self):
            raise RuntimeError("界面出了问题")

    monkeypatch.setattr("files_rename.gui.main_window.MainWindow", BrokenWindow)
    with pytest.raises(SystemExit) as info:
        app.main([])
    assert info.value.code == 1
    err = capsys.readouterr().err
    assert "RuntimeError: 界面出了问题" in err and "app.log" in err  # 原因和日志位置都告诉用户


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """把数据目录（日志、缓存）指到临时目录，测试不碰真实的数据目录。"""
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path / "data")
    return tmp_path / "data"


@pytest.fixture
def clean_root_logger():
    """临时接管根日志记录器，测试结束后恢复成原样。yield 出一个函数，用来取出程序自己添加的日志处理器
    （pytest 的日志插件也会往根记录器上挂它自己的处理器，不算在内）。"""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    root.handlers[:] = []
    yield lambda: [handler for handler in root.handlers if not type(handler).__module__.startswith("_pytest")]
    for handler in root.handlers:
        handler.close()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def test_logging_writes_to_file_without_a_terminal(data_dir, clean_root_logger, monkeypatch):
    """打包成不带控制台的程序时 sys.stderr 是 None：日志只写文件，不能因此报错。"""
    monkeypatch.setattr(sys, "stderr", None)
    log_path = paths.setup_logging()
    assert [type(handler) for handler in clean_root_logger()] == [RotatingFileHandler]
    logging.getLogger("files_rename.test").error("没有终端也要写进文件")
    assert "没有终端也要写进文件" in log_path.read_text(encoding="utf-8")


def test_logging_survives_an_unwritable_data_directory(tmp_path, clean_root_logger, monkeypatch, caplog):
    """日志目录建不出来（例如没有权限）时不能让程序启动失败：这次运行只是不写日志文件。"""
    blocked = tmp_path / "被占用的名字"
    blocked.write_text("这是一个文件，不是目录", encoding="utf-8")
    monkeypatch.setattr(paths, "app_data_dir", lambda: blocked)
    assert paths.setup_logging() is None
    assert [type(handler) for handler in clean_root_logger()] == [logging.StreamHandler]
    assert "日志文件无法创建" in caplog.text
