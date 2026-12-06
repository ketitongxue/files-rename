"""pytest 的公共配置和夹具。

本文件放在项目根目录，同时让 pytest 把根目录加入模块搜索路径，不安装包也能直接运行测试。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).parent / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import scenario  # noqa: E402


@pytest.fixture(scope="session")
def scenario_source(tmp_path_factory):
    """整套端到端场景只生成一次（要计算 SIFT 特征），后面的测试各自复制一份。"""
    root = tmp_path_factory.mktemp("scenario_source")
    scenario.build_scenario(root)
    return root


@pytest.fixture
def scene(tmp_path, scenario_source):
    """一份干净的 (Excel 路径, 照片文件夹路径)。"""
    return scenario.copy_scenario(scenario_source, tmp_path / "场景")
