"""系统与运维域（健康/心跳/演示/系统页）——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

import config as app_config
from backend import coach
from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    manager = ctx.manager
    classroom = ctx.classroom
    pipeline = ctx.pipeline
    notifier = ctx.notifier
    app_state = ctx.app_state

    @router.get("/favicon.ico")
    async def favicon():
        """站点/桌面应用窗口图标：优先真正的多尺寸 ICO（任务栏与 --app 窗口图标用），
        缺失时回退 SVG。"""
        ico = app_config.STATIC_DIR / "img" / "favicon.ico"
        if ico.is_file():
            return FileResponse(ico, media_type="image/x-icon",
                                headers={"Cache-Control": "public, max-age=86400"})
        return FileResponse(app_config.STATIC_DIR / "img" / "favicon.svg",
                            media_type="image/svg+xml",
                            headers={"Cache-Control": "public, max-age=3600"})

    @router.api_route("/hybridaction/{rest:path}", methods=["GET", "POST"])
    async def browser_extension_noise(rest: str):
        """浏览器插件探测请求（如 zybTrackerStatisticsAction）：静默 204，避免日志噪声。"""
        return Response(status_code=204)

    @router.get("/api/snapshot")
    async def snapshot_jpeg():
        """单帧 JPEG 快照（MJPEG 不可用时的降级方案）。"""
        jpeg, seq = pipeline.get_jpeg()
        if jpeg is None:
            raise HTTPException(status_code=404, detail="当前没有可用画面")
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(seq)})

    @router.post("/api/camera/restart")
    async def camera_restart():
        # 重启会同步 join 摄像头线程（可能卡在 cap.read() 长达 8 秒），
        # 必须放到工作线程执行，否则事件循环被阻塞，全部接口/WS 一起冻结
        ok = await asyncio.to_thread(pipeline.restart_camera)
        return {"ok": ok, "mode": pipeline.mode}

    @router.get("/api/health")
    async def health():
        h = pipeline.health()
        h.update({
            "version": cfg.version,
            "calibration": pipeline.calibration_status(),
            "session": manager.snapshot(),
            "predictor": manager.predictor.status(),
            "notify": notifier.status(),
            "coach": coach.status(cfg),
            "classroom": {"active": classroom.active, "seats": classroom.seat_count,
                          "mode": classroom.mode},
        })
        return h

    @router.get("/api/live")
    async def live():
        """轻量实时快照：仅供 /m、/widget、/embed 等高频轮询页使用。

        /api/health 聚合了校准/预测器/通知/教练等全部子系统状态，
        多端 1.5~2s 一拍轮询它属于重负载；本端点只含会话快照，
        字段形状与 /api/health 的 session 子对象一致（h.session）。
        """
        return {"session": manager.snapshot()}

    @router.get("/api/session/live-series")
    async def session_live_series(window_s: int = 600):
        """Return the current session's recent score/state samples for chart rehydration.

        The session manager records continuously in the backend. The dashboard is
        intentionally disposable: navigating to another page must not reset the
        live 10-minute chart when the user returns.
        """
        window_s = max(30, min(600, int(window_s)))
        with manager._lock:
            active = bool(manager.active)
            session_id = manager.session_id
            rows = list(manager.records)
        elapsed = (float(rows[-1].get("t", 0.0)) if rows and not active
                   else float(manager.snapshot().get("t") or 0.0))
        cutoff = elapsed - window_s
        points = [
            {"t": float(row.get("t", 0.0)), "score": float(row.get("score", 0.0)),
             "state": str(row.get("state") or "normal")}
            for row in rows if float(row.get("t", 0.0)) >= cutoff
        ]
        # At most 1,200 points (2 Hz × 10 minutes) need to cross the wire.
        if len(points) > 1200:
            stride = (len(points) - 1) / 1199
            points = [points[round(i * stride)] for i in range(1200)]
        return {"active": active, "session_id": session_id, "elapsed": elapsed,
                "points": points}

    @router.post("/api/app-ping")
    async def app_ping():
        """桌面应用心跳：页面存活期间每 3 秒上报一次（sendBeacon）。"""
        app_state["last_ping"] = time.time()
        return Response(status_code=204)

    @router.get("/api/app-status")
    async def app_status():
        """启动器轮询：应用窗口是否仍有页面在场（WS 连接数 / 最近心跳年龄）。"""
        lp = app_state.get("last_ping") or 0.0
        return {
            "ws_clients": int(app_state.get("ws", 0)),
            "ping_age_s": round(time.time() - lp, 1) if lp else None,
        }

    @router.post("/api/demo/trigger")
    async def demo_trigger(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        kind = body.get("kind")
        if kind is not None and not isinstance(kind, str):
            raise HTTPException(status_code=400,
                                detail="kind 必须是字符串（distracted/fatigued/extra_face/away/focused）")
        res = pipeline.trigger(kind)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "触发失败"))
        return res

    @router.get("/settings", response_class=HTMLResponse)
    async def settings_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "settings" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.get("/about", response_class=HTMLResponse)
    async def about_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "about" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.get("/m", response_class=HTMLResponse)
    async def mobile_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "mobile" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.get("/widget", response_class=HTMLResponse)
    async def widget_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "widget" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.get("/embed", response_class=HTMLResponse)
    async def embed_page():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "embed" / "index.html",
                            headers={"Cache-Control": "no-store"})


    return router
