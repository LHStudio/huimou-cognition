"""家长端域（/m）——由 backend/app.py 拆出的家长聚合只读接口。

设计意图：家长打开 /m 只想三秒内知道「现在怎么样 / 今天学了多少 / 我该做什么」，
所以这里不做数据表，直接返回 backend.parent 拼好的家长语言结构。
隐私边界：只返回数值与文本结论，不含任何画面帧、人脸特征或原始日志。
"""

import asyncio

from fastapi import APIRouter, Request

from backend import app_settings, parent
from backend.api._ctx import AppContext

# 家长偏好字段（写入时白名单，其他字段一律忽略）
FIELDS = tuple(parent.PARENT_DEFAULTS.keys())


def _public(settings):
    """只返回家长域字段，避免把 llm_api_key 等敏感设置漏给家长视图。"""
    src = settings if isinstance(settings, dict) else {}
    return {k: src.get(k, parent.PARENT_DEFAULTS[k]) for k in FIELDS}


def register(ctx: "AppContext") -> APIRouter:
    """挂载家长端只读聚合与偏好读写路由。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager

    @router.get("/api/parent/overview")
    async def parent_overview():
        """家长端全部内容（头条/今日/本周/计划/徽章/告警/建议/趋势）。"""
        settings = await asyncio.to_thread(app_settings.get_settings)
        plan = await asyncio.to_thread(_load_plan)
        data = await asyncio.to_thread(parent.overview, store, cfg, manager, plan, settings)
        return {"ok": True, **data}

    @router.get("/api/parent/settings")
    async def parent_settings_get():
        settings = await asyncio.to_thread(app_settings.get_settings)
        return {"ok": True, "settings": _public(settings),
                "fields": {k: parent.PARENT_DEFAULTS[k] for k in FIELDS}}

    @router.post("/api/parent/settings")
    @router.put("/api/parent/settings")   # 同路径 PUT 别名（前端兼容）
    async def parent_settings_put(request: Request):
        """保存家长偏好；只认白名单字段，非法 body 忽略。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        patch = {k: body[k] for k in FIELDS if k in body}
        settings = await asyncio.to_thread(app_settings.update_settings, patch)
        return {"ok": True, "settings": _public(settings), "updated": list(patch.keys())}

    return router


def _load_plan():
    """学习计划：失败不影响家长视图（计划块降级为「未生成」）。"""
    try:
        from backend import coach
        return coach.load_plan()
    except Exception:
        return None
