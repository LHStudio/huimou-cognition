"""run.py 端口占用模式守卫：遗留的 --demo 实例不得劫持正常启动。

回归背景：验证页面时起的 `run.py --demo --port 8012` 残留进程占着默认端口，
用户随后正常打开却被浏览器显示成「演示模式 · 模拟数据流」。
"""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("huimou_run", ROOT / "run.py")
run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run)


@pytest.mark.parametrize(
    "restart, old_demo, want_demo, expect",
    [
        (False, True, False, "模式不一致"),    # 遗留演示 + 正常启动 → 自动替换
        (False, False, True, "模式不一致"),    # 遗留摄像头 + 演示启动 → 自动替换
        (False, True, True, None),             # 同为演示 → 不自动替换，保留原报错
        (False, False, False, None),           # 同为摄像头 → 不自动替换
        (False, None, False, None),            # 模式探测失败（如 token 401）→ 保守
        (True, False, False, "--restart"),     # 显式 --restart 恒替换
        (True, None, True, "--restart"),
    ],
)
def test_stale_replace_reason(restart, old_demo, want_demo, expect):
    reason = run._stale_replace_reason(restart, old_demo, want_demo)
    if expect is None:
        assert reason is None
    else:
        assert reason and expect in reason


def test_camera_is_default_mode(monkeypatch):
    """没传 --demo 时必须是摄像头模式（根因防线）。"""
    import config as app_config

    assert app_config.Config().demo is False
    monkeypatch.setattr(sys, "argv", ["run.py"])
    args = run.parse_args()
    assert args.demo is False
    assert run.build_config(args).demo is False
