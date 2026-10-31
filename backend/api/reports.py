"""报告与数据域（报告列表/分析/模型卡片/周报/成就/通知）——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。
页面路由 /reports /analytics /model 由 Vue MPA 静态壳托管
（frontend/pages/<page>/，FileResponse 返回构建产物，topbar 构建期注入）；
/report/{sid} 与 /weekly 仍由 generator/weekly 服务端渲染。"""

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

import config as app_config
from backend import achievements as achievements_mod
from backend import analytics
from backend.api._ctx import AppContext
from backend.report import generator
from backend.report import weekly as weekly_mod


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（页面路由改 FileResponse，数据经 /api/* 提供；语义不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager
    notifier = ctx.notifier

    def _model_card_payload():
        p = manager.predictor.card()
        p["backtest_7d"] = manager.predictor.backtest(store, 7)
        # 表情自训练分类头状态（模型卡片页展示）
        p["expression_head"] = ctx.expression_head_payload()
        return p

    @router.get("/reports", response_class=HTMLResponse)
    async def reports_page():
        # 静态壳：数据经 /api/reports/list 由前端渲染（limit 由 URLSearchParams 传给 API）
        return FileResponse(
            app_config.STATIC_DIR / "app" / "pages" / "reports" / "index.html",
            headers={"Cache-Control": "no-store"})

    @router.get("/api/reports/list")
    async def reports_list(limit: int = 60):
        # 带 summary 一次取齐：列表页直接显示专注占比/预警次数，避免逐会话二次查询
        limit = max(20, min(300, int(limit or 60)))
        sessions = await asyncio.to_thread(store.list_sessions_with_summary, limit)
        return {"ok": True, "sessions": sessions, "limit": limit}

    @router.get("/report/{sid}", response_class=HTMLResponse)
    async def report_page(sid: str):
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        prev = store.previous_session(sid)
        ev = store.get_evaluation(sid)
        # 报告渲染需全量加载会话记录（长会话上万行），放工作线程避免阻塞事件循环
        html = await asyncio.to_thread(
            generator.build_report, sess, prev, store.get_chapters(sid), ev)
        return HTMLResponse(html)

    @router.get("/analytics", response_class=HTMLResponse)
    async def analytics_page():
        # 静态壳：?days=7/14/30 由前端读取，经 /api/analytics/overview 取数渲染
        return FileResponse(
            app_config.STATIC_DIR / "app" / "pages" / "analytics" / "index.html",
            headers={"Cache-Control": "no-store"})

    @router.get("/api/analytics/overview")
    async def analytics_overview(days: int = 7):
        return await asyncio.to_thread(analytics.overview, store, days)

    @router.get("/model", response_class=HTMLResponse)
    async def model_page():
        # 静态壳：数据经 /api/model/card 由前端渲染
        return FileResponse(
            app_config.STATIC_DIR / "app" / "pages" / "model" / "index.html",
            headers={"Cache-Control": "no-store"})

    @router.get("/api/model/card")
    async def model_card_api():
        return await asyncio.to_thread(_model_card_payload)

    @router.get("/weekly", response_class=HTMLResponse)
    async def weekly_page():
        """注意力周报：近 7 天 vs 上一周 + 最佳会话/下周目标/成就徽章。"""
        def _build():
            data = weekly_mod.build_weekly(store)
            ach = achievements_mod.overview(store, cfg)
            return weekly_mod.build_weekly_html(data, ach)
        return HTMLResponse(await asyncio.to_thread(_build))

    @router.get("/api/weekly")
    async def weekly_api():
        return await asyncio.to_thread(weekly_mod.build_weekly, store)

    @router.get("/api/achievements")
    async def achievements_api():
        return achievements_mod.overview(store, cfg)

    @router.get("/api/report/daily")
    async def daily_report(day: str = ""):
        return notifier.build_report(day or None)

    @router.post("/api/report/daily/send")
    async def daily_send(request: Request):
        channel = "auto"
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("channel"):
            channel = str(body["channel"])
        try:
            return await asyncio.to_thread(notifier.send, None, channel)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/report/weekly/send")
    async def weekly_send(request: Request):
        """把注意力周报（近 7 天 vs 上一周）发送到已配置的邮箱 / Webhook。"""
        channel = "auto"
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("channel"):
            channel = str(body["channel"])
        try:
            return await asyncio.to_thread(
                lambda: notifier.send(report=notifier.build_weekly_report(), channel=channel))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/notify/status")
    async def notify_status():
        return notifier.status()

    return router
