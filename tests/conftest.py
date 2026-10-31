# -*- coding: utf-8 -*-
"""pytest 运行环境统一入口。

- 强制零网络/零本地配置：HM_NO_DOTENV=1（各测试独立收敛到离线路由）。
- 把仓库根目录加进 sys.path，等价于原 `python tests/xxx.py` 直跑行为。
"""
import os
import sys
from pathlib import Path

# 必须在导入任何 backend 模块前设置
os.environ.setdefault("HM_NO_DOTENV", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_collection_modifyitems(config, items):  # noqa: ARG001
    """避免重复执行：带 main() runner 的文件已用 test_all() 统一跑一遍，
    文件内零散的 test_* 函数（check() 收集器、不抛断言）标记跳过。"""
    import pytest

    for item in list(items):
        module = getattr(item, "module", None)
        if module is not None and module.__name__.startswith("test_") \
                and hasattr(module, "main") and item.name != "test_all":
            item.add_marker(pytest.mark.skip(
                reason="由同文件 test_all 统一运行（check 收集器）"))
