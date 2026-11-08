"""悬浮窗 v1.15.1 回归：设置真值(跨进程)、退出写回、常驻 root 显隐幂等。

纯逻辑 / 无显示器 / 无网络；不建 Tk 窗口，不触碰真实 data/settings.json
（用 monkeypatch 把 app_settings._PATH 重定向到 tmp_path）。
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("HM_NO_DOTENV", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

from backend import app_settings, floating
from backend.floating import FloatingWidget


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    """把设置重定向到临时文件并清空内存覆盖层，模拟两个独立进程读写同一文件。"""
    monkeypatch.setattr(app_settings, "_PATH", tmp_path / "settings.json")
    app_settings._MEMORY.clear()
    yield app_settings._PATH
    app_settings._MEMORY.clear()


def _fresh_process_read():
    """模拟另一个进程：清空本进程内存覆盖层后读文件真值。"""
    app_settings._MEMORY.clear()
    return app_settings.get_settings()


def test_settings_file_is_authoritative(settings_file):
    app_settings.update_settings({"floating": True})
    assert _fresh_process_read()["floating"] is True
    app_settings.update_settings({"floating": False})
    assert _fresh_process_read()["floating"] is False


def test_successful_write_clears_memory_overlay(settings_file):
    app_settings.update_settings({"floating": True})
    # 写盘成功后内存覆盖层必须为空，否则会盖住别的进程写回的 False
    assert app_settings._MEMORY == {}
    # 另一进程把开关写回 False，本进程应读到 False（旧实现会一直读到 True）
    app_settings.update_settings({"floating": False})
    assert _fresh_process_read()["floating"] is False


def test_quit_writes_floating_off_and_hides(settings_file):
    app_settings.update_settings({"floating": True})
    w = FloatingWidget("http://127.0.0.1:9")
    w._anchor = (100, 100)
    w._visible = True
    w._save_pos = lambda: None
    w._quit()
    # 真值落盘：主页面按钮 / 设置页轮询能立刻同步为「关」
    assert _fresh_process_read()["floating"] is False
    # 退出动作是「隐藏」而不是销毁 root（STOP 只用于进程级彻底退出）
    items = []
    while True:
        try:
            items.append(w._q.get_nowait())
        except Exception:
            break
    assert ("vis", False) in items
    assert floating._STOP_SENTINEL not in items


class _VisRoot:
    """只实现显隐切换会用到的最小 root 接口。"""

    def __init__(self):
        self.deiconify_count = 0
        self.withdraw_count = 0
        self.destroyed = False

    def deiconify(self):
        self.deiconify_count += 1

    def withdraw(self):
        self.withdraw_count += 1

    def attributes(self, *args):
        pass

    def destroy(self):
        self.destroyed = True


def _vis_widget():
    w = FloatingWidget("http://127.0.0.1:9")
    w._scale = 1.0
    w._ball_px = 104
    w._pw = 328
    w._ph = 568
    w._anchor = (0, 0)
    w._reapply_region = lambda: False
    w._render = lambda force=False: None
    w.root = _VisRoot()
    w._visible = False
    return w


def test_set_visible_is_idempotent_and_never_destroys():
    w = _vis_widget()
    w._set_visible(True)
    w._set_visible(True)          # 重复「开」无副作用
    assert w.root.deiconify_count == 1 and w.root.withdraw_count == 0
    w._set_visible(False)
    w._set_visible(False)         # 重复「关」无副作用
    assert w.root.withdraw_count == 1 and w.root.deiconify_count == 1
    assert w.root.destroyed is False
    assert w.is_shown() is False


def test_post_visible_enqueues_command():
    w = _vis_widget()
    w.post_visible(True)
    assert w._q.get_nowait() == ("vis", True)


def test_drain_queue_routes_visibility():
    w = _vis_widget()
    w._stop_flag = True           # 阻止 after() 续跑（无 mainloop）
    seen = []
    w._set_visible = lambda on: seen.append(on)
    w._q.put(("vis", True))
    w._q.put(("vis", False))
    w._drain_queue()
    assert seen == [True, False]
