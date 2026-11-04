"""域路由注册总入口（由 builder 生成）。"""
from backend.api import classroom, coach, group, parent, reports, sessions, system, vision

_ORDER = (system, sessions, vision, coach, parent, reports, group, classroom)


def register_all(app, ctx):
    """按 app.py 拆分前的路由注册顺序挂载全部域。"""
    for mod in _ORDER:
        app.include_router(mod.register(ctx))
