# -*- coding: utf-8 -*-
"""backend/app.py 拆域 builder(一次性运行,完成即删):

把 create_app 内路由按域切到 backend/api/ 七个模块。路由函数体原样搬移
(装饰器 app.* → router.*;共享资源经 AppContext 注入,闭包变量名不变),
app.py 保留 index / video_feed / /ws / token 中间件 / lifespan / static 挂载。

局部 helper:_model_card_payload/_agent_services/_local_stats/_board_payload
随域搬入 register;_expr_analyzer/_expression_head_payload/_group_leave_internal/
_discovery_info 上沉为 AppContext 方法。
"""
import ast
import io

APP = "backend/app.py"
API_DIR = "backend/api"

MANIFEST = {
    "system.py": {
        "title": "系统与运维域（健康/心跳/演示/系统页）",
        "routes": ["favicon", "browser_extension_noise", "snapshot_jpeg", "camera_restart",
                   "health", "live", "app_ping", "app_status", "demo_trigger",
                   "settings_page", "about_page", "mobile_page", "widget_page", "embed_page"],
        "module_helpers": ["_settings_html", "_about_html", "_mobile_html", "_widget_html",
                           "_embed_html"],
        "inner_helpers": [],
    },
    "sessions.py": {
        "title": "会话与番茄钟域",
        "routes": ["session_start", "session_stop", "session_chapter", "session_chapters",
                   "session_current", "sessions_list", "session_detail", "session_delete",
                   "sessions_export", "session_export", "pomodoro_start", "pomodoro_stop"],
        "module_helpers": [],
        "inner_helpers": [],
    },
    "vision.py": {
        "title": "校准 / 隐私 / 表情分类头域",
        "routes": ["calibration_start", "calibration_status", "calibration_reset",
                   "privacy_get", "privacy_set", "expression_head_status",
                   "expression_label", "expression_train"],
        "module_helpers": [],
        "inner_helpers": [],
    },
    "coach.py": {
        "title": "AI 教练与学习评价域",
        "routes": ["coach_status", "coach_chat", "coach_reset", "coach_chat_stream",
                   "coach_plan_get", "coach_plan_generate", "coach_plan_put",
                   "coach_plan_delete", "coach_page", "evaluation_page",
                   "evaluation_current", "evaluation_detail", "evaluation_list",
                   "evaluation_generate", "evaluation_ask"],
        "module_helpers": ["_evaluation_html", "_evaluation_shell", "_hex_radar_svg",
                           "_mini_spark_svg", "_score_trend_svg"],
        "inner_helpers": ["_agent_services"],
    },
    "reports.py": {
        "title": "报告与数据域（报告列表/分析/模型卡片/周报/成就/通知）",
        "routes": ["reports_page", "report_page", "analytics_page", "analytics_overview",
                   "model_page", "model_card_api", "weekly_page", "weekly_api",
                   "achievements_api", "daily_report", "daily_send", "weekly_send",
                   "notify_status"],
        "module_helpers": ["_analytics_html", "_model_card_html", "_reports_list_html"],
        "inner_helpers": ["_model_card_payload"],
    },
    "group.py": {
        "title": "学习小组域",
        "routes": ["group_page", "group_create", "group_join", "group_leave",
                   "group_discover", "group_current", "group_board", "group_host_join",
                   "group_host_report", "group_host_board"],
        "module_helpers": ["_safe_group_code", "_group_page_html"],
        "inner_helpers": ["_local_stats", "_board_payload"],
    },
    "classroom.py": {
        "title": "课堂大屏域",
        "routes": ["classroom_page", "classroom_start", "classroom_stop", "classroom_board"],
        "module_helpers": ["_classroom_html", "_screen_html"],
        "inner_helpers": [],
    },
}

CTX_HELPERS = {
    "_expr_analyzer": "expr_analyzer",
    "_expression_head_payload": "expression_head_payload",
    "_group_leave_internal": "leave_group",
    "_discovery_info": "discovery_info",
}

# 路由体内对这些旧调用点的文本替换(修局部 helper 调用为 ctx 方法)
CTX_REPLACE = [
    ("_expr_analyzer()", "ctx.expr_analyzer()"),
    ("_expression_head_payload()", "ctx.expression_head_payload()"),
    ("_group_leave_internal()", "ctx.leave_group()"),
    ("_discovery_info()", "ctx.discovery_info()"),
]

DESTRUCTURE = [
    "cfg = ctx.cfg", "store = ctx.store", "manager = ctx.manager",
    "classroom = ctx.classroom", "pipeline = ctx.pipeline", "notifier = ctx.notifier",
    "group_store = ctx.group_store", "group_history = ctx.group_history",
    "gstate = ctx.gstate", "app_state = ctx.app_state",
]


def scan_names(seg):
    """块内引用的自由名(粗扫:出现标识符即计,供 import 推导)。"""
    found = set()
    for m in re.finditer(r"[A-Za-z_][A-Za-z_0-9]*", seg):
        found.add(m.group(0))
    return found


def derive_imports(names, import_map, domain):
    """按 import_map 推导域文件需要的 import 行(按原始顺序去重)。"""
    out, seen = [], set()
    for bound, line in import_map.items():
        if bound in names and bound not in seen:
            seen.add(bound)
            out.append(line)
    # APIRouter 固定需要;HTTPException/Request 等按名补
    fastapi_needed = {"HTTPException": True, "Request": True, "WebSocket": True,
                      "WebSocketDisconnect": True}
    fastapi_used = [n for n in fastapi_needed if n in names]
    out_hex = []
    return out


def re_fastapi(names):
    keep = [x for x in ("HTTPException", "Request", "WebSocket", "WebSocketDisconnect")
            if x in names]
    base = ["APIRouter"]
    vals = ", ".join(base + keep)
    return ["from fastapi import %s" % vals]


def re_responses(names):
    pool = ["FileResponse", "HTMLResponse", "JSONResponse", "Response", "StreamingResponse"]
    used = [p for p in pool if p in names]
    if not used:
        return []
    return ["from fastapi.responses import %s" % ", ".join(used)]


def re_stdlib(names, import_map):
    """stdlib/内部模块 import 已在 import_map 中;这里仅保留原顺序。"""
    rows, seen = [], set()
    for bound, line in import_map.items():
        if bound in names and bound not in seen:
            seen.add(bound)
            rows.append(line)
    return rows


def split_domain(src, name):
    tree = ast.parse(src)
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n.lineno, n.end_lineno
    raise KeyError(name)


def make_domain_file(fname, spec, src, lines, route_by, inner_by, module_helpers, import_map):
    names = set()
    blocks_mod, blocks_inner, blocks_route = [], [], []
    for rname in spec["routes"]:
        it = route_by[rname]
        seg = "\n".join(lines[it["start"] - 1:it["end"]])
        seg = re.sub(r"(@)(app)\.", r"\1router.", seg)
        for old, new in CTX_REPLACE:
            seg = seg.replace(old, new)
        names |= scan_names(seg)
        blocks_route.append(seg)
    for iname in spec["inner_helpers"]:
        it = inner_by[iname]
        seg = "\n".join(lines[it["start"] - 1:it["end"]])
        for old, new in CTX_REPLACE:
            seg = seg.replace(old, new)
        names |= scan_names(seg)
        if iname in CTX_HELPERS:
            continue  # 上沉 ctx 的 helper 不进域文件
        blocks_inner.append(seg)
    for mname in spec["module_helpers"]:
        lo, hi = module_helpers[mname]
        seg = "\n".join(lines[lo - 1:hi])
        names |= scan_names(seg)
        blocks_mod.append(seg)

    doc = ["# -*- coding: utf-8 -*-",
           f'"""{spec["title"]}——由 backend/app.py create_app 拆出。',
           "",
           "路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，",
           '闭包捕获的变量名（cfg/store/manager/...）保持不变。"""',
           "",
           ]
    imports = re_stdlib(names, import_map) + re_fastapi(names) + re_responses(names)
    doc += imports
    doc.append("from backend.api._ctx import AppContext")
    doc.append("")
    out = "\n".join(doc) + "\n"
    for seg in blocks_mod:
        out += seg + "\n\n"
    out += 'def register(ctx: "AppContext") -> APIRouter:\n'
    out += '    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""\n'
    out += "    router = APIRouter()\n"
    for line in DESTRUCTURE:
        out += "    " + line + "\n"
    out += "\n"
    for seg in blocks_inner:
        out += seg + "\n\n"
    for seg in blocks_route:
        out += seg + "\n\n"
    out += "    return r\n"
    with io.open(f"{API_DIR}/{fname}", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(out)
    print("wrote", fname, len(blocks_route), "routes,", len(blocks_mod), "module helpers")


CTX_TEMPLATE = '''# -*- coding: utf-8 -*-
"""AppContext：backend/api 各域路由共享资源的注入对象。

由 backend/app.py create_app 持有并构造；域文件 register(ctx) 内解构同名变量。
原来 create_app 内的四个跨域闭包 helper 上沉为方法：
  _discovery_info → discovery_info
  _group_leave_internal → leave_group
  _expr_analyzer → expr_analyzer
  _expression_head_payload → expression_head_payload
"""
from contextlib import suppress

import io
import json


class AppContext:
    """各域路由共享资源的轻量持有者（不做任何行为，仅引用 + 上沉 helper）。"""

    def __init__(self, cfg, store, manager, classroom, pipeline, notifier,
                 group_store, group_history, gstate, app_state):
        self.cfg = cfg
        self.store = store
        self.manager = manager
        self.classroom = classroom
        self.pipeline = pipeline
        self.notifier = notifier
        self.group_store = group_store
        self.group_history = group_history
        self.gstate = gstate
        self.app_state = app_state
'''

REG_TEMPLATE = '''"""域路由注册总入口（由 builder 生成）。"""
from backend.api import classroom, coach, group, reports, sessions, system, vision

_ORDER = (system, sessions, vision, coach, reports, group, classroom)


def register_all(app, ctx):
    """按 app.py 拆分前的路由注册顺序挂载全部域。"""
    for mod in _ORDER:
        app.include_router(mod.register(ctx))
'''


def main():
    src = io.open(APP, encoding="utf-8").read()
    lines = src.split("\n")
    tree = ast.parse(src)

    module_helpers = {}
    import_map = []
    create_app = None
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name != "create_app":
            module_helpers[n.name] = (n.lineno, n.end_lineno)
        elif isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            module_helpers[n.targets[0].id] = (n.lineno, n.end_lineno)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for alias in n.names:
                bound = alias.asname or alias.name.split(".")[0]
                import_map.append((bound, ast.unparse(n)))
        elif isinstance(n, ast.FunctionDef) and n.name == "create_app":
            create_app = n
    assert create_app is not None

    route_by, inner_by = {}, {}
    for n in create_app.body:
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = min((d.lineno for d in n.decorator_list), default=n.lineno)
        is_route = any(
            ast.unparse(d).lstrip("@").split("(")[0].startswith("app.") for d in n.decorator_list)
        (route_by if is_route else inner_by)[n.name] = {"start": start, "end": n.end_lineno}

    moved = set()
    for spec in MANIFEST.values():
        moved |= set(spec["routes"])
    keep_routes = sorted((route_by[n] for n in route_by if n not in moved),
                         key=lambda x: x["start"])
    del keep_routes

    # 域文件
    for fname, spec in MANIFEST.items():
        make_domain_file(fname, spec, src, lines, route_by, inner_by, module_helpers, dict(import_map))

    io.open(f"{API_DIR}/_ctx.py", "w", encoding="utf-8", newline="\n").write(CTX_TEMPLATE)
    io.open(f"{API_DIR}/_reg.py", "w", encoding="utf-8", newline="\n").write(REG_TEMPLATE)
    io.open(f"{API_DIR}/__init__.py", "w", encoding="utf-8", newline="\n").write(
        '"""domain routers（builder 生成）。"""\n'
        "from backend.api._ctx import AppContext\n"
        "from backend.api._reg import register_all\n"
        '\n__all__ = ["AppContext", "register_all"]\n')
    print("wrote _ctx.py / _reg.py / __init__.py")


if __name__ == "__main__":
    main()
