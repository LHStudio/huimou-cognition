"""课堂大屏域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse

import config as app_config
from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    classroom = ctx.classroom

    @router.get("/classroom", response_class=HTMLResponse)
    async def classroom_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "classroom" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.get("/screen", response_class=HTMLResponse)
    async def screen_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "screen" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.post("/api/classroom/start")
    async def classroom_start(request: Request):
        body = {}
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                body = payload
        except Exception:
            pass
        return classroom.start(body.get("seats"))

    @router.post("/api/classroom/stop")
    async def classroom_stop():
        return classroom.stop()

    @router.get("/api/classroom/board")
    async def classroom_board():
        return classroom.snapshot()

    return router
