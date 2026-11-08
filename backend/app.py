"""FastAPI 应用：REST API + WebSocket 实时推送 + MJPEG 视频流 + 报告页面。"""
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import config as app_config
from backend import app_settings
from backend import classroom as classroom_mod
from backend import group as group_mod
from backend.api import AppContext, register_all
from backend.notify import DailyNotifier
from backend.pipeline import Pipeline
from backend.session_manager import SessionManager
from backend.storage.session_store import SessionStore

BOUNDARY = b"--huimouframe"


def create_app(cfg):
    cfg.ensure_dirs()
    # 运行时设置覆盖（周目标等）：与 LLM 字段一样「设置页改动即时生效」
    with suppress(TypeError, ValueError):
        cfg.weekly_goal_minutes = float(app_settings.get_settings()
                                        .get("weekly_goal_minutes") or 600)
    store = SessionStore()
    manager = SessionManager(cfg, store)
    classroom = classroom_mod.ClassroomTracker(cfg)
    pipeline = Pipeline(cfg, manager, classroom)
    notifier = DailyNotifier(cfg, store)
    group_store = group_mod.GroupStore()
    group_history = group_mod.GroupHistory(app_config.DB_PATH)
    gstate = {"role": None, "code": None, "host": None, "member_id": None,
              "name": "", "reporter": None, "joined_at": None}
    # 桌面应用模式的生命周期信号：所有页面定期 POST /api/app-ping，
    # WS 连接计数亦在此——启动器据此判断「应用窗口是否还有人看着」
    app_state = {"last_ping": 0.0, "ws": 0}
    # 拆分后共享资源经 AppContext 传入 backend/api 各域路由
    ctx = AppContext(cfg=cfg, store=store, manager=manager,
                     classroom=classroom, pipeline=pipeline, notifier=notifier,
                     group_store=group_store, group_history=group_history,
                     gstate=gstate, app_state=app_state)


    discovery = group_mod.GroupDiscoveryResponder(
        port=getattr(cfg, "group_discovery_port", group_mod.DISCOVERY_PORT_DEFAULT),
        info_fn=ctx.discovery_info)
    ctx.discovery = discovery

    @asynccontextmanager
    async def lifespan(_app):
        pipeline.start()
        notifier.start()
        discovery.start()
        yield
        discovery.stop()
        notifier.stop()
        # 关闭前落盘进行中的会话：Ctrl+C 直接退出时避免整场学习记录丢失
        try:
            if manager.active:
                manager.stop_session()
        except Exception:
            logging.exception("关闭时保存进行中会话失败")
        with suppress(Exception):
            classroom.stop()
        pipeline.stop()
        ctx.leave_group()
        with suppress(Exception):
            group_history.close()
        with suppress(Exception):
            store.close()

    app = FastAPI(title="慧眸认知 HuiMou Cognition", version=cfg.version, lifespan=lifespan)

    # 拆分后的 API/页面域路由：backend/api 各模块 register 顺序保持装载
    register_all(app, ctx)

    # ------------------------------------------------------------------
    # LAN 模式可选鉴权：HM_LAN_TOKEN / run.py --token 设置后全站需要携带
    # （X-HM-Token 头、?token= 参数或 hm_token cookie 任一即可）。
    # 本机模式（127.0.0.1）默认不启用，保持零配置体验。
    # ------------------------------------------------------------------
    lan_token = str(getattr(cfg, "lan_token", "") or "")

    def _presented_token(headers, query, cookies):
        """LAN 令牌的三种携带方式，判定顺序全站统一（HTTP 中间件与 /ws 共用）。

        抽成单一真值源：@app.middleware("http") 只覆盖 HTTP scope，WebSocket
        握手不经过它，若两边各写一份 `or` 链，新增携带方式时极易只改一边而
        留下鉴权缺口。"""
        return (headers.get("X-HM-Token")
                or query.get("token")
                or cookies.get("hm_token")
                or "")

    if lan_token:
        # 浏览器插件探测（/hybridaction/<任意子路径>）与 favicon 由第三方/浏览器
        # 自动发起、无法携带本应用的令牌；放行它们不扩大鉴权面。用精确 + 前缀
        # 判定，旧实现把 "/hybridaction" 当精确集合元素，实际子路径永远匹配不上。
        exact_exempt = {"/favicon.ico"}

        @app.middleware("http")
        async def _lan_token_guard(request, call_next):
            given = _presented_token(request.headers, request.query_params, request.cookies)
            path = request.url.path
            exempt = (path in exact_exempt or path == "/hybridaction"
                      or path.startswith("/hybridaction/"))
            if given != lan_token and not exempt:
                return JSONResponse(
                    {"error": "缺少 LAN 访问令牌：设置 HM_LAN_TOKEN 后，请在 URL 加 ?token=<令牌> 或 X-HM-Token 头"},
                    status_code=401)
            resp = await call_next(request)
            # 任一合法携带方式访问页面后都种下同源 cookie：页面内 /ws 握手由浏览器
            # 发起，无法自定义 X-HM-Token 头，只有 cookie 能自动随握手发出。此前仅
            # ?token= 种 cookie，导致经反向代理注入 X-HM-Token 打开页面时实时数据全断。
            if given == lan_token:
                resp.set_cookie("hm_token", lan_token, samesite="lax")
            return resp

    # ------------------------------------------------------------------
    # 页面（Vue MPA 构建产物由 FileResponse 托管；topbar 在构建期注入）
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    async def index():
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "dashboard" / "index.html",
                            headers={"Cache-Control": "no-store"})




    @app.get("/video_feed")
    async def video_feed():
        # 摄像头/模型初始化（或占用后的重试期）可能需要数秒，等待而非立即返回 404
        t0 = time.time()
        while not pipeline.video_available and time.time() - t0 < 6.0:
            if pipeline.mode == "demo":
                break
            await asyncio.sleep(0.25)
        if not pipeline.video_available:
            raise HTTPException(status_code=404, detail="视频流不可用（演示模式或摄像头未就绪）")

        async def mjpeg_gen():
            last_seq = -1
            stall_since = None
            while True:
                jpeg, seq = pipeline.get_jpeg()
                if jpeg is None or seq == last_seq:
                    # 视频流长时间停滞（摄像头线程已死/停止）时结束生成器，
                    # 让客户端收到流结束并触发前端降级，而不是永远挂着冻结画面
                    if not pipeline.video_available:
                        if stall_since is None:
                            stall_since = time.time()
                        elif time.time() - stall_since > 5.0:
                            return
                    else:
                        stall_since = None
                    await asyncio.sleep(0.03)
                    continue
                stall_since = None
                last_seq = seq
                yield (BOUNDARY + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

        return StreamingResponse(
            mjpeg_gen(), media_type="multipart/x-mixed-replace; boundary=huimouframe"
        )


































    @app.get("/api/settings")
    async def settings_get():
        """应用设置（演示面板/悬浮窗/LLM 配置等）。API key 脱敏：只返回是否已设置。"""
        s = app_settings.get_settings()
        s["llm_api_key"] = ""
        s["llm_api_key_set"] = bool(cfg.llm_api_key)
        return {"ok": True, "settings": s}

    @app.post("/api/settings")
    async def settings_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        # llm_api_key 为空 = 保持现有值不变（避免"只改模型"把 key 清掉）
        if not str(body.get("llm_api_key") or "").strip():
            body.pop("llm_api_key", None)
        s = app_settings.update_settings(body)
        # LLM 配置即时生效（coach/评价每次调用都读 cfg）
        if s.get("llm_base_url"):
            cfg.llm_base_url = s["llm_base_url"]
        if s.get("llm_api_key"):
            cfg.llm_api_key = s["llm_api_key"]
        if s.get("llm_model"):
            cfg.llm_model = s["llm_model"]
        # 周目标即时生效（成就/学习画像/日报都实时读取）
        try:
            if s.get("weekly_goal_minutes") is not None:
                v = float(s["weekly_goal_minutes"])
                if v > 0:
                    cfg.weekly_goal_minutes = v
        except (TypeError, ValueError):
            pass
        s = dict(s)
        s["llm_api_key"] = ""
        s["llm_api_key_set"] = bool(cfg.llm_api_key)
        return {"ok": True, "settings": s}











































    # ------------------------------------------------------------------
    # WebSocket 实时推送
    # ------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket, quiet: int = 0):
        # LAN 鉴权：@app.middleware("http") 不覆盖 WebSocket scope，握手必须显式
        # 复核同一份令牌判定（否则 ?token= 打开页面后 /ws 可被未授权直连，泄露快照）。
        # 用 1008（策略违规）在 accept() 之前关闭，拒绝握手且不发 hello。
        if lan_token and _presented_token(ws.headers, ws.query_params, ws.cookies) != lan_token:
            await ws.close(code=1008)
            return
        await ws.accept()
        # 每个连接一个独立事件队列：仪表盘 + /embed + /m 同开时各自收全量事件，
        # 而不是像旧版 drain_events 那样被最先读取的客户端"抢走"
        events_q = manager.subscribe_events()
        app_state["ws"] = app_state.get("ws", 0) + 1
        try:
            hello = {
                "type": "hello",
                "version": cfg.version,
                "demo": pipeline.mode == "demo",
                "video_available": pipeline.video_available,
                "face_mesh_ready": pipeline.face_mesh_ready,
                "error": pipeline.error,
                "snapshot_hz": cfg.snapshot_hz,
            }
            await ws.send_text(json.dumps(hello, ensure_ascii=False))
            if quiet:
                # 静默模式：仅供子页/启动器保活的心跳连接（不发周期快照），
                # 连接存在即代表页面在场，关闭窗口即断开
                while True:
                    await ws.receive_text()
            while True:
                snap = manager.snapshot()
                snap.update({
                    "demo": pipeline.mode == "demo",
                    "video_available": pipeline.video_available,
                    "calibration": pipeline.calibration_status(),
                    "privacy": pipeline.privacy,
                    "privacy_style": pipeline.privacy_style,
                })
                await ws.send_text(json.dumps(snap, ensure_ascii=False))
                while events_q:
                    ev = events_q.popleft()
                    await ws.send_text(json.dumps({"type": "event", **ev}, ensure_ascii=False))
                await asyncio.sleep(1.0 / max(1.0, cfg.snapshot_hz))
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            app_state["ws"] = max(0, app_state.get("ws", 0) - 1)
            manager.unsubscribe_events(events_q)

    app.mount("/static", StaticFiles(directory=str(app_config.STATIC_DIR)), name="static")
    return app
