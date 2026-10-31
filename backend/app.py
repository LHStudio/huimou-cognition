"""FastAPI 应用：REST API + WebSocket 实时推送 + MJPEG 视频流 + 报告页面。"""
import asyncio
import csv
import io
import json
import logging
import math
import time
import uuid
from contextlib import asynccontextmanager, suppress
from html import escape as _esc

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import config as app_config
from backend import achievements as achievements_mod
from backend import analytics, app_settings, coach, evaluation, pages
from backend import classroom as classroom_mod
from backend import group as group_mod
from backend.notify import DailyNotifier
from backend.pipeline import Pipeline
from backend.report import generator
from backend.report import svg_charts as svg
from backend.report import weekly as weekly_mod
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

    def _discovery_info():
        """局域网发现应答内容：仅小组元数据（码/组长昵称/人数/端口）。"""
        if gstate.get("role") != "host" or not gstate.get("code"):
            return {"code": None}
        b = group_store.board(gstate["code"])
        return {"code": gstate["code"], "name": gstate.get("name") or "组长",
                "members": (b or {}).get("member_count") or 0, "port": cfg.port}

    discovery = group_mod.GroupDiscoveryResponder(
        port=getattr(cfg, "group_discovery_port", group_mod.DISCOVERY_PORT_DEFAULT),
        info_fn=_discovery_info)

    def _local_stats():
        snap = manager.snapshot()
        return {
            "score": round(float(snap.get("score") or 0.0), 1),
            "state": snap.get("state_label") or snap.get("state") or "未知",
            "state_key": snap.get("state", "unknown"),
            "focus_streak": round(float(snap.get("focus_streak") or 0.0), 1),
            "study_time": round(float(snap.get("study_time") or 0.0), 1),
            "fun_time": round(float(snap.get("fun_time") or 0.0), 1),
            "session_active": bool(snap.get("session_active")),
            "demo": pipeline.mode == "demo",
        }

    def _group_leave_internal():
        rep = gstate.get("reporter")
        if rep is not None:
            with suppress(Exception):
                rep.stop()
        gstate.update({"role": None, "code": None, "host": None,
                       "member_id": None, "reporter": None, "joined_at": None})

    def _board_payload(code):
        local = None
        if gstate["role"] == "host" and gstate["code"] == (code or "").upper():
            local = (gstate["name"], _local_stats())
            # 看板每 3 秒轮询一次，逐次写库既是写放大也会阻塞事件循环：5 秒节流
            now = time.time()
            if now - _board_payload.last_record >= 5.0:
                _board_payload.last_record = now
                group_history.record(code, "host", local[0], local[1])
        b = group_store.board(code, local)
        if b is not None:
            b["week"] = group_history.weekly_board(code)
        return b
    _board_payload.last_record = 0.0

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
        _group_leave_internal()
        with suppress(Exception):
            store.close()

    app = FastAPI(title="慧眸认知 HuiMou Cognition", version=cfg.version, lifespan=lifespan)

    # ------------------------------------------------------------------
    # LAN 模式可选鉴权：HM_LAN_TOKEN / run.py --token 设置后全站需要携带
    # （X-HM-Token 头、?token= 参数或 hm_token cookie 任一即可）。
    # 本机模式（127.0.0.1）默认不启用，保持零配置体验。
    # ------------------------------------------------------------------
    lan_token = str(getattr(cfg, "lan_token", "") or "")
    if lan_token:
        exempt_paths = {"/favicon.ico", "/hybridaction"}

        @app.middleware("http")
        async def _lan_token_guard(request, call_next):
            given = (request.headers.get("X-HM-Token")
                     or request.query_params.get("token")
                     or request.cookies.get("hm_token")
                     or "")
            if given != lan_token and request.url.path not in exempt_paths:
                return JSONResponse(
                    {"error": "缺少 LAN 访问令牌：设置 HM_LAN_TOKEN 后，请在 URL 加 ?token=<令牌> 或 X-HM-Token 头"},
                    status_code=401)
            resp = await call_next(request)
            if given == lan_token and request.query_params.get("token") == lan_token:
                resp.set_cookie("hm_token", lan_token, samesite="lax")
            return resp

    # ------------------------------------------------------------------
    # 页面
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    async def index():
        return FileResponse(app_config.STATIC_DIR / "index.html",
                            headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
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

    @app.api_route("/hybridaction/{rest:path}", methods=["GET", "POST"])
    async def browser_extension_noise(rest: str):
        """浏览器插件探测请求（如 zybTrackerStatisticsAction）：静默 204，避免日志噪声。"""
        return Response(status_code=204)

    @app.get("/group", response_class=HTMLResponse)
    @app.get("/group/{code}", response_class=HTMLResponse)
    async def group_page(code: str = ""):
        return HTMLResponse(_group_page_html(_safe_group_code(code)))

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

    @app.get("/api/snapshot")
    async def snapshot_jpeg():
        """单帧 JPEG 快照（MJPEG 不可用时的降级方案）。"""
        jpeg, seq = pipeline.get_jpeg()
        if jpeg is None:
            raise HTTPException(status_code=404, detail="当前没有可用画面")
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(seq)})

    @app.get("/reports", response_class=HTMLResponse)
    async def reports_page(limit: int = 60):
        # 带 summary 一次取齐：列表页直接显示专注占比/预警次数，避免逐会话二次查询
        limit = max(20, min(300, int(limit or 60)))
        sessions = await asyncio.to_thread(store.list_sessions_with_summary, limit)
        return HTMLResponse(_reports_list_html(sessions, limit))

    @app.get("/report/{sid}", response_class=HTMLResponse)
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

    @app.get("/analytics", response_class=HTMLResponse)
    async def analytics_page(days: int = 7):
        """学习画像：?days=7/14/30 可切换统计范围。"""
        days = max(7, min(30, int(days or 7)))

        def _build():
            data = analytics.overview(store, days=days)
            ach = achievements_mod.overview(store, cfg)
            return _analytics_html(data, ach, days=days)
        return HTMLResponse(await asyncio.to_thread(_build))

    @app.get("/m", response_class=HTMLResponse)
    async def mobile_page():
        """手机家长端：学习状态、成就与日报（只读数值，无画面，保护隐私）。"""
        return HTMLResponse(_mobile_html())

    @app.get("/widget", response_class=HTMLResponse)
    async def widget_page():
        """可 iframe 嵌入第三方网课平台的迷你状态卡片。"""
        return HTMLResponse(_widget_html())

    @app.get("/embed", response_class=HTMLResponse)
    async def embed_page():
        """iframe 嵌入示例「网课平台」：分心自动暂停、疲劳自动降速。"""
        return HTMLResponse(_embed_html())

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page():
        """设置页：演示面板开关等运行时偏好（持久化到 data/settings.json）。"""
        return HTMLResponse(_settings_html(app_settings.get_settings(),
                                           demo_mode=pipeline.mode == "demo",
                                           version=cfg.version))

    @app.get("/about", response_class=HTMLResponse)
    async def about_page():
        """关于页：项目名、版本、作者与技术栈声明。"""
        return HTMLResponse(_about_html(version=cfg.version))

    @app.get("/classroom", response_class=HTMLResponse)
    async def classroom_page():
        """教师端：课堂模式多脸逐人注意力分布。"""
        return HTMLResponse(_classroom_html())

    @app.get("/screen", response_class=HTMLResponse)
    async def screen_page():
        """数据大屏：投影/展台用的极简实时视图。"""
        return HTMLResponse(_screen_html())

    @app.get("/weekly", response_class=HTMLResponse)
    async def weekly_page():
        """注意力周报：近 7 天 vs 上一周 + 最佳会话/下周目标/成就徽章。"""
        def _build():
            data = weekly_mod.build_weekly(store)
            ach = achievements_mod.overview(store, cfg)
            return weekly_mod.build_weekly_html(data, ach)
        return HTMLResponse(await asyncio.to_thread(_build))

    @app.get("/api/weekly")
    async def weekly_api():
        return await asyncio.to_thread(weekly_mod.build_weekly, store)

    @app.post("/api/classroom/start")
    async def classroom_start(request: Request):
        body = {}
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                body = payload
        except Exception:
            pass
        return classroom.start(body.get("seats"))

    @app.post("/api/classroom/stop")
    async def classroom_stop():
        return classroom.stop()

    @app.get("/api/classroom/board")
    async def classroom_board():
        return classroom.snapshot()

    # ------------------------------------------------------------------
    # 会话 API
    # ------------------------------------------------------------------
    @app.post("/api/session/start")
    async def session_start(request: Request):
        goal_minutes = None
        goal_score = None
        try:
            body = await request.json()
            if isinstance(body, dict):
                goal_minutes = body.get("goal_minutes")
                goal_score = body.get("goal_score")
        except Exception:
            pass
        return manager.start_session(goal_minutes, goal_score)

    @app.post("/api/session/stop")
    async def session_stop():
        res = manager.stop_session()
        # 会话结束自动生成 AI 学习评价（规则部分同步、智能体部分后台异步）
        try:
            sid = res.get("id") or res.get("session_id")
            if sid:
                await asyncio.to_thread(evaluation.generate, store, cfg, sid, _agent_services())
        except Exception:
            logging.exception("会话 %s 自动生成评价失败", res.get("id"))
        return res

    @app.post("/api/session/chapter")
    async def session_chapter(request: Request):
        """课程章节打点：把第三方播放器的课程位置与当前会话时刻对齐。"""
        body = {}
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                body = payload
        except Exception:
            pass
        title = str(body.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="章节标题不能为空")
        res = manager.add_chapter(title, body.get("course_pos"))
        if res is None:
            raise HTTPException(status_code=400, detail="没有进行中的会话")
        return res

    @app.get("/api/session/chapters")
    async def session_chapters():
        """当前会话（无则最近一次）的章节打点列表。"""
        sid = manager.session_id
        if not sid:
            rows = store.list_sessions(1)
            sid = rows[0]["id"] if rows else None
        return {"ok": True, "session_id": sid,
                "chapters": store.get_chapters(sid) if sid else []}

    # ------------------------------------------------------------------
    # 番茄钟 API
    # ------------------------------------------------------------------
    @app.post("/api/pomodoro/start")
    async def pomodoro_start(request: Request):
        focus_min, break_min = None, None
        try:
            body = await request.json()
            if isinstance(body, dict):
                focus_min = body.get("focus_min")
                break_min = body.get("break_min")
        except Exception:
            pass
        return manager.start_pomodoro(focus_min, break_min)

    @app.post("/api/pomodoro/stop")
    async def pomodoro_stop():
        return manager.stop_pomodoro()

    # ------------------------------------------------------------------
    # 摄像头热重启 / 跨会话分析
    # ------------------------------------------------------------------
    @app.post("/api/camera/restart")
    async def camera_restart():
        # 重启会同步 join 摄像头线程（可能卡在 cap.read() 长达 8 秒），
        # 必须放到工作线程执行，否则事件循环被阻塞，全部接口/WS 一起冻结
        ok = await asyncio.to_thread(pipeline.restart_camera)
        return {"ok": ok, "mode": pipeline.mode}

    @app.get("/api/analytics/overview")
    async def analytics_overview(days: int = 7):
        return await asyncio.to_thread(analytics.overview, store, days)

    @app.get("/model", response_class=HTMLResponse)
    async def model_page():
        """模型卡片：特征权重、样本量、近 7 天预警回测（答辩展示用）。"""
        payload = await asyncio.to_thread(_model_card_payload)
        return HTMLResponse(_model_card_html(payload))

    @app.get("/api/model/card")
    async def model_card_api():
        return await asyncio.to_thread(_model_card_payload)

    def _model_card_payload():
        p = manager.predictor.card()
        p["backtest_7d"] = manager.predictor.backtest(store, 7)
        # 表情自训练分类头状态（模型卡片页展示）
        p["expression_head"] = _expression_head_payload()
        return p

    @app.get("/api/session/current")
    async def session_current():
        snap = manager.snapshot()
        return {
            "active": snap["session_active"],
            "id": snap["session_id"],
            "elapsed": snap["t"],
            "records": snap["records"],
        }

    @app.get("/api/sessions")
    async def sessions_list():
        return {"sessions": store.list_sessions(100)}

    @app.get("/api/session/{sid}")
    async def session_detail(sid: str):
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        return sess

    @app.delete("/api/session/{sid}")
    async def session_delete(sid: str):
        """删除历史会话（级联清理记录/事件/章节/评价，隐私清除用）。"""
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if sid == manager.session_id:
            raise HTTPException(status_code=400, detail="不能删除进行中的会话，请先结束")
        await asyncio.to_thread(store.delete_session, sid)
        return {"ok": True, "id": sid}

    @app.get("/api/sessions/export.csv")
    async def sessions_export():
        """导出会话列表汇总 CSV（一行一次会话，含专注占比/预警），隐私清理前的备份用。"""

        def _build_csv():
            sessions = store.list_sessions_with_summary(300)
            buf = io.StringIO()
            buf.write("\ufeff")
            writer = csv.writer(buf)
            writer.writerow(["会话ID", "开始时间", "时长(分)", "平均注意力",
                             "专注占比(%)", "分心预警(次)", "模式"])
            for s in sessions:
                sm = s.get("summary") or {}
                fr = sm.get("focus_ratio")
                writer.writerow([
                    s["id"],
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(s["started_at"] or 0)),
                    round(float(s.get("duration") or 0.0) / 60.0, 1),
                    ("%.1f" % float(s["avg_score"])) if s.get("avg_score") is not None else "",
                    ("%.0f" % (float(fr) * 100)) if isinstance(fr, (int, float)) else "",
                    int(sm.get("risk_events") or 0),
                    "演示" if s.get("mode") == "demo" else "摄像头",
                ])
            return buf.getvalue()

        payload = await asyncio.to_thread(_build_csv)
        fname = time.strftime("huimou_sessions_%Y%m%d_%H%M.csv")
        headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
        return StreamingResponse(iter([payload]), media_type="text/csv; charset=utf-8",
                                 headers=headers)

    @app.get("/api/session/{sid}/export.csv")
    async def session_export(sid: str):
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")

        def _build_csv():
            records = store.get_records(sid)
            buf = io.StringIO()
            buf.write("\ufeff")  # Excel 中文兼容
            writer = csv.writer(buf)
            writer.writerow([
                "时间(s)", "注意力", "状态", "阶段", "偏航", "俯仰", "侧倾",
                "视线H", "视线V", "综合H", "综合V", "EAR", "PERCLOS", "眨眼频率",
                "MAR", "小动作", "距离比", "人脸", "环境亮度", "他人干扰",
                "困惑度", "无聊度", "微笑度", "表情", "键鼠频次", "分心风险",
                "视线分", "头部分", "稳定分", "清醒分", "投入分", "表情分", "姿态分",
                "手脸接近", "躯干倾斜(°)",
                "当前应用", "桌面分类",
            ])
            for r in records:
                c = r.get("components", {})
                writer.writerow([
                    r["t"], r["score"], r["state"], r.get("phase", "focus"),
                    r["yaw"], r["pitch"], r["roll"],
                    r["gaze_h"], r["gaze_v"], r["combined_h"], r["combined_v"],
                    r["ear"], r["perclos"], r["blink_rate"], r["mar"], r["fidget"],
                    r["closeness"], int(r["present"]),
                    r.get("brightness", 0.0), int(r.get("extra_faces", 0)),
                    r.get("confusion", 0.0), r.get("boredom", 0.0), r.get("smile", 0.0),
                    r.get("expression", ""), r.get("input_rate", 0.0), r.get("risk", 0.0),
                    c.get("gaze"), c.get("head"), c.get("stability"), c.get("alertness"),
                    c.get("engagement"), c.get("expression"), c.get("posture"),
                    r.get("hand_face", 0.0), r.get("torso_tilt", 0.0),
                    r.get("app", ""), r.get("app_category", ""),
                ])
            return buf.getvalue()

        # 长会话上万行记录的读取与重组放工作线程，避免阻塞事件循环
        payload = await asyncio.to_thread(_build_csv)
        headers = {"Content-Disposition": f'attachment; filename="{sid}.csv"'}
        return StreamingResponse(iter([payload]), media_type="text/csv; charset=utf-8",
                                 headers=headers)

    # ------------------------------------------------------------------
    # 校准 API
    # ------------------------------------------------------------------
    @app.post("/api/calibration/start")
    async def calibration_start():
        ok = pipeline.begin_calibration()
        return {"ok": ok, "duration": cfg.calibration_duration_s}

    # ------------------------------------------------------------------
    # 隐私打码 / 答辩快捷键 / 成就 / 日报
    # ------------------------------------------------------------------
    @app.get("/api/privacy")
    async def privacy_get():
        return {"privacy": pipeline.privacy, "style": pipeline.privacy_style}

    @app.post("/api/privacy")
    async def privacy_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        return pipeline.set_privacy(body.get("enabled"), body.get("style"))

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

    @app.post("/api/demo/trigger")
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

    @app.get("/api/achievements")
    async def achievements_api():
        return achievements_mod.overview(store, cfg)

    @app.get("/api/report/daily")
    async def daily_report(day: str = ""):
        return notifier.build_report(day or None)

    @app.post("/api/report/daily/send")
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

    @app.post("/api/report/weekly/send")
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

    @app.get("/api/notify/status")
    async def notify_status():
        return notifier.status()

    # ------------------------------------------------------------------
    # AI 学习教练（报告对话解读，云端 LLM + 离线规则回退）
    # ------------------------------------------------------------------
    @app.get("/api/coach/status")
    async def coach_status():
        return coach.status(cfg)

    @app.post("/api/coach/chat")
    async def coach_chat(request: Request):
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or body.get("message") or "").strip()[:300]
        if not question:
            return {"ok": False, "error": "请输入问题"}
        sid = str(body.get("session_id") or "").strip()
        # 智能体服务注入：实时状态 / 动作执行 / 模型卡片
        res = await asyncio.to_thread(coach.answer, store, cfg, sid, question,
                                      _agent_services())
        return {"ok": True, **res}

    @app.post("/api/coach/reset")
    async def coach_reset(request: Request):
        """清空教练的多轮对话记忆（body 可带 session_id，缺省清空全部）。"""
        sid = ""
        try:
            b = await request.json()
            if isinstance(b, dict):
                sid = str(b.get("session_id") or "").strip()
        except Exception:
            pass
        coach.reset_history(sid or None)
        return {"ok": True}

    # ------------------------------------------------------------------
    # AI 学习教练 · 流式问答与学习计划（v1.11）
    # ------------------------------------------------------------------
    @app.post("/api/coach/chat/stream")
    async def coach_chat_stream(request: Request):
        """流式教练问答：NDJSON（每行一个 json 事件），同步 generator 在
        starlette 线程池迭代；answer 内部负责异常回退与历史追加的收尾语义。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or body.get("message") or "").strip()[:300]
        sid = str(body.get("session_id") or "").strip()
        # 教练多轮记忆键：thread_id 优先，缺省回退 session_id or "global"
        thread_id = str(body.get("thread_id") or "").strip() or sid or "global"

        def _ndjson(events):
            for ev in events:
                yield json.dumps(ev, ensure_ascii=False) + "\n"

        if not question:
            return StreamingResponse(
                _ndjson([{"type": "error", "error": "请输入问题"}]),
                media_type="application/x-ndjson")

        def _events():
            return coach.answer_stream(store, cfg, sid, question, _agent_services(),
                                       thread_key=thread_id)

        return StreamingResponse(_ndjson(_events()),
                                 media_type="application/x-ndjson")

    @app.get("/api/coach/plan")
    async def coach_plan_get():
        """读取持久化的学习计划（无则为 null）。"""
        plan = await asyncio.to_thread(coach.load_plan)
        return {"ok": True, "plan": plan}

    @app.post("/api/coach/plan/generate")
    async def coach_plan_generate():
        """生成学习计划：LLM 优先，失败回退规则引擎；生成即落盘。"""
        plan = await asyncio.to_thread(coach.generate_plan, store, cfg, "")
        return {"ok": True, "plan": plan}

    @app.put("/api/coach/plan")
    @app.post("/api/coach/plan")  # 同路径 POST 别名（前端兼容）
    async def coach_plan_put(request: Request):
        """保存学习计划（body {items:[{id?,text,tag,done}]}）；非法 body 400。"""
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是 JSON") from exc
        try:
            plan = await asyncio.to_thread(coach.save_plan, body if isinstance(body, dict) else {})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "plan": plan}

    @app.delete("/api/coach/plan")
    async def coach_plan_delete():
        """删除学习计划（plan.json）。"""
        await asyncio.to_thread(coach.clear_plan)
        return {"ok": True}

    @app.get("/coach", response_class=HTMLResponse)
    async def coach_page():
        """AI 教练工作台：优先返回已构建静态页；未构建时给标准化降级提示页。"""
        index = app_config.STATIC_DIR / "coach" / "index.html"
        if index.is_file():
            return FileResponse(index)
        return HTMLResponse(
            """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
""" + pages.CSS_LINK + """
<title>慧眸认知 · AI 教练</title>
<style>
body { margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei",sans-serif; }
.page { max-width:760px; margin:0 auto; padding:28px 20px 60px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:20px 24px; margin-top:16px; line-height:1.8; }
.card h2 { font-size:18px; margin:0 0 10px; }
.card code { background:var(--card-2); border:1px solid var(--line); border-radius:6px; padding:2px 6px; }
.card a { color:#22d3ee; }
</style></head>
<body>""" + pages.topbar(active="coach") + """
<div class="page"><div class="card">
<h2>AI 教练工作台尚未构建</h2>
<p>前端静态产物 <code>static/coach/index.html</code> 还不存在。请在项目根目录执行：</p>
<p><code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code></p>
<p>构建完成后刷新本页即可使用 AI 教练工作台（流式对话 / 学习计划 / 快捷提问）。</p>
<p>当前仍可通过 <a href="/evaluation">AI 评价</a> 查看每次学习的评价报告。</p>
</div></div></body></html>""")

    # ------------------------------------------------------------------
    # AI 学习评价（会话结束自动生成：规则评价 + 智能体评价）
    # ------------------------------------------------------------------
    def _agent_services():
        """智能体/评价可用的服务（实时状态、动作执行、模型卡片）。"""
        return {
            "live": manager.snapshot,
            "start_pomodoro": manager.start_pomodoro,
            "model_card": manager.predictor.card,
        }

    @app.get("/evaluation", response_class=HTMLResponse)
    async def evaluation_page():
        """AI 评价页：最近一次评价详情 + 历史评价列表。"""
        rows = await asyncio.to_thread(store.list_evaluations, 30)
        latest = await asyncio.to_thread(evaluation.current, store, None)
        return HTMLResponse(_evaluation_html(rows, latest))

    @app.get("/api/evaluation/current")
    async def evaluation_current():
        """当前（无则最近一次）会话的 AI 评价。"""
        sid = manager.session_id
        if not sid:
            rows = store.list_sessions(1)
            sid = rows[0]["id"] if rows else None
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        return {"ok": True, "evaluation": ev, "session_id": sid}

    @app.get("/api/evaluation/{sid}")
    async def evaluation_detail(sid: str):
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        if ev is None:
            raise HTTPException(status_code=404, detail="该会话暂无评价")
        return {"ok": True, "evaluation": ev}

    @app.get("/api/evaluation")
    async def evaluation_list():
        """最近的评价列表（历史）。"""
        rows = await asyncio.to_thread(store.list_evaluations, 30)
        return {"ok": True, "evaluations": rows}

    @app.post("/api/evaluation/generate")
    async def evaluation_generate(request: Request):
        """手动重新生成评价（等待智能体返回）。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        sid = str(body.get("session_id") or "").strip() or manager.session_id or None
        ev = await asyncio.to_thread(evaluation.regenerate, store, cfg, sid,
                                     _agent_services())
        if ev is None:
            return {"ok": False, "error": "暂无可评价的已结束会话"}
        return {"ok": True, "evaluation": ev}

    @app.post("/api/evaluation/ask")
    async def evaluation_ask(request: Request):
        """基于本次评价追问 AI 教练（走同一套智能体工具链）。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or "").strip()[:300]
        if not question:
            return {"ok": False, "error": "请输入问题"}
        sid = str(body.get("session_id") or "").strip() or manager.session_id or ""
        res = await asyncio.to_thread(coach.answer, store, cfg, sid, question,
                                      _agent_services())
        return {"ok": True, **res}

    @app.post("/api/calibration/reset")
    async def calibration_reset():
        pipeline.reset_calibration()
        return {"ok": True}

    # ------------------------------------------------------------------
    # 表情自训练分类头（标注 / 训练 / 状态）
    # ------------------------------------------------------------------
    def _expr_analyzer():
        """取当前摄像头模式下的表情分析器（演示模式无 analyzer，返回 None）。"""
        analyzer = getattr(pipeline, "analyzer", None)
        return getattr(analyzer, "expr", None) if analyzer is not None else None

    def _expression_head_payload():
        """表情分类头状态：摄像头模式取分析器，演示模式直接读已训练权重文件。"""
        expr = _expr_analyzer()
        if expr is not None:
            return expr.head_status()
        try:
            import json as _json

            from backend.vision import expression_head as head_mod
            meta = {}
            try:
                with open(head_mod.HEAD_PATH, encoding="utf-8") as f:
                    meta = (_json.load(f) or {}).get("meta") or {}
            except Exception:
                meta = {}
            stats = head_mod.SampleStore().stats()
            return {"enabled": bool(getattr(cfg, "expression_head_enabled", True)),
                    "ready": bool(meta), "source": meta.get("source", ""),
                    "samples": stats.get("total", 0), "human": stats.get("human", 0),
                    "by_label": stats.get("by_label", {}),
                    "val_acc": meta.get("val_acc"), "per_class": meta.get("per_class") or {},
                    "confusion": meta.get("confusion"), "labels": list(head_mod.LABELS),
                    "real_eval": meta.get("real_eval"),
                    "distill_eval": meta.get("distill_eval"),
                    "note": "演示模式无摄像头：不采样、不做人工标注，已训练权重仍可查看"}
        except Exception:
            return {}

    @app.get("/api/expression/head")
    async def expression_head_status():
        return {"ok": True, **_expression_head_payload()}

    @app.post("/api/expression/label")
    async def expression_label(request: Request):
        """人工标注当前表情：{"label": "confused|bored|happy|thinking|neutral"}"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        label = str(body.get("label") or "").strip()
        if not label:
            raise HTTPException(status_code=400, detail="缺少 label")
        expr = _expr_analyzer()
        if expr is None:
            raise HTTPException(status_code=400, detail="演示模式无法标注，请使用摄像头模式")
        try:
            ok = expr.log_human_label(label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": bool(ok), "label": label,
                "message": "已记录人工标注" if ok else "暂无可标注的最近帧"}

    @app.post("/api/expression/train")
    async def expression_train():
        """用（蒸馏 + 规则 + 人工）样本重训表情分类头。"""
        from backend.vision import expression_head as head_mod
        expr = _expr_analyzer()
        store = expr.head_store if expr is not None else head_mod.SampleStore()
        try:
            # 训练含多轮迭代，放工作线程执行，避免冻结事件循环（WS/全部接口）
            meta = await asyncio.to_thread(
                head_mod.train, store=store, use_distill=True,
                min_samples=int(getattr(cfg, "expression_head_min_samples", 200)))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not meta:
            return {"ok": False, "error": "样本不足，无法训练",
                    "min_samples": int(getattr(cfg, "expression_head_min_samples", 200))}
        if expr is not None:
            expr.reload_head()
        return {"ok": True, "meta": meta}

    @app.get("/api/calibration/status")
    async def calibration_status():
        return pipeline.calibration_status()

    # ------------------------------------------------------------------
    # 学习小组 API（局域网多人排名：成员本机数值上报到组长）
    # ------------------------------------------------------------------
    @app.post("/api/group/create")
    async def group_create(request: Request):
        name = "组长"
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("name"):
                name = str(body["name"]).strip()[:12] or "组长"
        except Exception:
            pass
        _group_leave_internal()
        code = group_store.create(name)
        gstate.update({"role": "host", "code": code, "host": None,
                       "member_id": "host", "name": name, "joined_at": time.time()})
        return {"ok": True, "role": "host", "code": code, "name": name}

    @app.post("/api/group/join")
    async def group_join(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        host = group_mod.normalize_host(body.get("host"))
        code = _safe_group_code(body.get("code"))
        name = group_mod._coerce_name(body.get("name"), default="同学")
        if not host or len(code) != 4:
            raise HTTPException(status_code=400, detail="请选择要加入的小组（或填写组长地址与 4 位小组码）")
        _group_leave_internal()
        mid = uuid.uuid4().hex[:8]
        rep = group_mod.GroupReporter(host, code, mid, name, _local_stats)
        try:
            # 出站 HTTP 放在线程中执行，避免阻塞事件循环（同机回环测试时防死锁）
            await asyncio.to_thread(rep.join_now)
        except Exception as e:
            raise HTTPException(
                status_code=502,
                detail="暂时连不上组长（%s）。请确认两台设备连接的是同一个 WiFi，且组长已创建小组。" % e) from e
        rep.start()
        gstate.update({"role": "member", "code": code, "host": host,
                       "member_id": mid, "name": name, "reporter": rep,
                       "joined_at": time.time()})
        return {"ok": True, "role": "member", "code": code, "name": name, "host": host}

    @app.post("/api/group/leave")
    async def group_leave():
        _group_leave_internal()
        return {"ok": True}

    @app.get("/api/group/discover")
    async def group_discover(timeout: float = 1.6):
        """局域网自动发现附近的小组（UDP 广播探针，免手输 IP/端口）。"""
        port = getattr(cfg, "group_discovery_port", group_mod.DISCOVERY_PORT_DEFAULT)
        groups = await asyncio.to_thread(
            group_mod.discover_groups,
            max(0.5, min(4.0, float(timeout or 1.6))), port, discovery.instance_id)
        return {"ok": True, "groups": groups}

    @app.get("/api/group/current")
    async def group_current():
        role = gstate["role"]
        return {
            "role": role,
            "code": gstate["code"],
            "name": gstate["name"],
            "host": gstate["host"],
            "joined_at": gstate["joined_at"],
            "online": role == "host" or (role == "member" and gstate["reporter"] is not None
                                         and (time.time() - (gstate["reporter"].last_ok or 0)) < 15.0),
            "last_error": getattr(gstate.get("reporter"), "last_error", "") if role == "member" else "",
        }

    @app.get("/api/group/board")
    async def group_board():
        role = gstate["role"]
        if role == "host":
            return {"role": "host", "code": gstate["code"], "name": gstate["name"],
                    "board": _board_payload(gstate["code"])}
        if role == "member":
            rep = gstate["reporter"]
            b = await asyncio.to_thread(rep.fetch_board) if rep else None
            return {"role": "member", "code": gstate["code"], "name": gstate["name"],
                    "host": gstate["host"], "board": b,
                    "error": (rep.last_error if rep else "")}
        return {"role": None, "board": None}

    @app.post("/api/group/{code}/join")
    async def group_host_join(code: str, request: Request):
        """组长端：接收成员入组。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        mid = group_store.join(code, body.get("member_id") or "", body.get("name"))
        if not mid:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        return {"ok": True, "member_id": mid}

    @app.post("/api/group/{code}/report")
    async def group_host_report(code: str, request: Request):
        """组长端：接收成员数值上报（仅数值，无画面/窗口内容）。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        member_id = str(body.get("member_id") or "")
        if member_id.strip().lower() == "host":
            # "host" 是组长本人在周榜中的保留主键，成员冒用会污染组长记录
            raise HTTPException(status_code=400, detail="该成员 ID 为保留字，请换一个")
        ok = group_store.report(code, member_id, body.get("name"), body.get("stats"))
        if not ok:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        group_history.record(code, member_id, body.get("name"),
                             group_mod.sanitize_stats(body.get("stats")))
        return {"ok": True}

    @app.get("/api/group/{code}/board")
    async def group_host_board(code: str):
        """组长端：排行榜（含组长本人实时数值）。"""
        b = _board_payload(code)
        if b is None:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        return b

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------
    @app.get("/api/health")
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

    @app.get("/api/live")
    async def live():
        """轻量实时快照：仅供 /m、/widget、/embed 等高频轮询页使用。

        /api/health 聚合了校准/预测器/通知/教练等全部子系统状态，
        多端 1.5~2s 一拍轮询它属于重负载；本端点只含会话快照，
        字段形状与 /api/health 的 session 子对象一致（h.session）。
        """
        return {"session": manager.snapshot()}

    @app.post("/api/app-ping")
    async def app_ping():
        """桌面应用心跳：页面存活期间每 3 秒上报一次（sendBeacon）。"""
        app_state["last_ping"] = time.time()
        return Response(status_code=204)

    @app.get("/api/app-status")
    async def app_status():
        """启动器轮询：应用窗口是否仍有页面在场（WS 连接数 / 最近心跳年龄）。"""
        lp = app_state.get("last_ping") or 0.0
        return {
            "ws_clients": int(app_state.get("ws", 0)),
            "ping_age_s": round(time.time() - lp, 1) if lp else None,
        }

    # ------------------------------------------------------------------
    # WebSocket 实时推送
    # ------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket, quiet: int = 0):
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


def _safe_group_code(code):
    """小组码消毒：只保留 ASCII 字母数字并大写。

    小组码会经 URL 进入页面并被嵌入 innerHTML，直接透传可被 HTML 实体
    （如 &#97;）绕过大小写限制注入脚本，因此在此统一消毒。
    """
    return "".join(ch for ch in str(code or "") if ch.isascii() and ch.isalnum())[:8].upper()


def _group_page_html(init_code=""):
    """学习小组页面：创建/加入小组 + 实时排行榜（同 WiFi 多人学习排名）。"""
    init_code = _safe_group_code(init_code)
    init_code_js = json.dumps(init_code)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 学习小组</title>
<style>
body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei",sans-serif; }}
.page {{ max-width:860px; margin:0 auto; padding:28px 20px 60px; }}
h1 {{ font-size:23px; margin:0 0 4px; }}
.meta {{ color:var(--muted); font-size:13px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px 20px; margin-top:16px; }}
.card h2 {{ font-size:16px; margin:0 0 12px; }}
input {{ background:var(--card-2); border:1px solid var(--line); color:var(--text); border-radius:10px;
        padding:10px 12px; font-size:14px; margin:4px 8px 4px 0; outline:none; }}
input:focus {{ border-color:#22d3ee; }}
button {{ background:#0ea5b7; color:#fff; border:none; border-radius:10px; padding:10px 18px;
         font-size:14px; cursor:pointer; margin:4px 6px 4px 0; }}
button:hover {{ background:#22d3ee; }}
button.ghost {{ background:var(--card-hover); }}
button.ghost:hover {{ background:var(--line); }}
.code {{ font-size:34px; font-weight:700; color:var(--accent-2); letter-spacing:8px; }}
.badge {{ display:inline-block; background:var(--card-hover); color:#93c5fd; border-radius:8px;
         padding:3px 10px; font-size:12px; margin-left:8px; vertical-align:3px; }}
table {{ width:100%; border-collapse:collapse; margin-top:10px; font-size:14px; }}
th, td {{ text-align:left; padding:10px 10px; border-bottom:1px solid var(--line); }}
th {{ color:var(--muted); font-weight:500; font-size:13px; }}
.rank1 {{ color:#facc15; font-weight:700; }}
.rank2 {{ color:var(--text); font-weight:700; }}
.rank3 {{ color:#fdba74; font-weight:700; }}
.sbar {{ height:4px; background:var(--card-2); border-radius:2px; margin-top:4px; overflow:hidden; width:64px; }}
.sbar i {{ display:block; height:100%; border-radius:2px; background:linear-gradient(90deg,#22d3ee,var(--accent-2)); }}
.arrow {{ font-size:11px; margin-left:4px; }}
.arrow.up {{ color:#22c55e; }}
.arrow.down {{ color:#f87171; }}
.arrow.flat {{ color:var(--dim); }}
.sumrow {{ color:var(--muted); font-size:13px; margin:-4px 0 10px; }}
.dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; background:#22c55e; margin-right:6px; }}
.dot.off {{ background:var(--dim); }}
.hint {{ color:var(--muted); font-size:13px; line-height:1.9; }}
.err {{ color:#fca5a5; font-size:13px; margin-top:8px; }}
a {{ color:#22d3ee; text-decoration:none; }}
.empty {{ color:var(--dim); }}
.scan-list {{ margin:10px 0 4px; min-height:52px; }}
.disc-item {{ display:flex; align-items:center; justify-content:space-between; gap:12px;
              background:var(--card-2); border:1px solid var(--line); border-radius:12px;
              padding:10px 14px; margin-bottom:8px; }}
.disc-item b {{ color:var(--accent-2); }}
.disc-item button {{ margin:0; padding:7px 16px; }}
.disc-item .kpi-sub {{ color:var(--muted); font-size:12.5px; margin-left:8px; }}
.week-chip {{ display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px;
             border:1px solid var(--line); color:var(--muted); margin-left:6px; }}
.week-chip.hot {{ color:#f59e0b; border-color:#f59e0b88; }}
.week-chip.ok {{ color:#22c55e; border-color:#22c55e88; }}
tr.me td {{ background:rgba(45,212,191,.07); }}
tr.me td:first-child {{ box-shadow:inset 3px 0 0 var(--accent-2); }}
.goalbar {{ height:10px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
           overflow:hidden; margin-top:8px; }}
.goalbar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2));
             border-radius:6px; transition:width .4s; }}
.goal-kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin-top:10px; }}
.gk {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:10px 13px; }}
.gk .v {{ font-size:19px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.gk .l {{ font-size:12px; color:var(--muted); margin-top:2px; }}
.daybars {{ display:inline-flex; gap:3px; align-items:flex-end; height:26px; }}
.daybars i {{ width:8px; background:var(--line); border-radius:2px; }}
.daybars i.on {{ background:#22d3ee; }}
.scanning {{ color:#38bdf8; font-size:13.5px; }}
.spinner {{ display:inline-block; width:12px; height:12px; border:2px solid var(--line);
            border-top-color:#22d3ee; border-radius:50%; margin-right:8px;
            animation:spin .8s linear infinite; vertical-align:-1px; }}
@keyframes spin {{ to {{ transform:rotate(360deg); }} }}
details {{ margin-top:4px; }}
summary {{ cursor:pointer; color:#93c5fd; font-size:13px; }}
details .hint {{ margin-top:8px; }}
label.nl {{ display:inline-block; margin:6px 0; color:var(--text); font-size:13.5px; }}
</style></head><body>
{pages.topbar("group")}
<div class="page">
<h1>学习小组</h1>
<p class="meta">同一 WiFi 多人学习排名 · 只同步数值（分数/状态/时长），不同步画面</p>
<div id="panel"></div>
<script>
const INIT_CODE = {init_code_js};
const panel = document.getElementById('panel');
let scanning = false;
let idleMode = false;
let lastScan = [];

function h(html) {{ panel.innerHTML = html; }}

function getName() {{
  const el = document.getElementById('name');
  const v = (el && el.value || '').trim();
  if (v) return v.slice(0, 12);
  try {{ return (localStorage.getItem('huimou_name') || '').slice(0, 12); }} catch (e) {{ return ''; }}
}}

function saveName(n) {{
  try {{ if (n) localStorage.setItem('huimou_name', n.slice(0, 12)); }} catch (e) {{}}
}}

function fmtDur(s) {{
  s = Math.max(0, Math.round(s || 0));
  const m = Math.floor(s / 60);
  if (m < 60) return m + ' 分';
  return (m / 60).toFixed(1) + ' 小时';
}}

async function api(path, opts) {{
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({{}}));
  if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
  return data;
}}

function renderIdle() {{
  idleMode = true;
  const saved = (function() {{ try {{ return localStorage.getItem('huimou_name') || ''; }} catch (e) {{ return ''; }} }})();
  h(`
  <section class="card">
    <h2>加入学习小组</h2>
    <p class="hint">所有同学连上<b>同一个 WiFi</b> 就能互相发现，无需输入任何地址。</p>
    <label class="nl">昵称 <input id="name" maxlength="12" placeholder="你的昵称"
      value="${{escapeHtml(saved)}}" style="width:150px"></label>
    <div id="scanList" class="scan-list"></div>
    <button class="ghost" onclick="scan()">重新扫描附近小组</button>
    <p class="err" id="err"></p>
  </section>
  <section class="card">
    <h2>我是组长</h2>
    <p class="hint">创建小组后，同一 WiFi 的同学打开本页面会自动发现你的小组，点「加入」即可。</p>
    <button onclick="doCreate()">创建小组</button>
  </section>
  <section class="card">
    <details>
      <summary>高级：自动发现不可用时，手动输入加入</summary>
      <p class="hint">仅在网络禁止广播时使用。地址形如 10.13.55.14:8012，可在组长电脑的启动日志中看到。</p>
      <div>
        组长地址 <input id="host" placeholder="如 10.13.55.14:8012" style="width:190px">
        小组码 <input id="code" maxlength="4" placeholder="4 位码" style="width:90px;text-transform:uppercase">
        <button class="ghost" onclick="doJoinManual()">加入</button>
      </div>
    </details>
  </section>`);
  scan();
}}

async function scan() {{
  if (scanning) return;
  scanning = true;
  const box = document.getElementById('scanList');
  if (box) box.innerHTML = '<p class="scanning"><i class="spinner"></i>正在扫描附近的小组…（约 2 秒）</p>';
  try {{
    const r = await api('/api/group/discover?timeout=1.6');
    lastScan = (r.groups || []).filter(g => !g.self && g.code);
    renderScanList();
  }} catch (e) {{
    if (box) box.innerHTML = '<p class="empty">扫描失败：' + escapeHtml(e.message) + '</p>';
  }} finally {{ scanning = false; }}
}}

function renderScanList() {{
  const box = document.getElementById('scanList');
  if (!box) return;
  if (!lastScan.length) {{
    box.innerHTML = `<p class="empty">没有发现附近的小组，请检查：<br>
      ① 两台设备连接的是同一个 WiFi；② 组长已经点击过「创建小组」；<br>
      ③ Windows 防火墙首次询问时选择了"允许"。</p>`;
    return;
  }}
  box.innerHTML = lastScan.map((g, i) => `
    <div class="disc-item">
      <div><b>${{escapeHtml(g.name)}}</b> 的小组
        <span class="badge">小组码 ${{escapeHtml(g.code)}}</span>
        <span class="kpi-sub">${{g.members}} 人已加入</span></div>
      <button onclick="joinDiscovered(${{i}})">加入</button>
    </div>`).join('');
}}

function joinDiscovered(i) {{
  const g = lastScan[i];
  if (g) doJoin(g.host, g.code);
}}

async function doCreate() {{
  try {{
    const name = getName() || '组长';
    saveName(name);
    await api('/api/group/create', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{name: name}})}});
    idleMode = false;
    refresh();
  }} catch (e) {{ const el = document.getElementById('err'); if (el) el.textContent = e.message; }}
}}

async function doJoin(host, code) {{
  try {{
    const name = getName() || '同学';
    saveName(name);
    await api('/api/group/join', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{name: name, host: host, code: code}})}});
    idleMode = false;
    refresh();
  }} catch (e) {{ const el = document.getElementById('err'); if (el) el.textContent = e.message; }}
}}

function doJoinManual() {{
  const host = (document.getElementById('host').value || '').trim();
  const code = (document.getElementById('code').value || '').trim().toUpperCase();
  if (!host || code.length !== 4) {{
    document.getElementById('err').textContent = '请填写组长地址与 4 位小组码';
    return;
  }}
  doJoin(host, code);
}}

async function doLeave() {{
  await api('/api/group/leave', {{method: 'POST'}}).catch(() => {{}});
  refresh();
}}

let lastCode = '';   // 最近一次小组码（复制邀请用）
async function copyInvite() {{
  if (!lastCode) return;
  const txt = `一起用「慧眸认知」自习！小组码 ${{lastCode}}，` +
    `同一 WiFi 打开 http://${{location.host}}/group/${{lastCode}} 即可加入`;
  try {{
    await navigator.clipboard.writeText(txt);
    alert('邀请信息已复制，发给同学即可');
  }} catch (e) {{
    // http 非安全上下文没有 clipboard API：退回 execCommand / 手动复制
    const ta = document.createElement('textarea');
    ta.value = txt;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {{ document.execCommand('copy'); alert('邀请信息已复制，发给同学即可'); }}
    catch (e2) {{ prompt('请手动复制邀请信息：', txt); }}
    ta.remove();
  }}
}}

let prevRanks = {{}};   // 上一次排行的名次（按昵称），用于显示升降箭头
function myName() {{
  try {{ return (localStorage.getItem('huimou_name') || '').slice(0, 12); }} catch (e) {{ return ''; }}
}}
function boardRows(board) {{
  if (!board || !board.members || !board.members.length)
    return '<tr><td colspan="6" class="empty">等待成员加入 / 上报中（每 5 秒同步一次）</td></tr>';
  const mine = myName();
  const rows = board.members.map(m => {{
    const cls = m.rank <= 3 ? 'rank' + m.rank : '';
    const prev = prevRanks[m.name];
    let arrow = '<span class="arrow flat">—</span>';
    if (prev != null && prev !== m.rank)
      arrow = prev > m.rank ? '<span class="arrow up">▲</span>' : '<span class="arrow down">▼</span>';
    const pct = Math.max(0, Math.min(100, Number(m.score) || 0));
    const meCls = (mine && m.name === mine) ? ' class="me"' : '';
    return `<tr${{meCls}}>
      <td class="${{cls}}">№ ${{m.rank}}${{arrow}}</td>
      <td><span class="dot ${{m.online ? '' : 'off'}}"></span>${{escapeHtml(m.name)}}${{meCls ? ' <span class="week-chip ok">我</span>' : ''}}</td>
      <td style="font-size:17px;font-weight:600">${{(Number(m.score) || 0).toFixed(1)}}
        <div class="sbar"><i style="width:${{pct}}%"></i></div></td>
      <td>${{escapeHtml(m.state || '-')}}</td>
      <td>${{fmtDur(m.study_time)}}</td>
      <td>${{fmtDur(m.fun_time)}}</td>
    </tr>`;
  }}).join('');
  prevRanks = {{}};
  board.members.forEach(m => {{ prevRanks[m.name] = m.rank; }});
  return rows;
}}

function weekRows(week) {{
  if (!week || !week.rows || !week.rows.length)
    return '<tr><td colspan="5" class="empty">本周还没有记录：成员会话进行中会自动累计（每 5 秒）</td></tr>';
  const mine = myName();
  return week.rows.map(r => {{
    const maxMin = Math.max(1, ...r.days.map(d => d.minutes));
    const bars = r.days.map(d => {{
      const hpx = Math.max(2, Math.round((d.minutes / maxMin) * 24));
      return `<i class="${{d.minutes > 0 ? 'on' : ''}}" style="height:${{hpx}}px" title="${{d.label}} · ${{d.minutes}} 分钟"></i>`;
    }}).join('');
    const streak = r.streak_days > 0 ? `<span class="week-chip hot">连续 ${{r.streak_days}} 天</span>` : '';
    const todayChip = r.checked_in_today ? '<span class="week-chip ok">今日已打卡</span>' : '';
    const meChip = (mine && r.name === mine) ? ' <span class="week-chip ok">我</span>' : '';
    const meCls = (mine && r.name === mine) ? ' class="me"' : '';
    const cls = r.week_rank <= 3 ? 'rank' + r.week_rank : '';
    return `<tr${{meCls}}>
      <td class="${{cls}}">№ ${{r.week_rank}}</td>
      <td>${{escapeHtml(r.name)}}${{streak}}${{todayChip}}${{meChip}}</td>
      <td>${{(Number(r.week_focus_min) || 0).toFixed(0)}} 分</td>
      <td>${{r.avg_score == null ? '-' : Number(r.avg_score).toFixed(1)}}</td>
      <td><span class="daybars">${{bars}}</span></td>
    </tr>`;
  }}).join('');
}}

// 周目标进度卡：小组合计本周专注 vs 人均周目标（600 分钟，与成就「周目标达成」同口径）
function goalCard(week, memberN) {{
  const rows = (week && week.rows) || [];
  if (!rows.length) return '';
  const total = rows.reduce((a, r) => a + (Number(r.week_focus_min) || 0), 0);
  const per = memberN ? total / memberN : total;
  const goalPer = 600;
  const pct = Math.max(0, Math.min(100, per / goalPer * 100));
  const checked = rows.filter(r => r.checked_in_today).length;
  const best = rows.reduce((a, r) => (Number(r.week_focus_min) || 0) > (Number(a && a.week_focus_min) || 0) ? r : a, rows[0]);
  const avgScoreR = rows.filter(r => r.avg_score != null);
  const avgScore = avgScoreR.length
    ? (avgScoreR.reduce((a, r) => a + Number(r.avg_score), 0) / avgScoreR.length).toFixed(1) : '--';
  return `
  <section class="card">
    <h2>小组周目标 · 人均专注 ${{Math.round(per)}} / ${{goalPer}} 分钟</h2>
    <div class="goalbar"><i style="width:${{pct.toFixed(1)}}%"></i></div>
    <div class="goal-kpis">
      <div class="gk"><div class="v">${{(total / 60).toFixed(1)}} 小时</div><div class="l">小组本周合计专注</div></div>
      <div class="gk"><div class="v">${{checked}} / ${{rows.length}}</div><div class="l">今日打卡人数</div></div>
      <div class="gk"><div class="v">${{avgScore}}</div><div class="l">本周平均注意力</div></div>
      <div class="gk"><div class="v">${{escapeHtml((best && best.name) || '--')}}</div><div class="l">本周最投入（${{(Number(best && best.week_focus_min) || 0).toFixed(0)}} 分）</div></div>
    </div>
  </section>`;
}}

function escapeHtml(s) {{
  return String(s ?? '').replace(/[&<>"']/g, c => (
    {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

// 导出当前排行榜与周榜为 CSV（教师/组长课后归档用）
function exportBoardCsv() {{
  const b = window.lastBoardData;
  const members = (b && b.members) || [];
  const week = (b && b.week) || {{}};
  if (!members.length && !(week.rows || []).length) {{ alert('暂无小组数据'); return; }}
  const lines = ['慧眸认知小组排行（' + new Date().toLocaleString() + '）', '',
    '实时排行', '名次,成员,在线,注意力,状态,专注时长(分),娱乐时长(分)'];
  members.forEach(m => lines.push([m.rank, '"' + String(m.name).replace(/"/g, '""') + '"',
    m.online ? '在线' : '离线', (Number(m.score) || 0).toFixed(1),
    '"' + String(m.state || '') + '"', Math.round((m.study_time || 0) / 60),
    Math.round((m.fun_time || 0) / 60)].join(',')));
  lines.push('', '本周专注榜', '周排名,成员,本周专注(分),平均注意力,今日打卡');
  (week.rows || []).forEach(r => lines.push([r.week_rank,
    '"' + String(r.name).replace(/"/g, '""') + '"', Math.round(r.week_focus_min || 0),
    r.avg_score == null ? '' : Number(r.avg_score).toFixed(1),
    r.checked_in_today ? '是' : '否'].join(',')));
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {{type: 'text/csv;charset=utf-8'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '小组排行_' + ((b && b.code) || '') + '_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}}

async function refresh() {{
  let cur;
  try {{ cur = await api('/api/group/current'); }} catch (e) {{ cur = {{role: null}}; }}
  let boardPath = '/api/group/board';
  if (cur.role && INIT_CODE && cur.code !== INIT_CODE) boardPath = '/api/group/' + INIT_CODE + '/board';
  if (!cur.role && INIT_CODE) boardPath = '/api/group/' + INIT_CODE + '/board';

  if (!cur.role && !INIT_CODE) {{
    if (!idleMode) renderIdle();
    return;
  }}

  let payload;
  try {{ payload = await api(boardPath); }} catch (e) {{ payload = {{board: null}}; }}
  const board = payload.board || payload;
  window.lastBoardData = board;   // 导出 CSV 用
  const role = cur.role || 'visitor';
  const roleTxt = role === 'host' ? '组长' : (role === 'member' ? '成员' : '访客');
  const code = (board && board.code) || cur.code || INIT_CODE;
  const online = cur.online !== false;
  const err = cur.last_error || payload.error || '';
  lastCode = code || lastCode;

  // 小组统计条：在线/平均分/合计专注（仅数值）
  const members = (board && board.members) || [];
  const onlineN = members.filter(m => m.online).length;
  const avgScore = members.length
    ? (members.reduce((a, m) => a + (Number(m.score) || 0), 0) / members.length).toFixed(1)
    : '--';
  const totalStudy = members.reduce((a, m) => a + (Number(m.study_time) || 0), 0);

  const shareTxt = role === 'host'
    ? `同一 WiFi 的同学打开本页面会自动发现你的小组，点「加入」即可；也可分享小组码 <b>${{code}}</b> 手动加入`
    : (role === 'member'
        ? `已加入组长「${{escapeHtml((board && board.host_name) || '附近同学')}}」的小组，每 5 秒同步数值`
        : '你正在浏览别人的小组排行');

  h(`
  ${{goalCard(board && board.week, members.length)}}
  <section class="card">
    <h2>小组状态 <span class="badge">${{roleTxt}}</span></h2>
    <div class="code">${{code || '----'}}</div>
    <p class="hint">${{shareTxt}} · <span class="dot ${{online ? '' : 'off'}}"></span>${{online ? '同步正常' : '等待上报'}}</p>
    ${{err ? `<p class="err">${{escapeHtml(err)}}</p>` : ''}}
    ${{cur.role === 'host' ? '<button class="ghost" onclick="copyInvite()">复制邀请</button>' : ''}}
    <button class="ghost" onclick="exportBoardCsv()">导出排行 CSV</button>
    ${{cur.role ? '<button class="ghost" onclick="doLeave()">退出小组</button>' : ''}}
  </section>
  <section class="card">
    <h2>实时排行（每 5 秒同步，仅数值、无画面）</h2>
    <div class="sumrow">在线 ${{onlineN}}/${{members.length}} · 小组平均 ${{avgScore}} 分 · 合计专注 ${{fmtDur(totalStudy)}}</div>
    <table><thead><tr>
      <th>名次</th><th>成员</th><th>注意力</th><th>状态</th><th>专注时长</th><th>娱乐时长</th>
    </tr></thead><tbody>${{boardRows(board)}}</tbody></table>
  </section>
  <section class="card">
    <h2>本周专注榜 · 组内打卡（单日专注 ≥ ${{(board && board.week && board.week.checkin_min) || 10}} 分钟记一次打卡）</h2>
    <table><thead><tr>
      <th>周排名</th><th>成员</th><th>本周专注</th><th>平均注意力</th><th>近 7 天</th>
    </tr></thead><tbody>${{weekRows(board && board.week)}}</tbody></table>
  </section>`);
}}

refresh();
setInterval(() => {{ if (idleMode && !INIT_CODE) return; refresh(); }}, 3000);
</script>
</div></body></html>"""


def _heatmap_svg(daily, cell=17, gap=4):
    """GitHub 风格日历热力图：颜色深浅=当日专注分钟数，纯 SVG。"""
    if not daily:
        return '<p class="hint">暂无数据</p>'
    try:
        import datetime as _dt
    except Exception:
        return ""
    dmap = {str(d.get("date")): d for d in daily if d.get("date")}
    if not dmap:
        return '<p class="hint">暂无数据</p>'
    first = _dt.date.fromisoformat(str(daily[0]["date"]))
    # 让第一列从周一开始（周=一~日）
    offset = first.weekday()
    start = first - _dt.timedelta(days=offset)
    last = _dt.date.fromisoformat(str(daily[-1]["date"]))
    n_weeks = ((last - start).days // 7) + 1
    pad_l = 30
    W = pad_l + n_weeks * (cell + gap) + 8
    H = cell + 4 + 7 * (cell + gap) + 26

    def color(v):
        if v <= 0:
            return "var(--line-soft)"
        if v < 15:
            return "rgba(34,211,238,.25)"
        if v < 40:
            return "rgba(34,211,238,.45)"
        if v < 80:
            return "rgba(34,211,238,.7)"
        return "#2dd4bf"

    cells = []
    for w in range(n_weeks):
        for r in range(7):
            day = start + _dt.timedelta(days=w * 7 + r)
            if day > last:
                continue
            d = dmap.get(day.isoformat())
            fm = float((d or {}).get("focus_minutes") or 0.0)
            sc = (d or {}).get("avg_score")
            tip = f"{day.isoformat()} · 专注 {fm:.0f} 分钟" + (f" · 均分 {sc}" if sc is not None else "")
            cells.append(
                f'<rect x="{pad_l + w * (cell + gap)}" y="{4 + r * (cell + gap)}" '
                f'width="{cell}" height="{cell}" rx="4" fill="{color(fm)}">'
                f'<title>{_esc(tip)}</title></rect>')
    wlabels = "".join(
        f'<text x="2" y="{4 + r * (cell + gap) + 12}" font-size="9.5" fill="var(--dim)">{t}</text>'
        for r, t in enumerate(["一", "二", "三", "四", "五", "六", "日"]))
    months = ""
    seen = set()
    for w in range(n_weeks):
        day = start + _dt.timedelta(days=w * 7)
        m = day.month
        if m not in seen:
            seen.add(m)
            months += (f'<text x="{pad_l + w * (cell + gap)}" y="{H - 6}" '
                       f'font-size="9.5" fill="var(--dim)">{m}月</text>')
    legend = ('<g>' + "".join(
        f'<rect x="{W - 150 + i * 22}" y="{H - 16}" width="13" height="13" rx="3" fill="{c}"/>'
        for i, c in enumerate(["var(--line-soft)", "rgba(34,211,238,.25)",
                               "rgba(34,211,238,.45)", "rgba(34,211,238,.7)", "#2dd4bf"])
    ) + f'<text x="{W - 160}" y="{H - 5}" font-size="9.5" fill="var(--dim)">专注</text></g>')
    return (f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;min-width:520px">'
            + wlabels + months + "".join(cells) + legend + "</svg>")


def _analytics_html(data, ach=None, days=7):
    """跨会话学习画像页面（服务端渲染，复用 SVG 图表库）。"""
    today = data.get("today") or {}
    totals = data.get("totals") or {}
    daily = data.get("daily") or []
    hourly = data.get("hourly") or []

    def fmt_min(v):
        v = float(v or 0.0)
        if v < 60:
            return f"{v:.0f} 分钟"
        return f"{v / 60.0:.1f} 小时"

    best_hour = totals.get("best_hour")
    best_txt = f"{best_hour:02d}:00 - {best_hour + 1:02d}:00" if best_hour is not None else "数据不足"

    # 近 7 天状态分布（秒）→ 环图
    state7 = {"focused": 0.0, "normal": 0.0, "distracted": 0.0, "fatigued": 0.0, "away": 0.0}
    for d in daily:
        for k, v in (d.get("state") or {}).items():
            with suppress(TypeError, ValueError):
                state7[k] = state7.get(k, 0.0) + float(v or 0.0)
    total_state_s = sum(state7.values())
    distract_pct = (state7.get("distracted", 0.0) / total_state_s * 100.0) if total_state_s > 0 else None

    # 工作日 vs 周末（按日期求星期，分钟加权平均分）
    wd = {"minutes": 0.0, "focus": 0.0, "score_sum": 0.0, "days": 0}
    we = {"minutes": 0.0, "focus": 0.0, "score_sum": 0.0, "days": 0}
    for d in daily:
        try:
            wday = time.strptime(str(d.get("date") or ""), "%Y-%m-%d").tm_wday
        except (TypeError, ValueError):
            continue
        grp = we if wday >= 5 else wd
        mins = float(d.get("minutes") or 0.0)
        grp["minutes"] += mins
        grp["focus"] += float(d.get("focus_minutes") or 0.0)
        if d.get("avg_score") is not None and mins >= 1.0:
            grp["score_sum"] += float(d["avg_score"]) * mins
            grp["days"] += 1

    def _grp_txt(g, name):
        if g["minutes"] <= 0:
            return (f'<div class="wcol"><b>{name}</b><span class="wv">暂无数据</span>'
                    f'<span class="wl">在学 0 分钟</span></div>')
        avg = g["score_sum"] / g["minutes"] if g["minutes"] > 0 else None
        avg_txt = ("%.1f" % avg) if avg is not None else "--"
        return (f'<div class="wcol"><b>{name}</b>'
                f'<span class="wv">{fmt_min(g["focus"])}</span>'
                f'<span class="wl">专注时长 · {g["minutes"]:.0f} 分钟在学</span>'
                f'<span class="wl">平均注意力 {avg_txt} 分</span></div>')

    max_focus_day = max(daily, key=lambda d: float(d.get("focus_minutes") or 0.0), default=None)
    longest_day_txt = "--"
    if max_focus_day and float(max_focus_day.get("focus_minutes") or 0.0) > 0:
        longest_day_txt = f'{max_focus_day.get("label", "")} · {fmt_min(max_focus_day["focus_minutes"])}'

    kpis = "".join([
        f'<div class="kpi"><div class="value accent">{fmt_min(today.get("focus_minutes"))}</div>'
        f'<div class="label">今日专注时长</div><div class="foot">{today.get("sessions", 0)} 个会话</div></div>',
        f'<div class="kpi"><div class="value accent">{fmt_min(totals.get("focus_minutes"))}</div>'
        f'<div class="label">累计专注时长</div><div class="foot">共 {totals.get("sessions", 0)} 个会话</div></div>',
        f'<div class="kpi"><div class="value">{totals.get("avg_score") if totals.get("avg_score") is not None else "--"}</div>'
        f'<div class="label">历史平均注意力</div><div class="foot">满分 100 · 全量统计</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:19px">{best_txt}</div>'
        f'<div class="label">最佳学习时段</div><div class="foot">'
        + (f'平均 {totals.get("best_hour_score"):.1f} 分' if best_hour is not None else "继续积累会话") +
        "</div></div>",
        f'<div class="kpi"><div class="value">{("%.0f%%" % distract_pct) if distract_pct is not None else "--"}</div>'
        f'<div class="label">分心时间占比</div><div class="foot">近 7 天 · 越低越好</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:19px">{longest_day_txt.split(" · ")[0] if longest_day_txt != "--" else "--"}</div>'
        f'<div class="label">最长单日专注</div><div class="foot">{longest_day_txt if longest_day_txt != "--" else "暂无记录"}</div></div>',
    ])

    wd_avg = wd["score_sum"] / wd["minutes"] if wd["minutes"] > 0 else None
    we_avg = we["score_sum"] / we["minutes"] if we["minutes"] > 0 else None
    if wd_avg is not None and we_avg is not None:
        up = wd_avg >= we_avg
        wd_hint = ("你在工作日的平均注意力比周末%s（%.1f vs %.1f）——%s"
                   % ("高" if up else "低", wd_avg, we_avg,
                      "课程时段更聚焦，周末可安排轻松的复习节奏保持手感。" if up
                      else "周末干扰更多，试试把周末学习也放进固定时段。"))
    else:
        wd_hint = "积累更多会话后，这里会对比工作日与周末的学习表现差异。"
    goal_min = 600.0
    if ach and isinstance(ach.get("week"), dict) and ach["week"].get("goal_minutes"):
        goal_min = float(ach["week"]["goal_minutes"])
    week_focus = float((ach.get("week") or {}).get("focus_minutes") or 0.0) if ach else 0.0
    goal_editor = f"""
<section class="card"><h2>每周专注目标</h2>
<div class="goal-row">
  <input id="goalInput" type="number" min="60" max="3000" step="30" value="{goal_min:.0f}">
  <span class="goal-unit">分钟 / 周</span>
  <button onclick="saveGoal()">保存目标</button>
  <span class="goal-msg" id="goalMsg"></span>
</div>
<div class="goalbar"><i style="width:{min(100.0, week_focus / max(1.0, goal_min) * 100.0):.1f}%"></i></div>
<p class="hint" style="margin-top:8px">本周已专注 {week_focus:.0f} 分钟 · 目标即时生效于成就徽章「周目标达成」、
学习小组周目标卡与每日日报。达成后别忘了奖励自己。</p>
</section>
<script>
async function saveGoal(){{
  const v = parseInt(document.getElementById('goalInput').value || '0', 10);
  const msg = document.getElementById('goalMsg');
  if (!(v >= 60)) {{ msg.textContent = '目标至少 60 分钟'; msg.style.color = '#fbbf24'; return; }}
  try {{
    const r = await fetch('/api/settings', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{weekly_goal_minutes: v}})}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    msg.textContent = '已保存 ✓（成就与小组卡即时生效）';
    msg.style.color = '#4ade80';
  }} catch (e) {{ msg.textContent = '保存失败：' + e.message; msg.style.color = '#fca5a5'; }}
}}
</script>"""

    weekday_block = (
        '<div class="wrow">%s%s</div><p class="hint" style="margin-top:8px">%s</p>'
        % (_grp_txt(wd, "工作日（周一至周五）"), _grp_txt(we, "周末（周六/周日）"), wd_hint))

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 学习画像分析</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:18px 0; }}
.card h2 {{ font-size:15.5px; margin:0 0 10px; }}
.hint {{ color:var(--muted); font-size:13.5px; line-height:1.9; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; color:var(--text); margin-top:10px; line-height:1.8; }}
.badges {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(185px,1fr)); gap:10px; }}
.badge-card {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:12px 14px; opacity:.55;
              transition:opacity .2s, border-color .2s; }}
.badge-card.earned {{ opacity:1; border-color:rgba(45,212,191,.4); box-shadow:0 0 0 1px rgba(45,212,191,.15) inset; }}
.badge-card .bn {{ font-size:14px; font-weight:600; }}
.badge-card.earned .bn {{ color:var(--accent-2); }}
.badge-card .bd {{ font-size:12px; color:var(--muted); margin-top:3px; min-height:32px; line-height:1.6; }}
.bproc {{ height:5px; background:var(--line-soft); border-radius:4px; margin-top:8px; overflow:hidden; }}
.bproc i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2)); border-radius:4px; }}
.badge-card .bs {{ font-size:11.5px; color:var(--dim); margin-top:5px; }}
.split {{ display:grid; grid-template-columns:300px 1fr; gap:20px; align-items:start; }}
.wrow {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.wcol {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:12px 14px; }}
.wcol b {{ font-size:13px; color:var(--text); }}
.wv {{ display:block; font-size:22px; font-weight:800; color:var(--accent-2); margin-top:4px;
      font-variant-numeric:tabular-nums; }}
.wl {{ display:block; font-size:12px; color:var(--muted); margin-top:2px; }}
@media (max-width:820px) {{ .split {{ grid-template-columns:1fr; }} }}
.actions .btn.on {{ background:var(--accent-2); color:#06121a; border-color:transparent; font-weight:700; }}
.goal-row {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.goal-row input {{ width:110px; background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:9px 12px; font-size:15px; outline:none; }}
.goal-row input:focus {{ border-color:#22d3ee; }}
.goal-row button {{ background:linear-gradient(135deg,#22d3ee,var(--accent-2)); color:#06121a; font-weight:700;
                   border:none; border-radius:10px; padding:9px 18px; cursor:pointer; font-family:inherit; }}
.goal-unit {{ color:var(--muted); font-size:13px; }}
.goal-msg {{ font-size:12.5px; }}
.goalbar {{ height:10px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
           overflow:hidden; margin-top:12px; }}
.goalbar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2));
             border-radius:6px; transition:width .4s; }}
</style></head><body>
{pages.topbar("analytics")}
<div class="page">
<div class="page-head">
    <div><h1>学习画像分析</h1><p class="meta">跨会话统计：今日数据、近 {days} 日趋势、24 小时时段画像与状态分布</p></div>
  <div class="actions">
    <a class="btn sm{' on' if days == 7 else ''}" href="/analytics?days=7">近 7 天</a>
    <a class="btn sm{' on' if days == 14 else ''}" href="/analytics?days=14">近 14 天</a>
    <a class="btn sm{' on' if days == 30 else ''}" href="/analytics?days=30">近 30 天</a>
    <a class="btn sm" href="/reports">历史报告</a><a class="btn sm" href="/weekly">注意力周报</a>
  </div>
</div>
<div class="kpis">{kpis}</div>
{_badges_html(ach)}
<section class="card"><h2>专注日历（颜色越深=当日专注越久）</h2>
<div style="overflow-x:auto">{_heatmap_svg(daily)}</div></section>
<section class="card"><h2>近 7 天学习趋势（柱=平均注意力，线=专注分钟）</h2>
{svg.daily_bars(daily)}</section>
<section class="card"><h2>24 小时时段画像（找到你的黄金学习时段）</h2>
{svg.hourly_bars(hourly)}</section>
<section class="card"><h2>状态分布（近 {days} 天 · 专注/一般/分心/疲劳/离开）</h2>
<div class="split">{svg.state_donut(state7)}
<div><p class="hint">环图为各状态的时间占比。分心占比 {("%.0f%%" % distract_pct) if distract_pct is not None else "--"}
—— 低于 20% 说明整体投入良好；若偏高，可结合 24 小时画像定位分心多发的时段，
并在该时段前主动开启番茄钟。</p></div></div></section>
<section class="card"><h2>工作日 vs 周末</h2>
{weekday_block}</section>
{goal_editor}
<section class="card"><h2>解读与建议</h2>
<p class="hint">柱状图为该时段/日期的平均注意力分数；绿色越高代表状态越好。线/浅色柱为专注分钟数。</p>
<div class="tip">{_analytics_tip(data)}</div>
</section>
</div></body></html>"""


def _badges_html(ach):
    """成就徽章区块（游戏化：连续学习 / 深度专注 / 周目标）。"""
    if not ach or not ach.get("badges"):
        return ""
    cards = []
    for b in ach["badges"]:
        pct = int(round(float(b["progress"]) * 100))
        cls = "badge-card earned" if b["earned"] else "badge-card"
        cards.append(
            f'<div class="{cls}"><div class="bn">{"★ " if b["earned"] else ""}{b["name"]}</div>'
            f'<div class="bd">{b["desc"]}</div>'
            f'<div class="bproc"><i style="width:{pct}%"></i></div>'
            f'<div class="bs">{b["value"]:g} / {b["target"]:g} {b["unit"]}</div></div>')
    week = ach.get("week") or {}
    return (
        '<section class="card"><h2>成就徽章 · 已解锁 %d / %d · 连续学习 %d 天 · '
        '本周专注 %.0f / %.0f 分钟</h2><div class="badges">%s</div></section>'
        % (ach["earned"], ach["total"], ach["streak_days"],
           float(week.get("focus_minutes") or 0.0), float(week.get("goal_minutes") or 0.0),
           "".join(cards)))


def _analytics_tip(data):
    totals = data.get("totals") or {}
    daily = data.get("daily") or []
    if not totals.get("sessions"):
        return "还没有已完成的会话。回到仪表盘点击「开始会话」，积累几段学习记录后，这里会显示你的专注趋势与黄金时段。"
    tips = []
    if totals.get("best_hour") is not None:
        tips.append("你的最佳学习时段约在 <b>%02d:00 - %02d:00</b>，可以把最难的任务安排在这个区间。"
                    % (totals["best_hour"], totals["best_hour"] + 1))
    active_days = sum(1 for d in daily if d.get("sessions"))
    tips.append("最近 7 天有 <b>%d 天</b>进行过专注学习。" % active_days)
    fm = totals.get("focus_minutes") or 0.0
    if fm >= 600:
        tips.append("累计专注 %.1f 小时，保持节奏！" % (fm / 60.0))
    else:
        tips.append("累计专注 %.0f 分钟，坚持每日积累效果更佳。" % fm)
    return " ".join(tips)


def _model_card_html(data):
    """模型卡片页：特征权重条形图 + 训练样本/准确率 + 近 7 天预警回测。"""
    feats = data.get("features") or []
    bt = data.get("backtest_7d") or {}
    trained = bool(data.get("trained"))
    src_label = "已训练（增量重训）" if trained else "启发式标定（样本积累中）"
    acc = data.get("accuracy")
    acc_txt = f"{float(acc) * 100:.1f}%" if isinstance(acc, (int, float)) else "--"
    hit_rate = bt.get("hit_rate")
    hit_txt = f"{float(hit_rate) * 100:.0f}%" if isinstance(hit_rate, (int, float)) else "--"
    updated = data.get("updated_at")
    updated_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(updated)) if updated else "--"

    max_abs = max([abs(float(f.get("w") or 0.0)) for f in feats] + [1e-6])
    rows = []
    for f in sorted(feats, key=lambda x: -abs(float(x.get("w") or 0.0))):
        w = float(f.get("w") or 0.0)
        hw = float(f.get("heuristic_w") or 0.0)
        pct = abs(w) / max_abs * 100.0
        hpct = abs(hw) / max_abs * 100.0
        color = "#f59e0b" if w >= 0 else "#22c55e"
        # 已训练模型叠加启发式权重参考刻度（蓝色竖线），直观看出「学到的」与「人工标定」的差异
        marker = (f'<u style="left:{min(100.0, hpct):.1f}%" title="启发式权重 {hw:+.2f}"></u>'
                  if trained and abs(hw) > 1e-6 else "")
        rows.append(
            f'<div class="frow"><div class="fname">{f.get("label")}'
            f'<span class="fkey">{f.get("key")}</span></div>'
            f'<div class="fbar"><i style="width:{pct:.1f}%;background:{color}"></i>{marker}</div>'
            f'<div class="fval" style="color:{color}">{w:+.2f}</div></div>')
    bars_html = "".join(rows) or '<p class="hint">暂无特征权重</p>'
    bars_legend = ('<p class="legend">橙色/绿色条=当前模型权重（正=提高分心风险，负=降低）；'
                   '<span style="color:#93c5fd">蓝色竖线</span>=人工标定的启发式权重参考，'
                   '两者差距越大说明模型从你的历史数据里学到的个性化模式越多。</p>' if trained else "")

    if bt.get("predictions"):
        bt_html = (
            "近 %d 天覆盖 <b>%d</b> 次会话：触发预警 <b>%d</b> 次，其中 <b>%d</b> 次在预警后 "
            "%d 秒内确实出现分心 —— 命中率 <b>%.0f%%</b>（虚警 %d 次）。"
            % (bt.get("days", 7), bt.get("sessions", 0), bt.get("predictions", 0),
               bt.get("hits", 0), int(bt.get("horizon_s") or 30),
               float(bt.get("hit_rate") or 0.0) * 100,
               bt.get("predictions", 0) - bt.get("hits", 0)))
    else:
        bt_html = (
            "近 %d 天没有触发过达到阈值（风险 ≥ %.0f%%）的高风险预警，或样本量不足；"
            "继续积累会话后这里会显示真实回测命中率。"
            % (bt.get("days", 7), float(bt.get("threshold") or 0.65) * 100))

    kpis = "".join([
        f'<div class="kpi"><div class="v" style="font-size:19px">{src_label}</div>'
        f'<div class="l">模型来源</div><div class="s">更新于 {updated_txt}</div></div>',
        f'<div class="kpi"><div class="v">{data.get("samples", 0)}</div>'
        f'<div class="l">训练样本数</div><div class="s">窗口 {data.get("window_s")}s · '
        f'正样本率 {("%.0f%%" % (float(data.get("pos_rate")) * 100)) if isinstance(data.get("pos_rate"), (int, float)) else "--"}</div></div>',
        f'<div class="kpi"><div class="v">{acc_txt}</div>'
        f'<div class="l">训练集准确率</div><div class="s">训练后回放参考值</div></div>',
        f'<div class="kpi"><div class="v">{hit_txt}</div>'
        f'<div class="l">近 7 天预警命中率</div><div class="s">'
        f'{bt.get("predictions", 0)} 次预警 / {bt.get("hits", 0)} 次命中</div></div>',
        f'<div class="kpi"><div class="v">{float(data.get("warn_threshold") or 0.65) * 100:.0f}%</div>'
        f'<div class="l">预警风险阈值</div><div class="s">提前 {int(data.get("horizon_s") or 30)} 秒预警</div></div>',
    ])

    # ---- 双模型选型对比（逻辑回归 vs 时序模型：1D-CNN 或 LSTM，config 选择）----
    comp = data.get("comparison") or {}
    t_arch = str((data.get("temporal") or {}).get("arch") or "")
    t_name = ("LSTM（自研）" if "lstm" in t_arch else "时序卷积 1D-CNN（自研）")
    cmp_html = '<p class="hint">样本量不足，尚未进行双模型对比；继续积累会话后这里会显示'
    cmp_html += "时序模型与逻辑回归在同一时间切分上的回测结果。</p>"
    if comp.get("logistic") and comp.get("temporal"):
        def _m(d, k):
            v = (d or {}).get(k)
            return ("%.1f%%" % (float(v) * 100)) if isinstance(v, (int, float)) else "--"
        lrow, trow = comp["logistic"], comp["temporal"]
        erow = comp.get("ensemble") or {}
        active = comp.get("active")
        active_badge = '<span style="color:var(--accent-2)">✔ 在线推理中</span>'
        cmp_html = f"""
<table class="cmp">
<thead><tr><th>指标（时间 {comp.get("split", "time_70_30")} 切分，测试 {comp.get("test_samples", 0)} 条）</th>
<th>逻辑回归（基线）</th><th>{t_name}</th><th>集成（校准后平均）</th></tr></thead>
<tbody>
<tr><td>准确率 Accuracy</td><td>{_m(lrow, "accuracy")}</td><td>{_m(trow, "accuracy")}</td><td>{_m(erow, "accuracy")}</td></tr>
<tr><td>命中率 Precision</td><td>{_m(lrow, "precision")}</td><td>{_m(trow, "precision")}</td><td>{_m(erow, "precision")}</td></tr>
<tr><td>召回率 Recall</td><td>{_m(lrow, "recall")}</td><td>{_m(trow, "recall")}</td><td>{_m(erow, "recall")}</td></tr>
<tr><td>F1</td><td>{_m(lrow, "f1")}</td><td>{_m(trow, "f1")}</td><td>{_m(erow, "f1")}</td></tr>
<tr><td>虚警率 False-Alarm</td><td>{_m(lrow, "false_alarm_rate")}</td><td>{_m(trow, "false_alarm_rate")}</td><td>{_m(erow, "false_alarm_rate")}</td></tr>
<tr><td>判定阈值</td><td>{float(comp.get("threshold") or 0.65):.2f}</td>
<td>{float(comp.get("temporal_threshold") or 0.65):.2f}（验证集按虚警率标定）</td>
<td>{float(comp.get("threshold") or 0.65):.2f}（同基线口径）</td></tr>
</tbody></table>
<p class="legend">选型规则：{comp.get("rule", "--")} —— 预警系统宁可漏报也不误报，
因此虚警率是硬约束。当前在线推理模型：<b>{active}</b> {active_badge}。
时序模型（{t_arch or "conv1d"}）共 {((data.get("temporal") or {}).get("params") or 0)} 个参数、
纯 NumPy 前向推理、权重以 JSON 落盘，训练耗时
{((data.get("temporal") or {}).get("trained_s") or 0)} 秒；
推理前经 Platt 概率校准，使两个模型的概率处于同一尺度，
下游阈值规则（预警事件、自适应番茄钟）才可互换使用。</p>"""

    # ---- 表情自训练分类头 ----
    eh = data.get("expression_head") or {}
    eh_labels = eh.get("labels") or ["neutral", "thinking", "confused", "bored", "happy"]
    eh_cn = {"neutral": "中性", "thinking": "思索", "confused": "困惑",
             "bored": "无聊", "happy": "愉悦"}
    real_eval = eh.get("real_eval") or {}
    dis_eval = eh.get("distill_eval") or {}
    eh_rows = ""
    cm = real_eval.get("confusion") or eh.get("confusion")
    if cm:
        for i, name in enumerate(eh_labels):
            row = cm[i] if i < len(cm) else []
            cells = "".join(
                f'<td style="{"background:#14532d;color:#bbf7d0" if j == i else ("background:#7f1d1d;color:#fecaca" if v else "")}">{v}</td>'
                for j, v in enumerate(row))
            eh_rows += (f'<tr><td>{eh_cn.get(name, name)}</td>{cells}</tr>')
    eh_table = ("<table class='cmp'><thead><tr><th>真实 / 预测</th>"
                + "".join("<th>%s</th>" % eh_cn.get(n, n) for n in eh_labels)
                + "</tr></thead><tbody>" + eh_rows + "</tbody></table>") if eh_rows else \
        "<p class='hint'>混淆矩阵：尚未积累真实样本（摄像头模式使用一段时间后自动出现）。</p>"
    # 混淆矩阵 → 各类别 精确率/召回率/F1（行=真实，列=预测）
    pr_table = ""
    if cm and eh_rows:
        n_cls = len(eh_labels)
        col_sums = [0.0] * n_cls
        pr_rows = []
        for i in range(min(n_cls, len(cm))):
            row = cm[i] or []
            row_sum = sum(float(v or 0.0) for v in row)
            tp = float(row[i]) if i < len(row) else 0.0
            for j in range(min(n_cls, len(row))):
                col_sums[j] += float(row[j] or 0.0)
            rec = tp / row_sum if row_sum > 0 else None
            pr_rows.append((i, tp, rec))
        cells = []
        for i, tp, rec in pr_rows:
            prec = tp / col_sums[i] if col_sums[i] > 0 else None
            f1 = (2 * prec * rec / (prec + rec)) if (prec and rec and (prec + rec) > 0) else None

            def _pct3(v):
                return "%.0f%%" % (float(v) * 100) if v is not None else "--"
            cells.append(f'<tr><td>{eh_cn.get(eh_labels[i], eh_labels[i])}</td>'
                         f'<td>{_pct3(prec)}</td><td>{_pct3(rec)}</td><td>{_pct3(f1)}</td></tr>')
        pr_table = ("<table class='cmp' style='margin-top:10px'><thead><tr><th>类别</th>"
                    "<th>精确率 Precision</th><th>召回率 Recall</th><th>F1</th></tr></thead><tbody>"
                    + "".join(cells) + "</tbody></table>"
                    + '<p class="legend">精确率=判成该表情时真的是该表情的比例；召回率=该表情被正确识别的比例。'
                    '哪一行召回率低，就重点补充哪个表情的人工标注样本。</p>')
    eh_html = f"""
<p class="hint">表情识别采用「规则公式 + 自训练分类头」双路融合（各占 50%）：
规则公式保证可解释与开箱即用，分类头从 12 维 blendshape 特征上学习，
支持规则采样与人工标注的增量训练。</p>
<div class="kpis" style="margin:12px 0">
  <div class="kpi"><div class="v">{eh.get("source") or "未训练"}</div>
    <div class="l">分类头来源</div><div class="s">蒸馏 / 在线 / 人工</div></div>
  <div class="kpi"><div class="v">{eh.get("samples", 0)}</div>
    <div class="l">样本库条数</div><div class="s">其中人工标注 {eh.get("human", 0)} 条</div></div>
  <div class="kpi"><div class="v">{("%.1f%%" % (float(eh.get("val_acc")) * 100)) if isinstance(eh.get("val_acc"), (int, float)) else "--"}</div>
    <div class="l">留出集准确率</div><div class="s">真实样本优先，缺失时为蒸馏自洽性</div></div>
</div>
{eh_table}
{pr_table}
<p class="legend">说明：蒸馏样本上的留出集准确率
{("%.1f%%" % (float(dis_eval.get("accuracy")) * 100)) if isinstance(dis_eval.get("accuracy"), (int, float)) else "--"}
反映的是「网络能否复现规则口径」的自洽性检查；真实泛化能力以真实采集/人工标注样本的
混淆矩阵为准（行=真实表情，列=模型预测，对角线为正确）。</p>"""

    n_samples = int(data.get("samples") or 0)
    min_n = int(data.get("min_samples") or 60)
    if trained:
        train_tip = (f'训练样本已达阈值（{n_samples} / {min_n} 条），每次会话结束会用 SQLite 历史记录'
                     f'自动增量重训，模型随使用越来越懂你。')
    else:
        need = max(0, min_n - n_samples)
        train_tip = (f'样本进度 <b>{n_samples} / {min_n}</b> 条 —— 再积累 <b>{need}</b> 条即可自动开始增量训练。'
                     f'正常使用摄像头学习（会话结束后自动积累），无需任何手动操作。')
    train_tip = f'<div class="tip">{train_tip}</div>'

    # ---- 实时推理沙盒：拖动滑杆看逻辑回归风险如何变化（w/b 来自当前在线模型）----
    bias = float(data.get("bias") or 0.0)
    warn_thr = float(data.get("warn_threshold") or 0.65)
    sliders = "".join(
        f'<div class="sb-row"><span class="sb-name">{f.get("label")}'
        f'<span class="fkey">{f.get("key")} · w={float(f.get("w") or 0.0):+.2f}</span></span>'
        f'<input type="range" min="-3" max="3" step="0.1" value="0" data-w="{float(f.get("w") or 0.0):.4f}" '
        f'oninput="sbox()"><span class="sb-val" id="v_{f.get("key")}">0.0</span></div>'
        for f in sorted(feats, key=lambda x: -abs(float(x.get("w") or 0.0))))
    sandbox = f"""
<section class="card"><h2>实时推理沙盒（拖动滑杆，看模型如何判定风险）</h2>
<p class="hint">滑杆为<b>标准化特征值</b>（0=个人历史平均水平，正=比平时更糟）。风险由当前在线模型的
w·x + b 经 sigmoid 计算，与真实推理同公式 —— 直观理解「哪些特征最能把你推向分心」。</p>
<div class="sb-grid">{sliders}</div>
<div class="sb-out">
  <div class="sb-bar"><i id="sbFill" style="width:0%"></i>
    <u style="left:{warn_thr * 100:.0f}%" title="预警阈值"></u></div>
  <div class="sb-read"><span>分心风险 <b id="sbRisk">0%</b></span>
    <span id="sbVerdict" class="sb-ok">安全区</span></div>
</div>
<p class="legend">黑色竖线为在线预警阈值（{warn_thr * 100:.0f}%）——超过它系统就会提前 30 秒提醒你。
试着把「分数斜率」拉高或「闭眼占比」拉大，看风险怎么飙升；再把它们归零看模型如何回到安全区。</p>
</section>
<script>
const SB_BIAS = {bias:.4f}, SB_WARN = {warn_thr:.4f};
function sbox(){{
  let z = SB_BIAS;
  document.querySelectorAll('.sb-grid input[type=range]').forEach(r => {{
    z += parseFloat(r.dataset.w) * parseFloat(r.value);
  }});
  document.querySelectorAll('.sb-row').forEach(row => {{
    const r = row.querySelector('input[type=range]');
    row.querySelector('.sb-val').textContent = parseFloat(r.value).toFixed(1);
  }});
  const p = 1 / (1 + Math.exp(-z));
  document.getElementById('sbRisk').textContent = Math.round(p * 100) + '%';
  document.getElementById('sbFill').style.width = (p * 100).toFixed(1) + '%';
  const v = document.getElementById('sbVerdict');
  if (p >= SB_WARN) {{ v.textContent = '高风险区 → 会触发预警'; v.className = 'sb-bad'; }}
  else if (p >= SB_WARN * 0.6) {{ v.textContent = '临界区 → 注意状态'; v.className = 'sb-mid'; }}
  else {{ v.textContent = '安全区'; v.className = 'sb-ok'; }}
}}
sbox();
</script>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 分心预测模型卡片</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(185px,1fr)); gap:12px; margin:18px 0; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:14px 16px; }}
.kpi .v {{ font-size:23px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .l {{ color:var(--muted); font-size:13px; margin-top:2px; }}
.kpi .s {{ color:var(--dim); font-size:12px; margin-top:4px; }}
.card h2 {{ font-size:15.5px; margin:0 0 10px; }}
.hint {{ color:var(--muted); font-size:13.5px; line-height:1.9; margin:0; }}
.frow {{ display:grid; grid-template-columns:170px 1fr 64px; align-items:center; gap:12px; margin:8px 0; }}
.fname {{ font-size:13.5px; color:var(--text); }}
.fkey {{ display:block; color:var(--dim); font-size:11px; }}
.fbar {{ height:12px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
        overflow:hidden; position:relative; }}
.fbar i {{ display:block; height:100%; border-radius:6px; }}
.fbar u {{ position:absolute; top:0; bottom:0; width:2px; background:#93c5fd; }}
.fval {{ font-size:13px; text-align:right; font-family:var(--mono); }}
.legend {{ color:var(--dim); font-size:12.5px; margin-top:10px; line-height:1.8; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; color:var(--text); margin-top:10px; line-height:1.8; }}
.cmp {{ width:100%; border-collapse:collapse; margin-top:12px; font-size:13.5px; }}
.cmp th, .cmp td {{ padding:8px 10px; border-bottom:1px solid var(--line-soft); text-align:center; }}
.cmp th:first-child, .cmp td:first-child {{ text-align:left; color:var(--muted); }}
.cmp th {{ color:var(--text); font-weight:600; background:var(--card-2); }}
.sb-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:4px 22px; margin:10px 0; }}
.sb-row {{ display:grid; grid-template-columns:150px 1fr 40px; align-items:center; gap:10px; padding:4px 0; }}
.sb-name {{ font-size:12.5px; }}
.sb-row input[type=range] {{ width:100%; accent-color:#2dd4bf; cursor:pointer; }}
.sb-val {{ font-size:12px; text-align:right; font-family:var(--mono); color:var(--muted); }}
.sb-out {{ margin-top:10px; }}
.sb-bar {{ position:relative; height:16px; background:var(--card-2); border:1px solid var(--line);
          border-radius:8px; overflow:hidden; }}
.sb-bar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,#f59e0b,#ef4444);
            border-radius:8px; transition:width .15s; }}
.sb-bar u {{ position:absolute; top:0; bottom:0; width:2px; background:#fff; opacity:.85; }}
.sb-read {{ display:flex; justify-content:space-between; align-items:baseline; margin-top:6px; font-size:13.5px; }}
.sb-read b {{ font-size:20px; color:var(--accent-2); }}
.sb-ok {{ color:#86efac; }}
.sb-mid {{ color:#fcd34d; }}
.sb-bad {{ color:#fca5a5; font-weight:700; }}
</style></head><body>
{pages.topbar("model")}
<div class="page">
<div class="page-head">
  <div><h1>分心预测模型卡片</h1>
  <p class="meta">逻辑回归（基线）+ 时序模型（1D-CNN / LSTM 同接口可选，自研纯 NumPy，零额外依赖）·
  特征权重、训练样本量、双模型回测对比与近 7 天预警回测</p></div>
</div>
<div class="kpis">{kpis}</div>
<section class="card"><h2>双模型选型对比（逻辑回归 vs 时序模型）</h2>
{cmp_html}
</section>
<section class="card"><h2>特征权重（正=提高分心风险，负=降低风险）</h2>
{bars_html}
{bars_legend}
<p class="legend">权重基于标准化特征；每次会话结束后用 SQLite 历史记录增量重训，
样本不足 {min_n} 条时使用人工标定的启发式权重。</p>
{train_tip}
</section>
<section class="card"><h2>近 7 天预警回测</h2>
<p class="hint">{bt_html}</p>
<div class="tip">回测口径与在线预警完全一致：滑窗提前 {int(data.get("horizon_s") or 30)} 秒推理，
风险 ≥ {float(data.get("warn_threshold") or 0.65) * 100:.0f}% 记一次预警；
预警后 {int(data.get("horizon_s") or 30)} 秒内出现「分心状态或分数 &lt; 45」记一次命中。</div>
</section>
<section class="card"><h2>表情自训练分类头（规则 + 神经网络双路融合）</h2>
{eh_html}
</section>
{sandbox}
<section class="card"><h2>工作原理</h2>
<p class="hint">① 特征：最近 {data.get("window_s")} 秒的十维统计（分数均值/方差/斜率、闭眼占比、
眨眼频率、坐姿波动、视线偏离、离开占比、哈欠、休息阶段）；<br>
② 标签：该窗口之后 {int(data.get("horizon_s") or 30)} 秒内是否出现分心；<br>
③ 训练：梯度下降 + L2 正则 + 类别不平衡加权，会话结束自动增量重训（历史样本全量回放）；
时序模型另用逐帧 8 维信号训练 1D-CNN 或 LSTM（config.predict_temporal_model 选择），
并在时间切分上与逻辑回归做回测对比；<br>
④ 推理：每 {float(data.get("interval_s") or 2.0):g} 秒一次，风险超阈值即触发实时预警事件，并写入学习报告。</p>
</section>
</div></body></html>"""


def _hex_radar_svg(dims):
    """六维能力雷达（AI 评价页）：dims=[{label, score}]，纯 SVG 无 JS 依赖。"""
    pts = [d for d in (dims or []) if isinstance(d, dict)][:6]
    if len(pts) < 3:
        return ""
    cx = cy = 95.0
    r = 62.0
    n = len(pts)

    def _xy(i, frac):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * frac * math.cos(ang), cy + r * frac * math.sin(ang)

    rings = "".join(
        '<polygon points="%s" fill="none" stroke="var(--line)" stroke-width="1"/>' %
        " ".join("%.1f,%.1f" % _xy(i, frac) for i in range(n))
        for frac in (0.25, 0.5, 0.75, 1.0))
    axes = "".join(
        '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--line)" stroke-width="1"/>'
        % (cx, cy, _xy(i, 1.0)[0], _xy(i, 1.0)[1]) for i in range(n))
    poly, dots, labels = [], [], []
    for i, d in enumerate(pts):
        v = max(0.0, min(100.0, float(d.get("score") or 0.0)))
        p = _xy(i, max(0.07, v / 100.0))
        poly.append("%.1f,%.1f" % p)
        dots.append('<circle cx="%.1f" cy="%.1f" r="2.6" fill="#2dd4bf"/>' % p)
        lx, ly = _xy(i, 1.24)
        anchor = "middle" if abs(lx - cx) <= 8 else ("end" if lx < cx else "start")
        color = "#4ade80" if v >= 75 else ("#fbbf24" if v >= 55 else "#f87171")
        labels.append(
            '<text x="%.1f" y="%.1f" text-anchor="%s" font-size="10.5" fill="var(--muted)">%s</text>'
            '<text x="%.1f" y="%.1f" text-anchor="%s" font-size="10.5" font-weight="700" fill="%s">%.0f</text>'
            % (lx, ly, anchor, _esc(str(d.get("label") or "")),
               lx, ly + 12, anchor, color, v))
    value = '<polygon points="%s" fill="rgba(45,212,191,.18)" stroke="#2dd4bf" stroke-width="2" stroke-linejoin="round"/>' % " ".join(poly)
    return ('<svg viewBox="0 0 190 190" style="width:230px;max-width:100%;display:block;margin:0 auto">'
            + rings + axes + value + "".join(dots) + "".join(labels) + "</svg>")


def _mini_spark_svg(values, w=150, h=34, color="#2dd4bf"):
    """无坐标轴迷你折线（维度趋势用），样本 <2 返回空串。"""
    seq = [float(v) for v in (values or []) if v is not None]
    if len(seq) < 2:
        return ""
    lo, hi = min(seq), max(seq)
    span = max(1e-6, hi - lo)
    pts = []
    for i, v in enumerate(seq):
        x = 3 + (w - 6) * i / (len(seq) - 1)
        y = 3 + (h - 6) * (1 - (v - lo) / span)
        pts.append("%.1f,%.1f" % (x, y))
    return (f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" '
            f'stroke-width="2" stroke-linejoin="round"/></svg>')


def _score_trend_svg(rows, w=640, h=120):
    """评价历史总分走势（按时间正序的迷你面积图），样本 <2 条返回空。"""
    seq = [float(r["total_score"]) for r in reversed(rows or [])
           if r.get("total_score") is not None]
    if len(seq) < 2:
        return ""
    lo, hi = min(seq), max(seq)
    pad = max(4.0, (hi - lo) * 0.18)
    lo_p = max(0.0, lo - pad)
    span = max(1e-6, (hi + pad) - lo_p)
    pts = []
    for i, v in enumerate(seq):
        x = 10 + (w - 20) * i / (len(seq) - 1)
        y = 10 + (h - 44) * (1 - (v - lo_p) / span)
        pts.append((x, y))
    line = " ".join("%.1f,%.1f" % p for p in pts)
    area = ("M%.1f,%.1f " % (pts[0][0], h - 26)
            + " ".join("L%.1f,%.1f" % p for p in pts)
            + " L%.1f,%.1f Z" % (pts[-1][0], h - 26))
    dots = "".join('<circle cx="%.1f" cy="%.1f" r="3" fill="#0b1220" stroke="#2dd4bf" stroke-width="2"/>' % p
                   for p in pts)
    first, last = seq[0], seq[-1]
    best = max(seq)
    return f"""<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto">
<polygon points="{area}" fill="rgba(45,212,191,.12)"/>
<polyline points="{line}" fill="none" stroke="#2dd4bf" stroke-width="2.2" stroke-linejoin="round"/>
{dots}
<text x="{pts[0][0]:.1f}" y="{h - 10}" text-anchor="start" font-size="11" fill="var(--dim)">首次 {first:.1f}</text>
<text x="{w - 10:.1f}" y="{h - 10}" text-anchor="end" font-size="11" fill="var(--accent-2)">最新 {last:.1f}</text>
<text x="{(pts[0][0] + pts[-1][0]) / 2:.1f}" y="{h - 10}" text-anchor="middle" font-size="11" fill="var(--dim)">最高 {best:.1f}</text>
</svg>"""


def _evaluation_html(rows, latest):
    """AI 评价页：KPI + 最新评价详情（分数环 / 雷达 / 六维 / 三卡）+ 追问教练 + 历史走势与列表。"""
    if not latest:
        body = ('<div class="empty-box">'
                '<p>还没有可评价的会话。</p>'
                '<p class="hint">在仪表盘完成一次学习会话（建议 ≥10 分钟）后，'
                '系统会自动生成多维 AI 评价：六维评分、亮点、待改进项与可执行的下一步动作。</p>'
                '<p><a class="btn" href="/">去仪表盘开始学习 →</a></p></div>')
        return _evaluation_shell("AI 学习评价", "会话结束自动生成 · 规则评价 + 智能体评价", body)

    total = float(latest.get("total_score") or 0)
    grade = latest.get("grade_label") or "--"
    gkey = latest.get("grade") or ""
    gcls = " fair" if gkey == "fair" else (" weak" if gkey == "weak" else "")

    # ---- 历史统计 KPI：次数 / 平均 / 最高 / 近期趋势 ----
    scores = [float(r["total_score"]) for r in (rows or [])
              if r.get("total_score") is not None]
    recent = scores[:3]
    older = scores[3:6]
    if recent and older:
        d = sum(recent) / len(recent) - sum(older) / len(older)
        trend_val = "%+.1f" % d
        trend_foot = ("近 3 次平均高于之前 %.1f 分" % d) if d >= 0 else ("近 3 次平均低于之前 %.1f 分" % -d)
        trend_cls = "" if d >= 0 else " style='color:#fbbf24'"
    elif recent:
        trend_val = "积累中"
        trend_foot = "再完成 %d 次评价即可对比趋势" % max(1, 4 - len(scores))
        trend_cls = " style='font-size:19px'"
    else:
        trend_val = "--"
        trend_foot = "暂无历史"
        trend_cls = ""
    avg_txt = "%.1f" % (sum(scores) / len(scores)) if scores else "--"
    kpis = "".join([
        f'<div class="kpi"><div class="v">{len(rows or [])}</div>'
        f'<div class="l">累计评价次数</div><div class="s">每次会话结束自动生成</div></div>',
        f'<div class="kpi"><div class="v">{avg_txt}</div>'
        f'<div class="l">历史平均总分</div><div class="s">满分 100</div></div>',
        f'<div class="kpi"><div class="v">{"%.1f" % max(scores) if scores else "--"}</div>'
        f'<div class="l">历史最高分</div><div class="s">巅峰表现</div></div>',
        f'<div class="kpi"><div class="v"{trend_cls}>{trend_val}</div>'
        f'<div class="l">近期趋势</div><div class="s">{trend_foot}</div></div>',
    ])

    dims = []
    for d in (latest.get("dimensions") or []):
        sc = float(d.get("score") or 0)
        cls = "" if sc >= 75 else (" mid" if sc >= 55 else " low")
        dims.append(
            '<div class="dim"><span class="dname">%s</span>'
            '<span class="dbar"><i class="%s" style="width:%.1f%%"></i></span>'
            '<span class="dval">%.1f</span>'
            '<span class="ddetail">%s</span></div>'
            % (_esc(str(d.get("label") or d.get("key") or "")), cls, max(0.0, min(100.0, sc)), sc,
               _esc(str(d.get("detail") or ""))))

    def _notes(title, cls, items):
        # 评价文本可能来自大模型输出（可被窗口标题等外部数据间接污染），一律转义
        lis = "".join("<li>%s</li>" % _esc(str(i)) for i in (items or [])) or "<li>—</li>"
        return ('<div class="note"><span class="ntitle %s">%s</span><ul>%s</ul></div>'
                % (cls, _esc(title), lis))

    st = latest.get("stats") or {}
    is_llm = latest.get("engine") == "llm"
    meta = ("会话 %s · 时长 %.0f 分钟 · 均分 %.1f · 专注占比 %.0f%%"
            % (latest.get("session_id") or "--",
               float(st.get("duration") or 0) / 60.0,
               float(st.get("avg_score") or 0),
               float(st.get("focus_ratio") or 0) * 100))
    encourage = ""
    if latest.get("encouragement"):
        encourage = ('<p class="encourage">💪 %s</p>'
                     % _esc(str(latest["encouragement"])))
    weak = min(((float(d.get("score") or 0), str(d.get("label") or "")) for d in latest.get("dimensions") or []),
               default=(0, ""))
    weak_tip = ""
    if weak[0] and weak[0] < 70:
        weak_tip = ('<div class="tip">六维中最薄弱的是 <b>%s</b>（%.0f 分）——'
                    '把它作为下一次学习的改进重点，比追求总分更有效。</div>'
                    % (_esc(weak[1]), weak[0]))
    hero = f"""
<div class="kpis eval-kpis">{kpis}</div>
<div class="hero">
  <div class="ring" style="--p:{max(0.0, min(100.0, total)):.1f}">
    <div class="ring-in"><span>{total:.1f}</span><small>分</small></div>
  </div>
  <div class="hero-meta">
    <span class="grade{gcls}">{_esc(str(grade))}</span>
    <p class="headline">{_esc(str(latest.get('headline') or '--'))}</p>
    <p class="summary">{_esc(str(latest.get('summary') or ''))}</p>
    {encourage}
    <p class="hint">{_esc(meta)} · 评价来源：{'大模型智能体（按需取数）' if is_llm else '离线规则引擎'}</p>
  </div>
</div>
<div class="detail-grid">
  <section class="radar-box"><h3 class="sec-sm">六维能力雷达</h3>{_hex_radar_svg(latest.get('dimensions'))}</section>
  <div class="dims">{''.join(dims)}</div>
</div>
<div class="notes">
  {_notes('亮点', 'ok', latest.get('highlights'))}
  {_notes('待改进', 'warn', latest.get('issues'))}
  {_notes('下一步动作', 'accent', latest.get('actions'))}
</div>
{weak_tip}
<p class="hint">维度分数由可复现的规则口径给出（阈值集中在 config.py），大模型负责把数据讲成
可读的评价与行动建议；两者结合既可解释又有个性化。</p>
<div class="ask">
  <h3 class="sec-sm">追问 AI 教练</h3>
  <p class="hint">对这份评价有疑问？直接追问，例如「为什么专注占比只有这么多？」或「下一次怎么提到 80 分？」</p>
  <div class="ask-row">
    <input id="coachQ" maxlength="200" placeholder="输入你的问题…">
    <button id="coachBtn" onclick="askCoach()">发送</button>
  </div>
  <div class="coach-a" id="coachA" style="display:none"></div>
</div>
<script>
const EVAL_SID = {json.dumps(str(latest.get('session_id') or ''))};
async function askCoach(){{
  const q = document.getElementById('coachQ').value.trim();
  if (!q) return;
  const box = document.getElementById('coachA');
  const btn = document.getElementById('coachBtn');
  btn.disabled = true; box.style.display = 'block';
  box.textContent = '思考中…（未配置大模型时走离线规则引擎，会快很多）';
  try {{
    const r = await fetch('/api/evaluation/ask', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{question: q, session_id: EVAL_SID}})}});
    const d = await r.json();
    box.textContent = d.answer || d.error || '（无返回）';
  }} catch (e) {{ box.textContent = '请求失败：' + e.message; }}
  btn.disabled = false;
}}
document.getElementById('coachQ').addEventListener('keydown', e => {{ if (e.key === 'Enter') askCoach(); }});
</script>
"""

    trs = []
    for r in (rows or []):
        ts = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("created_at") or 0)))
        rs = r.get("stats") or {}
        dur = rs.get("duration")
        dur_txt = ("%.0f 分钟" % (float(dur) / 60.0)) if dur else "-"
        fr = rs.get("focus_ratio")
        fr_txt = ("%.0f%%" % (float(fr) * 100)) if isinstance(fr, (int, float)) else "-"
        eng = "大模型" if r.get("engine") == "llm" else "规则"
        trs.append(
            '<tr><td><a href="/report/%s">%s</a></td><td>%s</td>'
            '<td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class="hl">%s</td></tr>'
            % (_esc(str(r.get("session_id") or "")), _esc(str(r.get("session_id") or "")), ts,
               ("%.1f" % float(r["total_score"])) if r.get("total_score") is not None else "-",
               _esc(str(r.get("grade_label") or "-")),
               dur_txt, fr_txt, eng,
               _esc((r.get("headline") or "")[:48])))
    table = ("<table class='hist'><thead><tr><th>会话</th><th>生成时间</th><th>总分</th>"
             "<th>等级</th><th>时长</th><th>专注占比</th><th>来源</th><th>总评</th></tr></thead><tbody>%s</tbody></table>"
             % ("".join(trs) or
                "<tr><td colspan='8' class='empty'>暂无历史评价</td></tr>"))
    trend = _score_trend_svg(rows)
    trend_block = ""
    if trend:
        trend_block = ("<h2 class='sec'>历史总分走势</h2>"
                       "<section class='card trend-card'>" + trend + "</section>")

    # ---- 六维趋势：每个维度一条迷你折线（时间正序），并给出首末变化 ----
    chrono = [r for r in reversed(rows or []) if isinstance(r.get("dimensions"), list)]
    dim_rows = []
    if chrono and latest.get("dimensions"):
        for d in latest.get("dimensions") or []:
            key = d.get("key")
            label = str(d.get("label") or key or "")
            vals, sids = [], []
            for r in chrono:
                for x in r["dimensions"]:
                    if x.get("key") == key and x.get("score") is not None:
                        vals.append(float(x["score"]))
                        sids.append(str(r.get("session_id") or ""))
                        break
            if len(vals) >= 2:
                delta = vals[-1] - vals[0]
                dcol = "#4ade80" if delta >= 0 else "#fbbf24"
                dim_rows.append(
                    '<div class="dtrend"><span class="dname">%s</span>%s'
                    '<span class="dd"><b style="color:%s">%+.1f</b> 首末变化</span></div>'
                    % (_esc(label), _mini_spark_svg(vals), dcol, delta))
    dim_trend_block = ""
    if dim_rows:
        dim_trend_block = ("<h2 class='sec'>六维趋势（每维度随会话的变化）</h2>"
                           "<section class='card'><div class='dtrends'>%s</div>"
                           "<p class='legend' style='margin-top:8px'>折线为各维度分数随时间的走势；"
                           "持续下滑的维度值得警惕，稳定的短板则会拖住总分。</p></section>"
                           % "".join(dim_rows))

    # ---- 两次评价对比：内嵌 JSON（转义 </ 防止 </script> 提前闭合）----
    cmp_rows = []
    for r in (rows or []):
        ts = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("created_at") or 0)))
        cmp_rows.append({
            "sid": str(r.get("session_id") or ""),
            "ts": ts,
            "total": r.get("total_score"),
            "dims": [{"key": x.get("key"), "label": x.get("label"), "score": x.get("score")}
                     for x in (r.get("dimensions") or []) if isinstance(x, dict)],
        })
    cmp_json = json.dumps(cmp_rows, ensure_ascii=False).replace("</", "<\\/")
    compare_block = ""
    if len(cmp_rows) >= 2:
        compare_block = f"""
<h2 class='sec'>评价对比（任选两次会话）</h2>
<section class='card'>
<div class="cmp-row">
  <select id="cmpA"></select>
  <span class="cmp-vs">vs</span>
  <select id="cmpB"></select>
</div>
<div id="cmpOut"></div>
<p class="legend" style="margin-top:8px">对比两次会话的六维分数与总分差异，定位「退步在哪个维度」；
配合六维趋势看长期，配合对比看单次。</p>
</section>
<script>
const CMP = {cmp_json};
const escH = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
function fillCmpSel(){{
  const a = document.getElementById('cmpA'), b = document.getElementById('cmpB');
  const opts = CMP.map((r, i) => `<option value="${{i}}">${{escH(r.sid.slice(-6))}} · ${{escH(r.ts)}} · ${{r.total == null ? '-' : r.total}}分</option>`).join('');
  a.innerHTML = opts; b.innerHTML = opts;
  a.value = 0; b.value = Math.min(1, CMP.length - 1);
  a.onchange = renderCmp; b.onchange = renderCmp;
  renderCmp();
}}
function renderCmp(){{
  const ra = CMP[+document.getElementById('cmpA').value] || {{}};
  const rb = CMP[+document.getElementById('cmpB').value] || {{}};
  const dims = ra.dims || [];
  const dimB = {{}};
  (rb.dims || []).forEach(x => {{ dimB[x.key] = x; }});
  const row = x => {{
    const va = x.score, vb = (dimB[x.key] || {{}}).score;
    const d = (va != null && vb != null) ? (vb - va) : null;
    const dTxt = d == null ? '--' : (d >= 0 ? '+' : '') + d.toFixed(1);
    const dCol = d == null ? 'var(--dim)' : (d >= 0 ? '#4ade80' : '#fbbf24');
    return `<tr><td>${{escH(x.label)}}</td><td>${{va == null ? '-' : va}}</td>` +
      `<td>${{vb == null ? '-' : vb}}</td><td style="color:${{dCol}};font-weight:700">${{dTxt}}</td></tr>`;
  }};
  const tot = (ra.total != null && rb.total != null) ? rb.total - ra.total : null;
  const totTxt = tot == null ? '--' : (tot >= 0 ? '+' : '') + tot.toFixed(1);
  const totCol = tot == null ? 'var(--dim)' : (tot >= 0 ? '#4ade80' : '#fbbf24');
  document.getElementById('cmpOut').innerHTML =
    `<table class='hist' style="margin-top:10px"><thead><tr><th>维度</th>` +
    `<th>${{escH(ra.sid.slice(-6))}}（${{escH(ra.ts)}}）</th>` +
    `<th>${{escH(rb.sid.slice(-6))}}（${{escH(rb.ts)}}）</th><th>变化</th></tr></thead><tbody>` +
    dims.map(row).join('') +
    `<tr><td><b>总分</b></td><td><b>${{ra.total == null ? '-' : ra.total}}</b></td>` +
    `<td><b>${{rb.total == null ? '-' : rb.total}}</b></td>` +
    `<td style="color:${{totCol}};font-weight:800">${{totTxt}}</td></tr></tbody></table>`;
}}
fillCmpSel();
</script>"""

    return _evaluation_shell("AI 学习评价", "会话结束自动生成 · 规则评价 + 智能体评价",
                             hero + trend_block + dim_trend_block + compare_block
                             + "<h2 class='sec'>评价历史</h2>" + table)


def _evaluation_shell(title, sub, body):
    """AI 评价页外壳（与全站顶栏/配色一致）。"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · {title}</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin:14px 0 4px; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:12px 15px; }}
.kpi .v {{ font-size:23px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .l {{ color:var(--muted); font-size:12.5px; margin-top:2px; }}
.kpi .s {{ color:var(--dim); font-size:11.5px; margin-top:4px; }}
.hero {{ display:flex; gap:22px; align-items:center; margin:16px 0 8px; }}
.ring {{ --p:0; width:126px; height:126px; border-radius:50%; flex:0 0 126px; display:grid; place-items:center;
  background: conic-gradient(var(--accent-2) calc(var(--p) * 1%), var(--card-2) 0); }}
.ring-in {{ width:102px; height:102px; border-radius:50%; background:var(--card); display:grid; place-items:center;
  grid-auto-flow:column; gap:2px; align-content:center; }}
.ring-in span {{ font-size:36px; font-weight:800; color:var(--accent-2); }}
.ring-in small {{ font-size:12px; color:var(--muted); align-self:end; padding-bottom:6px; }}
.hero-meta {{ min-width:0; }}
.grade {{ display:inline-block; font-size:13px; font-weight:700; padding:2px 12px; border-radius:999px;
  color:#04121a; background:linear-gradient(135deg,#22d3ee,var(--accent-2)); margin-bottom:8px; }}
.grade.fair {{ background:linear-gradient(135deg,#fbbf24,#f59e0b); }}
.grade.weak {{ background:linear-gradient(135deg,#fb7185,#ef4444); }}
.headline {{ margin:0 0 6px; font-size:15px; font-weight:600; line-height:1.6; }}
.summary {{ margin:0 0 6px; font-size:13.5px; color:var(--text); opacity:.88; line-height:1.85; }}
.encourage {{ margin:0 0 6px; font-size:13.5px; color:#86efac; line-height:1.8; }}
.hint {{ color:var(--muted); font-size:12.5px; line-height:1.85; }}
.detail-grid {{ display:grid; grid-template-columns:270px 1fr; gap:18px; align-items:start; margin:14px 0 4px; }}
.radar-box {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
             border-radius:14px; padding:12px; }}
.sec-sm {{ font-size:13.5px; margin:0 0 6px; color:var(--text); }}
.dims {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px 22px; margin:0; }}
.dim {{ display:grid; grid-template-columns:66px 1fr 46px; align-items:center; gap:10px; }}
.dname {{ font-size:13px; }}
.dbar {{ height:9px; border-radius:5px; background:var(--card-2); border:1px solid var(--line); overflow:hidden; }}
.dbar i {{ display:block; height:100%; border-radius:5px; background:linear-gradient(90deg,#16a34a,#4ade80); }}
.dbar i.mid {{ background:linear-gradient(90deg,#d97706,#fbbf24); }}
.dbar i.low {{ background:linear-gradient(90deg,#dc2626,#f87171); }}
.dval {{ font-size:13px; text-align:right; font-variant-numeric:tabular-nums; }}
.ddetail {{ grid-column:1/-1; font-size:11.5px; color:var(--dim); margin:-2px 0 4px 76px; }}
.notes {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin:18px 0 10px; }}
.note {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line); border-radius:14px; padding:12px 14px; }}
.ntitle {{ display:inline-block; font-size:12px; font-weight:700; padding:2px 10px; border-radius:999px; margin-bottom:7px; }}
.ntitle.ok {{ color:#86efac; background:rgba(34,197,94,.14); }}
.ntitle.warn {{ color:#fcd34d; background:rgba(245,158,11,.14); }}
.ntitle.accent {{ color:#7dd3fc; background:rgba(56,189,248,.14); }}
.note ul {{ margin:0; padding-left:17px; }}
.note li {{ font-size:13px; line-height:1.8; margin-bottom:4px; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; margin:10px 0; line-height:1.8; }}
.ask {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:14px; padding:14px 16px; margin:16px 0 8px; }}
.ask-row {{ display:flex; gap:8px; margin-top:8px; }}
.ask-row input {{ flex:1; background:var(--card-2); border:1px solid var(--line); color:var(--text);
                 border-radius:10px; padding:9px 12px; font-size:13.5px; outline:none; }}
.ask-row input:focus {{ border-color:#22d3ee; }}
.ask-row button {{ background:linear-gradient(135deg,#22d3ee,var(--accent-2)); color:#06121a; font-weight:700;
                  border:none; border-radius:10px; padding:9px 18px; cursor:pointer; font-family:inherit; }}
.ask-row button:disabled {{ opacity:.5; cursor:default; }}
.coach-a {{ margin-top:10px; background:var(--card-2); border:1px solid var(--line); border-radius:10px;
           padding:11px 13px; font-size:13.5px; line-height:1.9; white-space:pre-wrap; }}
.sec {{ font-size:16px; margin:24px 0 8px; }}
.trend-card {{ padding:14px 16px; }}
.dtrends {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); gap:10px; }}
.dtrend {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:10px 12px;
          display:grid; grid-template-columns:64px 1fr; gap:6px; align-items:center; }}
.dtrend .dname {{ font-size:12.5px; color:var(--muted); }}
.dtrend .dd {{ grid-column:1/-1; font-size:11.5px; color:var(--dim); }}
.cmp-row {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.cmp-row select {{ background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:8px 10px; font-size:13px; outline:none; max-width:280px; }}
.cmp-row select:focus {{ border-color:#22d3ee; }}
.cmp-vs {{ color:var(--accent-2); font-weight:800; }}
td.hl {{ color:var(--text); }}
@media (max-width:820px) {{ .detail-grid {{ grid-template-columns:1fr; }} .dims, .notes {{ grid-template-columns:1fr; }} }}
</style></head><body>
{pages.topbar("evaluation")}
<div class="page">
<div class="page-head">
  <div><h1>{title}</h1><p class="meta">{sub}</p></div>
</div>
{body}
</div></body></html>"""


def _reports_list_html(sessions, limit=60):
    """历史报告列表：统计条 + 搜索/过滤/排序 + 多选批量删除 + 列表导出。"""
    rows = []
    total_dur = 0.0
    scored = []
    for s in sessions:
        sid = _esc(str(s["id"]))
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(s["started_at"] or 0))
        dur = s["duration"] or 0.0
        total_dur += float(dur)
        dur_txt = f"{int(dur // 60)}分{int(dur % 60):02d}秒"
        avg = f"{s['avg_score']:.1f}" if s["avg_score"] is not None else "-"
        if s["avg_score"] is not None:
            scored.append((float(s["avg_score"]), str(s["id"]), dur))
        sm = s.get("summary") or {}
        fr = sm.get("focus_ratio")
        fr_txt = f"{float(fr) * 100:.0f}%" if isinstance(fr, (int, float)) else "-"
        risk_n = int(sm.get("risk_events") or 0)
        mode = "演示" if s["mode"] == "demo" else "摄像头"
        rows.append(
            f'<tr data-sid="{sid}" data-mode="{s["mode"]}" data-score="{avg}">'
            f'<td class="ck"><input type="checkbox" class="pick" data-sid="{sid}"></td>'
            f'<td><a href="/report/{sid}">{sid}</a></td>'
            f"<td>{started}</td><td class='num'>{dur_txt}</td>"
            f"<td class='num'>{avg}</td><td class='num'>{fr_txt}</td>"
            f"<td class='num'>{risk_n or '-'}</td><td>{mode}</td>"
            f'<td class="ops">'
            f'<a class="btn sm" href="/api/session/{sid}/export.csv" title="导出该会话逐秒指标（Excel 兼容）">CSV</a> '
            f'<button class="del" data-sid="{sid}" title="删除该会话及其全部数据">删除</button></td></tr>'
        )
    body = "".join(rows) or '<tr><td colspan="9" class="empty">暂无历史会话</td></tr>'

    n = len(sessions)
    best = max(scored, default=None)
    best_html = ('<a href="/report/%s">%s（%.1f 分）</a>' % (_esc(best[1]), _esc(best[1]), best[0])
                 if best else "--")
    stats = "".join([
        f'<div class="kpi"><div class="value accent">{n}</div><div class="label">会话总数</div>'
        f'<div class="foot">本次加载 {limit} 条上限</div></div>',
        f'<div class="kpi"><div class="value accent">{int(total_dur // 3600)}h{int(total_dur % 3600 // 60):02d}m</div>'
        f'<div class="label">累计学习时长</div><div class="foot">列表内合计</div></div>',
        f'<div class="kpi"><div class="value">{len(scored)}</div><div class="label">有效评分会话</div>'
        f'<div class="foot">已生成学习报告</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:17px">{best_html}</div>'
        f'<div class="label">最佳会话</div><div class="foot">按平均注意力</div></div>',
    ])
    more_link = ""
    if n >= limit and limit < 300:
        more_link = (f'<a class="btn sm" href="/reports?limit={min(300, limit + 120)}" '
                     f"style=\"margin-left:10px\">加载更早的会话（已到 {limit} 条上限）</a>")

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 历史报告</title>
<style>
td.ops {{ white-space: nowrap; }}
td.ck, th.ck {{ width:30px; text-align:center; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:12px; margin:18px 0; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:14px 16px; }}
.kpi .value {{ font-size:24px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .label {{ color:var(--muted); font-size:13px; margin-top:2px; }}
.kpi .foot {{ color:var(--dim); font-size:12px; margin-top:4px; }}
.kpi .value a {{ color:inherit; font-size:15px; }}
.filters {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:0 0 12px; }}
.filters input {{ flex:1; min-width:150px; background:var(--card-2); border:1px solid var(--line);
                 color:var(--text); border-radius:10px; padding:8px 12px; font-size:13px; outline:none; }}
.filters input:focus {{ border-color:#22d3ee; }}
.filters select {{ background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:8px 10px; font-size:13px; outline:none; cursor:pointer; }}
.filters .bulk {{ background:var(--card-hover); border:1px solid var(--line); color:var(--text);
                 border-radius:10px; padding:8px 12px; font-size:13px; cursor:pointer; }}
.filters .bulk:hover {{ border-color:#f87171; color:#f87171; }}
.filters .bulk:disabled {{ opacity:.4; cursor:default; }}
.pick {{ accent-color: #2dd4bf; }}
tr.sel td {{ background: rgba(45, 212, 191, .06); }}
</style></head><body>
{pages.topbar("reports")}
<div class="page narrow">
<div class="page-head">
  <div><h1>历史报告</h1>
  <p class="meta">点击会话编号查看完整学习报告；CSV 可导出逐秒指标；「删除」连同记录/事件/评价一并清除（隐私清理）</p></div>
  <div class="actions"><a class="btn sm" href="/api/sessions/export.csv" title="一行一次会话的汇总表，删除前建议先备份">导出列表 CSV</a>
  <a class="btn sm" href="/analytics">学习画像</a><a class="btn sm" href="/weekly">周报</a></div>
</div>
<div class="kpis">{stats}</div>
<div class="filters">
  <input id="q" placeholder="搜索会话 ID…">
  <select id="modeSel">
    <option value="">全部模式</option>
    <option value="camera">摄像头</option>
    <option value="demo">演示</option>
  </select>
  <select id="sortSel">
    <option value="time">最近优先</option>
    <option value="score">分数最高</option>
    <option value="dur">时长最长</option>
  </select>
  <button class="bulk" id="bulkDel" disabled>删除选中（0）</button>
</div>
<table class="card" style="padding:6px 10px">
<thead><tr><th class="ck"><input type="checkbox" id="pickAll" title="全选/反选"></th>
<th>会话</th><th>开始时间</th><th class="num">时长</th><th class="num">平均注意力</th>
<th class="num">专注占比</th><th class="num">预警</th><th>模式</th><th></th></tr></thead>
<tbody id="rows">{body}</tbody></table>
<div class="hint" style="margin-top:12px">共 {_esc(str(n))} 个会话（按 {limit} 条上限加载）。删除操作不可恢复，批量删除前建议先「导出列表 CSV」备份。{more_link}</div></div>
<script>
const tbody = document.getElementById('rows');
const q = document.getElementById('q'), modeSel = document.getElementById('modeSel'),
      sortSel = document.getElementById('sortSel');
function applyFilters() {{
  const kw = q.value.trim().toLowerCase();
  const mode = modeSel.value, sort = sortSel.value;
  const trs = [...tbody.querySelectorAll('tr[data-sid]')];
  trs.forEach(tr => {{
    const okKw = !kw || (tr.dataset.sid || '').toLowerCase().includes(kw);
    const okMode = !mode || tr.dataset.mode === mode;
    tr.style.display = (okKw && okMode) ? '' : 'none';
  }});
  if (sort === 'score' || sort === 'dur') {{
    trs.sort((a, b) => {{
      if (sort === 'score') return (parseFloat(b.dataset.score) || 0) - (parseFloat(a.dataset.score) || 0);
      const pa = a.children[3], pb = b.children[3]; // 时长列文本 "X分YY秒"
      const toS = t => {{ const m = /([0-9]+)分([0-9]+)秒/.exec(t.textContent); return m ? (+m[1]) * 60 + (+m[2]) : 0; }};
      return toS(pb) - toS(pa);
    }});
    trs.forEach(tr => tbody.appendChild(tr));
  }}
}}
q.addEventListener('input', applyFilters);
modeSel.addEventListener('change', applyFilters);
sortSel.addEventListener('change', applyFilters);

// ---- 多选批量删除 ----
const bulkBtn = document.getElementById('bulkDel');
function picked() {{ return [...tbody.querySelectorAll('input.pick:checked')]; }}
function syncBulk() {{
  const n = picked().length;
  bulkBtn.disabled = !n;
  bulkBtn.textContent = '删除选中（' + n + '）';
}}
tbody.addEventListener('change', e => {{
  if (!e.target.classList.contains('pick')) return;
  e.target.closest('tr').classList.toggle('sel', e.target.checked);
  syncBulk();
}});
document.getElementById('pickAll').addEventListener('change', e => {{
  const on = e.target.checked;
  tbody.querySelectorAll('tr[data-sid]').forEach(tr => {{
    if (tr.style.display === 'none') return;   // 只选当前可见行
    tr.querySelector('input.pick').checked = on;
    tr.classList.toggle('sel', on);
  }});
  syncBulk();
}});
bulkBtn.addEventListener('click', async () => {{
  const ids = picked().map(i => i.dataset.sid);
  if (!ids.length) return;
  if (!confirm('确定删除选中的 ' + ids.length + ' 个会话？此操作不可恢复，建议先导出备份。')) return;
  bulkBtn.disabled = true;
  let ok = 0, fail = 0;
  for (const sid of ids) {{
    try {{
      const res = await fetch('/api/session/' + encodeURIComponent(sid), {{ method: 'DELETE' }});
      if (res.ok) {{
        ok++;
        const tr = tbody.querySelector('tr[data-sid="' + sid.replace(/"/g, '\\\\"') + '"]');
        if (tr) tr.remove();
      }} else fail++;
    }} catch (e) {{ fail++; }}
  }}
  alert('批量删除完成：成功 ' + ok + ' 个' + (fail ? '，失败 ' + fail + ' 个' : ''));
  syncBulk();
}});

document.getElementById('rows').addEventListener('click', async (ev) => {{
  const btn = ev.target.closest('button.del');
  if (!btn) return;
  const sid = btn.dataset.sid || '';
  if (!confirm('确定删除会话 ' + sid + ' 的全部数据？此操作不可恢复。')) return;
  btn.disabled = true;
  try {{
    const res = await fetch('/api/session/' + encodeURIComponent(sid), {{ method: 'DELETE' }});
    if (res.ok) {{
      const tr = btn.closest('tr');
      if (tr) tr.remove();
    }} else {{
      const d = await res.json().catch(() => ({{}}));
      alert('删除失败：' + (d.detail || res.status));
      btn.disabled = false;
    }}
  }} catch (e) {{
    alert('删除失败：' + e.message);
    btn.disabled = false;
  }}
}});
</script>
</body></html>"""


def _mobile_html():
    """手机家长端：只读数值 + 成就 + 日报，无画面（隐私优先）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<meta name="theme-color" content="#0b1220">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 家长端</title>
<style>
.wrap{padding:18px 16px 44px;max-width:560px;margin:0 auto}
h1{font-size:20px;margin:0 0 2px;font-weight:800}
.meta{color:var(--dim);font-size:12px;margin-bottom:6px}
.card{background:linear-gradient(180deg,var(--card),var(--card-2));border:1px solid var(--line);
      border-radius:16px;padding:16px;margin-top:12px;box-shadow:var(--shadow)}
.hero{display:flex;align-items:center;gap:16px}
.ring{width:96px;height:96px;border-radius:50%;flex:none;display:flex;align-items:center;
      justify-content:center;position:relative;background:conic-gradient(#2dd4bf 0deg,var(--line) 0deg)}
.ring::after{content:"";position:absolute;inset:9px;border-radius:50%;background:var(--card-2)}
.ring b{position:relative;z-index:1;font-size:25px;color:var(--accent-2)}
.hero .t1{font-size:16px;font-weight:700}
.hero .t2{color:var(--muted);font-size:13px;margin-top:4px;line-height:1.7}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;
      background:rgba(56,189,248,.12);color:#93c5fd;border:1px solid rgba(56,189,248,.25)}
.kpis{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:12px}
.kpi{background:var(--card-2);border:1px solid var(--line);border-radius:12px;padding:11px 12px}
.kpi .v{font-size:19px;font-weight:800;color:var(--accent-2);font-variant-numeric:tabular-nums}
.kpi .l{font-size:12px;color:var(--muted);margin-top:2px}
h2{font-size:14px;margin:0 0 10px}
.badges{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.b{background:var(--card-2);border:1px solid var(--line);border-radius:10px;padding:9px 10px;opacity:.5;
   transition:opacity .2s,border-color .2s}
.b.on{opacity:1;border-color:rgba(45,212,191,.4)}
.b .n{font-size:12.5px;font-weight:600}
.b.on .n{color:var(--accent-2)}
.b .p{height:4px;background:var(--line-soft);border-radius:3px;margin-top:7px;overflow:hidden}
.b .p i{display:block;height:100%;background:linear-gradient(90deg,#22d3ee,var(--accent-2))}
.b .s{font-size:11px;color:var(--dim);margin-top:4px}
.week{color:var(--muted);font-size:12.5px;margin-top:10px;line-height:1.8}
.trend{display:flex;gap:6px;align-items:flex-end;height:86px;margin-top:6px}
.tday{flex:1;display:flex;flex-direction:column;align-items:center;gap:5px;height:100%;justify-content:flex-end}
.tday .tb{width:100%;border-radius:5px 5px 2px 2px;min-height:3px;background:var(--line)}
.tday .tl{color:var(--dim);font-size:10.5px}
.dots{display:flex;gap:6px;margin-top:8px}
.dots .dt{flex:1;text-align:center;font-size:10px;color:var(--dim)}
.dots .dt i{display:block;width:10px;height:10px;border-radius:50%;background:var(--line);margin:0 auto 3px}
.dots .dt i.on{background:#22d4bf;background:#22d3ee;box-shadow:0 0 6px #22d3ee66}
.vskpis{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-top:4px}
pre.report{white-space:pre-wrap;font-family:inherit;font-size:13px;line-height:1.9;margin:0;color:var(--text)}
button{background:linear-gradient(135deg,#22d3ee,var(--accent-2));color:#06121a;font-weight:700;border:none;
       border-radius:10px;padding:11px 16px;font-size:13.5px;margin-top:12px;width:100%;cursor:pointer;
       font-family:inherit;box-shadow:0 4px 16px rgba(34,211,238,.28)}
button:active{filter:brightness(1.1)}
.note{color:var(--dim);font-size:12px;line-height:1.8;margin-top:10px}
.err{color:#fca5a5;font-size:12px;margin-top:8px}
</style></head><body>""" + pages.topbar("mobile") + """
<div class="wrap">
<h1>家长端</h1>
<div class="meta">只同步学习数值，不传输任何画面</div>

<section class="card">
  <div class="hero">
    <div class="ring" id="ring"><b id="score">--</b></div>
    <div>
      <div class="t1"><span id="state">等待中</span> <span class="pill" id="active">未开始</span></div>
      <div class="t2" id="sub">孩子开始学习后，这里会显示实时状态。</div>
    </div>
  </div>
  <div class="kpis">
    <div class="kpi"><div class="v" id="study">--</div><div class="l">本次专注时长</div></div>
    <div class="kpi"><div class="v" id="streak">--</div><div class="l">连续专注</div></div>
    <div class="kpi"><div class="v" id="pred">--</div><div class="l">30 秒分心风险</div></div>
    <div class="kpi"><div class="v" id="expr">--</div><div class="l">当前表情</div></div>
  </div>
</section>

<section class="card">
  <h2>今日汇总</h2>
  <div class="kpis">
    <div class="kpi"><div class="v" id="tdDur">--</div><div class="l">学习时长</div></div>
    <div class="kpi"><div class="v" id="tdFocus">--</div><div class="l">专注时长</div></div>
    <div class="kpi"><div class="v" id="tdAvg">--</div><div class="l">平均专注分</div></div>
    <div class="kpi"><div class="v" id="tdRisk">--</div><div class="l">分心预警</div></div>
  </div>
  <div class="week" id="tdSub">今日暂无学习记录</div>
</section>

<section class="card">
  <h2>成就徽章 <span class="pill" id="ach-count"></span></h2>
  <div class="badges" id="badges"></div>
  <div class="week" id="week"></div>
</section>

<section class="card">
  <h2>近 7 天注意力与打卡 <span class="pill">查看完整画像 →</span></h2>
  <div class="trend" id="trend"><div class="week">加载中…</div></div>
  <div class="dots" id="dots"></div>
  <div class="week" id="trendTip">单日专注 ≥10 分钟记一次打卡 · 数据加载后显示黄金时段</div>
</section>

<section class="card" onclick="location.href='/weekly'">
  <h2>本周 vs 上周 <span class="pill">查看完整周报 →</span></h2>
  <div class="vskpis">
    <div class="kpi"><div class="v" id="wFocusMin">--</div><div class="l">本周专注(分)</div></div>
    <div class="kpi"><div class="v" id="wDelta">--</div><div class="l">较上周</div></div>
    <div class="kpi"><div class="v" id="wAvgScore">--</div><div class="l">本周平均分</div></div>
  </div>
  <div class="week" id="vsSub">加载中…</div>
</section>

<section class="card">
  <h2>本周小结 <span class="pill" id="wkStreak"></span></h2>
  <pre class="report" id="wkSummary">加载中…</pre>
</section>

<section class="card">
  <h2>今日日报</h2>
  <pre class="report" id="report">加载中…</pre>
  <button onclick="sendReport()">把今日日报发送到家长邮箱 / 微信</button>
  <div class="note">需在服务端配置 SMTP 或 Webhook（见 README「每日学习日报」）。发送内容仅统计数据。</div>
  <div class="err" id="err"></div>
</section>

<script>
function fmtMin(m){ m=Math.max(0,Math.round(m||0)); return m>=60 ? (m/60).toFixed(1)+' 小时' : m+' 分钟'; }
function esc(s){ return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const STATE_COLOR = {focused:'#2dd4bf', distracted:'#f87171', fatigued:'#fbbf24', away:'var(--muted)', unknown:'var(--dim)'};

async function refresh(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session || {};
    const score = Math.round(s.score||0);
    const state = s.state||'unknown';
    const color = STATE_COLOR[state] || 'var(--dim)';
    document.getElementById('score').textContent = score;
    document.getElementById('ring').style.background =
      `conic-gradient(${color} ${score*3.6}deg, var(--line) 0deg)`;
    document.getElementById('state').textContent = s.state_label || '等待中';
    document.getElementById('active').textContent = s.session_active ? '学习中' : '未开始';
    const e = s.expression || {};
    let sub = '表情：' + (e.label_cn || '中性');
    if (s.forced) sub += ' · 演示触发：' + s.forced;
    else if ((s.forecast||{}).level === 'high') sub += ' · 近期容易分心，建议休息';
    document.getElementById('sub').textContent = sub;
    document.getElementById('study').textContent = fmtMin((s.study_time||0)/60);
    document.getElementById('streak').textContent = fmtMin((s.focus_streak||0)/60);
    const f = s.forecast || {};
    document.getElementById('pred').textContent = f.risk!=null ? Math.round(f.risk*100)+'%' : '--';
    document.getElementById('expr').textContent = (e.label_cn || '中性');
  }catch(e){}
}

async function loadAch(){
  try{
    const a = await (await fetch('/api/achievements')).json();
    document.getElementById('ach-count').textContent = a.earned + ' / ' + a.total;
    document.getElementById('badges').innerHTML = (a.badges||[]).map(b => `
      <div class="b ${b.earned?'on':''}">
        <div class="n">${b.earned?'★ ':''}${esc(b.name)}</div>
        <div class="p"><i style="width:${Math.round(b.progress*100)}%"></i></div>
        <div class="s">${b.value} / ${b.target} ${b.unit}</div>
      </div>`).join('');
    const w = a.week||{};
    document.getElementById('week').textContent =
      `连续学习 ${a.streak_days} 天 · 本周专注 ${fmtMin(w.focus_minutes)} / ${fmtMin(w.goal_minutes)}（${Math.round((w.progress||0)*100)}%）· 今日 ${fmtMin(a.today_focus_minutes)}`;
  }catch(e){}
}

async function loadReport(){
  try{
    const r = await (await fetch('/api/report/daily')).json();
    document.getElementById('report').textContent = r.text || '今日暂无数据';
    // 今日汇总：同一份数据填充（省一次请求）
    document.getElementById('tdDur').textContent = fmtMin(r.duration_minutes);
    document.getElementById('tdFocus').textContent = fmtMin(r.focus_minutes);
    document.getElementById('tdAvg').textContent =
      r.avg_score != null ? Number(r.avg_score).toFixed(1) : '--';
    document.getElementById('tdRisk').textContent = (r.risk_events || 0) + ' 次';
    document.getElementById('tdSub').textContent = r.sessions > 0
      ? '共 ' + r.sessions + ' 个会话 · 分心 ' + fmtMin(r.distracted_minutes)
        + ' · 娱乐 ' + fmtMin(r.fun_minutes || 0) + ' · 困惑提醒 ' + (r.confusion_events || 0) + ' 次'
      : '今日暂无学习记录';
  }catch(e){ document.getElementById('report').textContent = '日报加载失败'; }
}

async function loadTrend(){
  try{
    const data = await (await fetch('/api/analytics/overview?days=14')).json();
    const daily = data.daily || [];
    const box = document.getElementById('trend');
    if(!daily.length){ box.innerHTML = '<div class="week">暂无历史数据</div>'; return; }
    const cur = daily.slice(-7), prev = daily.slice(0, 7);
    box.innerHTML = cur.map(d => {
      const v = d.avg_score;
      const hpx = v == null ? 3 : Math.max(4, v / 100 * 74);
      const color = v == null ? 'var(--line)' : (v >= 75 ? '#22c55e' : v >= 60 ? '#2dd4bf' :
                    v >= 45 ? '#f59e0b' : '#ef4444');
      const tip = d.label + (v == null ? ' 无数据' : ' · ' + v + ' 分 · 专注 '
        + Math.round(d.focus_minutes || 0) + ' 分钟');
      return '<div class="tday" title="' + tip + '"><div class="tb" style="height:' +
        hpx + 'px;background:' + color + '"></div><div class="tl">' +
        (d.label || '').slice(3) + '</div></div>';
    }).join('');
    // 打卡点：单日专注 ≥10 分钟记一次（与小组打卡同口径）
    document.getElementById('dots').innerHTML = cur.map(d =>
      '<div class="dt"><i class="' + ((d.focus_minutes || 0) >= 10 ? 'on' : '') + '"></i>' +
      Math.round(d.focus_minutes || 0) + '分</div>').join('');
    // 黄金时段提示
    const bh = (data.totals || {}).best_hour;
    const tipEl = document.getElementById('trendTip');
    if (bh != null) {
      tipEl.textContent = '黄金时段 ' + String(bh).padStart(2, '0') + ':00-' +
        String(bh + 1).padStart(2, '0') + ':00，重要任务可安排在此时段 · 单日专注 ≥10 分钟记一次打卡';
    } else {
      tipEl.textContent = '单日专注 ≥10 分钟记一次打卡 · 继续积累后显示黄金时段';
    }
    // 本周 vs 上周
    const sum = arr => arr.reduce((a, d) => a + (d.focus_minutes || 0), 0);
    const cf = sum(cur), pf = sum(prev);
    document.getElementById('wFocusMin').textContent = Math.round(cf);
    const delta = pf > 0 ? Math.round((cf - pf) / pf * 100) : null;
    const dEl = document.getElementById('wDelta');
    if (delta == null) {
      dEl.textContent = pf > 0 ? '--' : '新一周';
      dEl.style.color = 'var(--accent-2)';
    } else {
      dEl.textContent = (delta >= 0 ? '+' : '') + delta + '%';
      dEl.style.color = delta >= 0 ? '#4ade80' : '#fbbf24';
    }
    const scored = cur.filter(d => d.avg_score != null && (d.minutes || 0) >= 1);
    const avg = scored.length
      ? (scored.reduce((a, d) => a + d.avg_score * d.minutes, 0) /
         scored.reduce((a, d) => a + d.minutes, 0)).toFixed(1) : '--';
    document.getElementById('wAvgScore').textContent = avg;
    document.getElementById('vsSub').textContent = pf > 0
      ? '上周专注 ' + Math.round(pf) + ' 分钟 · ' + (delta == null ? '' :
        (delta >= 0 ? '本周继续保持，目标再 +10%' : '本周有所回落，试试恢复固定学习时段'))
      : '上周暂无数据，本周记录将作为对比基线';
  }catch(e){ /* 趋势加载失败保持占位 */ }
}

async function sendReport(){
  const err = document.getElementById('err');
  err.textContent = '';
  try{
    const r = await fetch('/api/report/daily/send', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({channel:'auto'})});
    const d = await r.json();
    if(!r.ok) throw new Error(d.detail || ('HTTP '+r.status));
    err.style.color = 'var(--accent-2)';
    err.textContent = '已发送（' + (d.channels||[]).join(' + ') + '）';
  }catch(e){ err.style.color = '#fca5a5'; err.textContent = e.message; }
}

refresh(); loadAch(); loadReport(); loadTrend(); loadWeekly();
setInterval(refresh, 2000);
setInterval(loadAch, 30000);
setInterval(loadReport, 60000);
setInterval(loadTrend, 60000);
setInterval(loadWeekly, 300000);

async function loadWeekly(){
  try{
    const w = await (await fetch('/api/weekly')).json();
    const strip = s => String(s || '').replace(/<[^>]+>/g, '');
    const lines = (w.sentences || []).slice(0, 4).map(s => '· ' + strip(s));
    const tip = (w.tips || [])[0];
    if (tip) lines.push('建议：' + strip(tip[1] || tip));
    document.getElementById('wkSummary').textContent =
      lines.length ? lines.join('\n') : '本周暂无学习记录';
    document.getElementById('wkStreak').textContent =
      w.streak_days ? '连续学习 ' + w.streak_days + ' 天' : '';
  }catch(e){
    document.getElementById('wkSummary').textContent = '周报加载失败';
  }
}
</script>
</div>
</body></html>"""


def _widget_html():
    """可嵌入任何网课平台的迷你状态卡片（iframe friendly）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
<title>慧眸认知 · 状态卡片</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;background:transparent}
body{font-family:"Microsoft YaHei",system-ui,sans-serif;color:var(--text);padding:0}
.card{background:linear-gradient(160deg,var(--card-2),var(--bg));border:1px solid var(--line);border-radius:16px;
      padding:14px 16px;display:flex;align-items:center;gap:14px;max-width:360px}
.ring{width:72px;height:72px;border-radius:50%;flex:none;position:relative;display:flex;
      align-items:center;justify-content:center;background:conic-gradient(#2dd4bf 0deg,var(--line) 0deg)}
.ring::after{content:"";position:absolute;inset:7px;border-radius:50%;background:var(--card-2)}
.ring b{position:relative;z-index:1;font-size:19px}
.t1{font-size:14px;font-weight:600;display:flex;align-items:center;gap:8px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--dim)}
.dot.on{background:#2dd4bf;box-shadow:0 0 0 3px #2dd4bf33}
.t2{font-size:12px;color:var(--muted);margin-top:5px;line-height:1.6}
.badge{font-size:11px;background:var(--card-hover);color:#93c5fd;border-radius:999px;padding:1px 8px}
.warn{color:#fbbf24}
.danger{color:#f87171}
a{color:#22d3ee;text-decoration:none;font-size:11px}
</style></head><body>
<div class="card">
  <div class="ring" id="ring"><b id="score">--</b></div>
  <div style="flex:1;min-width:0">
    <div class="t1"><span class="dot" id="dot"></span><span id="state">等待学习</span>
      <span class="badge" id="pomo" style="display:none"></span></div>
    <div class="t2" id="sub">慧眸认知 · 实时专注状态</div>
    <div class="t2"><a href="/" target="_blank">打开完整仪表盘 →</a></div>
  </div>
</div>
<script>
const C = {focused:'#2dd4bf', distracted:'#f87171', fatigued:'#fbbf24', away:'var(--muted)', unknown:'var(--dim)'};
async function refresh(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session||{};
    const sc = Math.round(s.score||0), st = s.state||'unknown', col = C[st]||'var(--dim)';
    score.textContent = sc;
    ring.style.background = `conic-gradient(${col} ${sc*3.6}deg, var(--line) 0deg)`;
    state.textContent = s.state_label || '等待学习';
    dot.className = 'dot' + (s.session_active?' on':'');
    const f = s.forecast||{}, e = s.expression||{};
    let sub = s.session_active ? `专注 ${Math.round((s.study_time||0)/60)} 分钟 · 表情 ${e.label_cn||'中性'}` : '点击开始会话后显示实时状态';
    if(f.risk!=null && f.risk>=0.65) sub += ` · <span class="warn">分心风险 ${Math.round(f.risk*100)}%</span>`;
    if(st==='distracted') sub = '<span class="danger">检测到分心，已提醒回到学习</span>';
    if(st==='fatigued') sub = '<span class="warn">检测到疲劳，建议休息一下</span>';
    sub2.innerHTML = sub;
    const p = s.pomodoro||{};
    if(p.active && p.phase){ pomo.style.display=''; pomo.textContent=(p.phase==='focus'?'专注':'休息')+' '+Math.ceil(p.remaining||0)+'s'; }
    else pomo.style.display='none';
    // postMessage 桥：父页面（网课平台）无需同源/轮询即可收到状态，跨域 iframe 也能用
    try{ parent.postMessage({type:'huimou:state', score:sc, state:st,
      state_label:s.state_label||'', risk:(f.risk==null?null:f.risk),
      expression:(e.label_cn||''), active:!!s.session_active}, '*'); }catch(e2){}
  }catch(e){}
}
// 兼容不同浏览器：用 id 直接引用
const ring = document.getElementById('ring'), score = document.getElementById('score');
const state = document.getElementById('state'), dot = document.getElementById('dot');
const sub2 = document.getElementById('sub'), pomo = document.getElementById('pomo');
refresh(); setInterval(refresh, 2000);
</script>
</body></html>"""


def _classroom_html():
    """教师端课堂模式页面：多脸逐人注意力分布（实时轮询）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 课堂模式（教师端）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     padding:0}
.page{max-width:1180px;margin:0 auto;padding:26px 20px 0}
h1{font-size:22px;margin:0 0 4px}
.meta{color:var(--muted);font-size:13px;line-height:1.8}
a{color:#22d3ee;text-decoration:none}
.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:16px 0}
button{background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:10px;
       padding:9px 16px;font-size:13px;cursor:pointer}
button:hover{border-color:#22d3ee;color:#22d3ee}
button.primary{background:#0ea5b7;border-color:#0ea5b7;color:#fff}
button.primary:hover{background:#22d3ee;color:#062a33}
button:disabled{opacity:.45;cursor:default}
input{width:64px;background:var(--card-2);border:1px solid var(--line);color:var(--text);border-radius:10px;
      padding:9px 10px;font-size:13px;outline:none}
#status{color:var(--muted);font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:14px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi-value{font-size:26px;font-weight:700;color:var(--accent-2)}
.kpi-label{color:var(--muted);font-size:13px;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:14px}
.card h2{font-size:15px;margin:0 0 10px}
.distbar{display:flex;height:18px;border-radius:999px;overflow:hidden;background:var(--card-2)}
.distbar i{height:100%;transition:width .4s}
.legend{display:flex;gap:14px;flex-wrap:wrap;margin-top:8px;color:var(--muted);font-size:12.5px}
.legend b{color:var(--text);font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.podium{text-align:center;background:var(--card-2);border:1px solid var(--line);border-radius:10px;
       padding:7px 0;letter-spacing:10px;color:var(--muted);font-size:13px;margin-bottom:14px}
.seat-row{display:grid;grid-template-columns:56px repeat(3,1fr);gap:12px;margin-bottom:12px;align-items:stretch}
.row-tag{color:var(--dim);font-size:12px;display:flex;align-items:center}
.att{width:100%;border-collapse:collapse;font-size:13px;margin-top:6px}
.att th,.att td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left}
.att th{color:var(--muted);font-weight:500;font-size:12.5px}
.att td.on{color:var(--accent-2)}
.att td.off{color:var(--dim)}
.seat{background:var(--card-2);border:1px solid var(--line);border-radius:14px;padding:14px}
.tline{width:100%;height:110px;display:block}
.risk-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}
.risk-item{background:var(--card-2);border:1px solid #ef444455;border-radius:12px;padding:10px 13px;font-size:13px}
.risk-item b{font-size:14px}
.risk-item .why{color:#fca5a5;margin-top:4px;line-height:1.7}
.risk-item.ok{border-color:#22c55e66}
.risk-item.ok .why{color:#86efac}
.summary-line{color:var(--muted);font-size:12.5px;margin-top:8px;line-height:1.8}
.logbox{max-height:220px;overflow-y:auto;font-size:12.5px;line-height:1.9}
.logbox .lg{display:flex;gap:8px;padding:5px 8px;border-bottom:1px dashed var(--line)}
.logbox .lg .t{color:var(--dim);flex:none}
.logbox .lg.act{color:#fca5a5}
.logbox .lg.rec{color:#86efac}
.seat.risk{border-color:#ef444488;box-shadow:0 0 0 1px #ef444433 inset}
.seat .top{display:flex;justify-content:space-between;align-items:baseline}
.seat .name{font-size:15px;font-weight:600}
.seat .seatid{color:var(--dim);font-size:12px}
.seat .score{font-size:30px;font-weight:700;margin:6px 0 2px}
.seat .row{display:flex;justify-content:space-between;color:var(--muted);font-size:12.5px;margin-top:4px}
.chip{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;
      border:1px solid var(--line)}
.chip.focused{color:#22c55e;border-color:#22c55e88}
.chip.normal{color:#38bdf8;border-color:#38bdf888}
.chip.distracted{color:#f59e0b;border-color:#f59e0b88}
.chip.fatigued{color:#a78bfa;border-color:#a78bfa88}
.chip.away{color:var(--dim)}
.chip.off{color:var(--dim);border-style:dashed}
.spark{margin-top:8px}
.empty{color:var(--muted);font-size:13.5px;line-height:2}
</style></head><body>""" + pages.topbar("classroom") + """<div class="page">
<h1>课堂模式 · 教师端</h1>
<p class="meta">多脸逐人注意力统计：演示模式为 6 人教室模拟（每人独立剧本、同一套真实评分链路）；
摄像头模式逐人统计同框人脸（主脸 + 检测到的其他人脸）。数据仅数值汇总，不含画面。</p>

<div class="controls">
  <span>课堂人数</span><input id="seats" type="number" min="1" max="9" value="6">
  <button class="primary" id="startBtn" onclick="startClass()">开始课堂</button>
  <button id="stopBtn" onclick="stopClass()">结束课堂</button>
  <span id="status">未开始</span>
</div>

<div class="kpis">
  <div class="kpi"><div class="kpi-value" id="kPresent">--</div><div class="kpi-label">在场人数</div></div>
  <div class="kpi"><div class="kpi-value" id="kAvg">--</div><div class="kpi-label">班级平均注意力</div></div>
  <div class="kpi"><div class="kpi-value" id="kFocus">--</div><div class="kpi-label">专注率（当前专注人数占比）</div></div>
  <div class="kpi"><div class="kpi-value" id="kRisk">--</div><div class="kpi-label">需关注人数</div></div>
  <div class="kpi"><div class="kpi-value" id="kArrived">--</div><div class="kpi-label">到课人数（累计签到）</div></div>
  <div class="kpi"><div class="kpi-value" id="kDur">--</div><div class="kpi-label">课堂时长</div></div>
</div>

<section class="card">
  <h2>班级状态分布</h2>
  <div class="distbar" id="distbar"></div>
  <div class="legend" id="legend"></div>
</section>

<section class="card">
  <h2>班级平均注意力时间线 <span class="chip" style="margin-left:8px">近 8 分钟</span></h2>
  <div id="timeline"><div class="empty">开始课堂后自动记录班级均分走势。</div></div>
</section>

<section class="card">
  <h2>重点关注</h2>
  <div class="risk-list" id="riskList"><div class="empty">开始课堂后，状态不佳的学生会出现在这里。</div></div>
</section>

<section class="card">
  <h2>课堂事件流 <span class="chip" id="evCount" style="margin-left:8px">0</span></h2>
  <div class="logbox" id="evLog"><div class="lg"><span class="t">--:--:--</span>学生进入/离开「需关注」状态时会记录在此，并随课堂小结 CSV 一并导出。</div></div>
</section>

<section class="card">
  <h2>逐人注意力（座位布局视图）</h2>
  <div id="grid"><div class="empty">点击「开始课堂」启动逐人统计。</div></div>
  <div class="summary-line" id="sumLine"></div>
</section>

<section class="card">
  <h2>考勤签到 <span class="chip" id="attSummary" style="margin-left:8px">—</span>
    <button style="float:right" onclick="exportCsv()">导出课堂小结 CSV</button></h2>
  <table class="att"><thead><tr><th>座位</th><th>姓名</th><th>签到时间</th><th>累计在场</th><th>专注占比</th><th>状态</th></tr></thead>
  <tbody id="attRows"><tr><td colspan="6" class="empty">点击「开始课堂」后自动记录签到。</td></tr></tbody></table>
</section>

<script>
const COLORS = {focused:'#22c55e', normal:'#38bdf8', distracted:'#f59e0b',
                fatigued:'#a78bfa', away:'var(--dim)'};
const LABELS = {focused:'专注', normal:'一般', distracted:'分心', fatigued:'疲劳', away:'离开'};
let timer = null, lastBoard = null;
let avgHist = [];        // 班级均分时间线样本 {t, v}
let classStart = null;   // 课堂开始时间（秒）

function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

function drawTimeline(){
  if (avgHist.length < 2){ return; }
  const W = 900, H = 110, padL = 30, padR = 8, padT = 8, padB = 18;
  const t0 = avgHist[0].t, t1 = Math.max(avgHist[avgHist.length-1].t, t0 + 30);
  const span = Math.max(1, t1 - t0);
  const x = t => padL + (W - padL - padR) * (t - t0) / span;
  const y = v => padT + (H - padT - padB) * (1 - Math.max(0, Math.min(100, v)) / 100);
  const pts = avgHist.map(p => x(p.t).toFixed(1) + ',' + y(p.v).toFixed(1)).join(' ');
  const area = 'M' + x(t0).toFixed(1) + ',' + (H - padB) + ' L' +
    avgHist.map(p => x(p.t).toFixed(1) + ',' + y(p.v).toFixed(1)).join(' L') +
    ' L' + x(avgHist[avgHist.length-1].t).toFixed(1) + ',' + (H - padB) + ' Z';
  const grid = [25, 50, 75].map(g =>
    '<line x1="' + padL + '" y1="' + y(g) + '" x2="' + (W - padR) + '" y2="' + y(g) +
    '" stroke="var(--line-soft)" stroke-dasharray="3 4"/>' +
    '<text x="2" y="' + (y(g) + 3) + '" font-size="9" fill="var(--dim)">' + g + '</text>').join('');
  const last = avgHist[avgHist.length - 1];
  document.getElementById('timeline').innerHTML =
    '<svg class="tline" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' +
    grid +
    '<polygon points="' + area + '" fill="rgba(34,211,238,.10)"/>' +
    '<polyline points="' + pts + '" fill="none" stroke="#22d3ee" stroke-width="2"/>' +
    '<circle cx="' + x(last.t).toFixed(1) + '" cy="' + y(last.v).toFixed(1) + '" r="3.5" fill="#22d3ee"/>' +
    '<text x="' + Math.min(W - 40, x(last.t) + 6).toFixed(1) + '" y="' + (y(last.v) - 6).toFixed(1) +
    '" font-size="11" font-weight="700" fill="#7dd3fc">' + last.v.toFixed(1) + '</text>' +
    '</svg>';
}

function renderRisk(rows){
  const box = document.getElementById('riskList');
  const risky = rows.filter(r => r.present &&
    (r.score < 55 || r.state === 'distracted' || r.state === 'fatigued'));
  // ---- 事件流：学生进入/离开需关注状态时记录（含原因）----
  const nowSet = new Set(risky.map(r => r.name + '|' + r.seat));
  if (!prevRiskySet.size) prevRiskySet = nowSet;   // 首帧不刷历史
  risky.forEach(r => {{
    const k = r.name + '|' + r.seat;
    if (prevRiskySet.has(k)) return;
    const why = [];
    if (r.state === 'distracted') why.push('分心');
    if (r.state === 'fatigued') why.push('疲劳');
    if (r.score < 55) why.push('均分 ' + r.score.toFixed(1));
    pushEv('⚠ ' + esc(r.name) + '（' + esc(r.seat) + '）进入需关注：' + why.join('/'), true);
  }});
  prevRiskySet.forEach(k => {{
    if (nowSet.has(k)) return;
    const nm = k.split('|')[0], st = k.split('|')[1];
    pushEv('✓ ' + esc(nm) + '（' + esc(st) + '）状态恢复', false);
  }});
  prevRiskySet = nowSet;

  if (!rows.length){
    box.innerHTML = '<div class="empty">开始课堂后，状态不佳的学生会出现在这里。</div>';
    return;
  }
  if (!risky.length){
    box.innerHTML = '<div class="risk-item ok"><b>全班状态良好</b>' +
      '<div class="why">没有学生需要重点关注，继续保持。</div></div>';
    return;
  }
  risky.sort((a, b) => a.score - b.score);
  box.innerHTML = risky.map(r => {
    const why = [];
    if (r.state === 'distracted') why.push('处于分心状态');
    if (r.state === 'fatigued') why.push('出现疲劳迹象');
    if (r.score < 55) why.push('平均注意力 ' + r.score.toFixed(1) + ' 分偏低');
    if ((r.focus_ratio || 0) < 0.4) why.push('专注占比仅 ' + Math.round(r.focus_ratio * 100) + '%');
    return '<div class="risk-item"><b>' + esc(r.name) + '（' + esc(r.seat) + '）</b>' +
      '<div class="why">' + why.join('；') + '</div></div>';
  }).join('');
}

let prevRiskySet = new Set();
let riskEvents = [];
function pushEv(html, warn){
  const box = document.getElementById('evLog');
  if (box.firstChild && box.firstChild.textContent.indexOf('记录在此') >= 0) box.innerHTML = '';
  const time = new Date().toTimeString().slice(0, 8);
  riskEvents.push({t: time, text: html, warn: !!warn});
  if (riskEvents.length > 200) riskEvents.shift();
  const div = document.createElement('div');
  div.className = 'lg' + (warn ? ' act' : ' rec');
  div.innerHTML = '<span class="t">' + time + '</span><span>' + html + '</span>';
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 60) box.removeChild(box.lastChild);
  document.getElementById('evCount').textContent = riskEvents.length;
}

function exportCsv(){
  const b = lastBoard;
  if (!b || !b.rows || !b.rows.length){ alert('暂无课堂数据，先开始一次课堂。'); return; }
  const lines = ['座位,姓名,签到时间,累计在场(秒),专注占比(%),平均注意力,当前状态,是否到课'];
  b.rows.forEach(r => {
    const came = r.first_seen != null;
    const t = came ? new Date(r.first_seen * 1000).toTimeString().slice(0, 8) : '';
    lines.push([r.seat, r.name, t, Math.round(r.present_s || 0),
      Math.round((r.focus_ratio || 0) * 100),
      r.present ? r.score.toFixed(1) : '', r.present ? r.state_label : '', came ? '是' : '否'].join(','));
  });
  if (riskEvents.length) {
    lines.push('', '课堂事件流（需关注状态变化）', '时间,事件,类型');
    riskEvents.forEach(e => lines.push([e.t,
      '"' + e.text.replace(/&[a-z]+;/g, '').replace(/"/g, '""') + '"',
      e.warn ? '进入需关注' : '恢复'].join(',')));
  }
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '课堂小结_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}

function sparkSvg(hist){
  if(!hist || hist.length < 2) return '';
  const W = 220, H = 40, n = hist.length;
  const pts = hist.map((v, i) =>
    ((W * i / (n - 1)).toFixed(1)) + ',' + (H - Math.max(0, Math.min(100, v)) / 100 * H).toFixed(1));
  return '<svg class="spark" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="40">' +
    '<polyline points="' + pts.join(' ') + '" fill="none" stroke="#22d3ee" stroke-width="2"/></svg>';
}

function seatCard(r){
  const risk = r.present && (r.score < 55 || r.state === 'distracted' || r.state === 'fatigued');
  const chip = r.present
    ? '<span class="chip ' + r.state + '">' + esc(r.state_label) + '</span>'
    : '<span class="chip off">未检测到</span>';
  const color = COLORS[r.state] || 'var(--text)';
  return '<div class="seat' + (risk ? ' risk' : '') + '">' +
    '<div class="top"><span class="name">' + esc(r.name) + '</span>' +
    '<span class="seatid">' + esc(r.seat) + (risk ? ' · 需关注' : '') + '</span></div>' +
    '<div class="score" style="color:' + color + '">' + (r.present ? r.score.toFixed(1) : '--') + '</div>' +
    chip +
    '<div class="row"><span>专注占比 ' + Math.round((r.focus_ratio || 0) * 100) + '%</span>' +
    '<span>分心 ' + Math.round(r.distracted_s || 0) + 's</span></div>' +
    sparkSvg(r.hist) + '</div>';
}

function render(b){
  const rows = b.rows || [];
  const dist = b.distribution || {};
  document.getElementById('kPresent').textContent = (b.present_count || 0) + ' / ' + (b.seats || 0);
  document.getElementById('kAvg').textContent = b.class_avg == null ? '--' : b.class_avg.toFixed(1);
  document.getElementById('kFocus').textContent = b.focus_ratio == null
    ? '--' : Math.round(b.focus_ratio * 100) + '%';
  document.getElementById('kRisk').textContent = (b.at_risk || []).length +
    ((b.at_risk || []).length ? '（' + b.at_risk.join('、') + '）' : '');
  const att = b.attendance || {};
  document.getElementById('kArrived').textContent = att.of
    ? att.arrived + ' / ' + att.of : '--';

  // 班级均分时间线（每 2s 采样，保留近 240 个样本 ≈ 8 分钟）
  if (b.active && b.class_avg != null) {
    const nowS = Date.now() / 1000;
    if (!classStart) {
      const firsts = rows.map(r => r.first_seen).filter(v => v != null);
      classStart = firsts.length ? Math.min(...firsts) : nowS;
    }
    if (!avgHist.length || nowS - avgHist[avgHist.length - 1].t >= 2) {
      avgHist.push({t: nowS, v: b.class_avg});
      if (avgHist.length > 240) avgHist.shift();
    }
    drawTimeline();
    document.getElementById('kDur').textContent = fmtPS(nowS - classStart);
  } else if (!b.active && classStart && avgHist.length) {
    document.getElementById('kDur').textContent = fmtPS(avgHist[avgHist.length - 1].t - classStart);
  }
  renderRisk(rows);

  const total = Object.values(dist).reduce((a, x) => a + x, 0) || 1;
  document.getElementById('distbar').innerHTML = Object.keys(LABELS).map(k =>
    dist[k] ? '<i style="width:' + (dist[k] / total * 100) + '%;background:' + COLORS[k] + '"></i>' : ''
  ).join('');
  document.getElementById('legend').innerHTML = Object.keys(LABELS).map(k =>
    '<span><b style="color:' + COLORS[k] + '">■</b> ' + LABELS[k] + ' ' + (dist[k] || 0) + '</span>'
  ).join('');

  // 座位布局视图：讲台在上方，每排 3 席（S1~S3 最前排），与教室方位一致
  const perRow = 3;
  let seatHtml = '<div class="podium">讲 台</div>';
  for (let i = 0; i < rows.length; i += perRow) {
    seatHtml += '<div class="seat-row"><span class="row-tag">第 ' + (i / perRow + 1) + ' 排</span>' +
      rows.slice(i, i + perRow).map(seatCard).join('') + '</div>';
  }
  document.getElementById('grid').innerHTML = rows.length
    ? seatHtml
    : '<div class="empty">暂无学生数据。</div>';

  const cameN = rows.filter(r => r.first_seen != null).length;
  document.getElementById('sumLine').textContent = rows.length
    ? '课堂小结：到课 ' + cameN + ' / ' + rows.length +
      ' · 班级平均 ' + (b.class_avg == null ? '--' : b.class_avg.toFixed(1)) + ' 分' +
      ' · 专注率 ' + (b.focus_ratio == null ? '--' : Math.round(b.focus_ratio * 100) + '%') +
      ' · 需关注 ' + (b.at_risk || []).length + ' 人'
    : '';

  // 考勤签到表
  document.getElementById('attSummary').textContent = att.of
    ? '到课 ' + att.arrived + ' / ' + att.of + '（' + Math.round((att.ratio || 0) * 100) + '%）' : '—';
  document.getElementById('attRows').innerHTML = rows.length
    ? rows.map(r => {
        const came = r.first_seen != null;
        const t = came ? new Date(r.first_seen * 1000).toTimeString().slice(0, 8) : '—';
        const ps = came ? fmtPS(r.present_s) : '—';
        const stCls = came ? (r.present ? 'on' : '') : 'off';
        return '<tr><td>' + esc(r.seat) + '</td><td>' + esc(r.name) + '</td>' +
          '<td class="' + stCls + '">' + t + '</td><td>' + ps + '</td>' +
          '<td>' + Math.round((r.focus_ratio || 0) * 100) + '%</td>' +
          '<td class="' + stCls + '">' + (came ? esc(r.state_label) : '未到课') + '</td></tr>';
      }).join('')
    : '<tr><td colspan="6" class="empty">暂无数据</td></tr>';

  document.getElementById('status').textContent = b.active
    ? '进行中 · ' + (b.mode === 'demo' ? '演示模式（6 人教室模拟）' : '摄像头模式') + ' · 已更新 ' +
      new Date((b.updated || 0) * 1000).toLocaleTimeString()
    : '已结束（显示最后一次统计）';
}

function fmtPS(s){
  s = Math.max(0, Math.round(s || 0));
  if (s < 60) return s + ' 秒';
  return Math.floor(s / 60) + ' 分 ' + (s % 60) + ' 秒';
}

async function refresh(){
  try{
    const b = await (await fetch('/api/classroom/board')).json();
    lastBoard = b;
    render(b);
  }catch(e){}
}

async function startClass(){
  const seats = parseInt(document.getElementById('seats').value || '6', 10);
  await fetch('/api/classroom/start', {method:'POST',
    headers:{'Content-Type':'application/json'}, body: JSON.stringify({seats: seats})});
  classStart = Date.now() / 1000;
  avgHist = [];
  prevRiskySet = new Set();
  riskEvents = [];
  if(timer) clearInterval(timer);
  timer = setInterval(refresh, 1500);
  refresh();
}

async function stopClass(){
  await fetch('/api/classroom/stop', {method:'POST'});
  if(timer){ clearInterval(timer); timer = null; }
  refresh();
}

refresh();
</script>
</div></body></html>"""


def _screen_html():
    """数据大屏：投影场景的极简实时视图（WebSocket 驱动）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 数据大屏</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#070d18;color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     min-height:100vh;display:flex;flex-direction:column;overflow-x:hidden}
.top{display:flex;justify-content:flex-end;gap:18px;align-items:center;padding:12px 34px;
     border-bottom:1px solid #14203a;color:var(--muted);font-size:14px}
.datebox{margin-right:auto;color:#7dd3fc;font-weight:600}
.motto{color:var(--muted);font-size:13.5px;transition:opacity .6s}
.main{flex:1;display:grid;grid-template-columns:1.1fr 1fr 1fr;gap:18px;padding:22px 34px}
.main2{display:grid;grid-template-columns:1fr 1fr;gap:18px;padding:0 34px 22px}
@media(max-width:1100px){.main,.main2{grid-template-columns:1fr}}
.panel{background:#0c1626;border:1px solid #16233c;border-radius:20px;padding:22px 26px;
       display:flex;flex-direction:column;justify-content:center;gap:14px;
       transition:border-color .6s, box-shadow .6s, transform .6s}
.panel.spot{border-color:#2dd4bf88;box-shadow:0 0 30px #22d3ee22;transform:scale(1.012)}
#banner{position:fixed;top:0;left:50%;transform:translateX(-50%) translateY(-120%);
        z-index:50;display:flex;align-items:center;gap:12px;max-width:86vw;
        background:linear-gradient(135deg,#7f1d1d,#b91c1c);color:#fecaca;
        border:1px solid #ef4444;border-radius:0 0 16px 16px;padding:12px 26px;
        font-size:17px;font-weight:700;box-shadow:0 10px 40px #ef444455;
        transition:transform .45s ease}
#banner.show{transform:translateX(-50%) translateY(0)}
#banner.warn{background:linear-gradient(135deg,#78350f,#b45309);border-color:#f59e0b;color:#fde68a}
.big{display:flex;align-items:center;gap:30px;justify-content:center}
.ring{position:relative;width:250px;height:250px}
.ring svg{transform:rotate(-90deg)}
.ring .val{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
     justify-content:center}
.ring .num{font-size:64px;font-weight:800;line-height:1}
.ring .lab{color:var(--muted);font-size:14px;margin-top:8px}
.statebox{text-align:left}
.statebox .st{font-size:44px;font-weight:800;line-height:1.2}
.statebox .sub{color:var(--muted);font-size:14px;margin-top:8px;line-height:1.9}
.kpirow{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.kpi{background:#0a1220;border:1px solid #14203a;border-radius:14px;padding:12px 16px}
.kpi .v{font-size:26px;font-weight:700;color:var(--accent-2)}
.kpi .l{color:var(--muted);font-size:12.5px;margin-top:2px}
.panel h2{font-size:14px;margin:0;color:var(--muted);font-weight:500;letter-spacing:1px}
#events{display:flex;flex-direction:column;gap:8px;font-size:14px}
#events .ev{background:#0a1220;border-left:3px solid #22d3ee;border-radius:8px;
            padding:8px 12px;line-height:1.5}
#events .ev.warn{border-color:#f59e0b}
#events .ev.alert{border-color:#ef4444}
#events .ev.ok{border-color:#22c55e}
#events .ev .t{color:var(--dim);font-size:12px;margin-right:8px}
#week{display:flex;align-items:flex-end;gap:10px;height:150px}
#week .d{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;height:100%;
         justify-content:flex-end}
#week .bar{width:100%;border-radius:6px 6px 2px 2px;background:#164e63;min-height:4px}
#week .lb{color:var(--muted);font-size:11.5px}
#clock{font-size:15px;color:#7dd3fc}
.conn{width:9px;height:9px;border-radius:50%;background:#ef4444;display:inline-block;margin-right:6px}
.conn.on{background:#22c55e}
</style></head><body>""" + pages.topbar("screen") + """
<div id="banner"><span id="bannerIcon">⚠</span><span id="bannerText"></span></div>
<div class="top">
  <span class="datebox" id="dateBox">--</span>
  <span class="motto" id="motto"></span>
  <span><i class="conn" id="dot"></i><span id="connText">连接中…</span></span>
  <span id="clock">--:--:--</span>
  <button onclick="toggleSpot()" id="spotBtn"
    style="background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:8px;
    padding:6px 12px;cursor:pointer;font-size:13px">轮播聚焦</button>
  <button onclick="document.documentElement.requestFullscreen&&document.documentElement.requestFullscreen()"
    style="background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:8px;
    padding:6px 12px;cursor:pointer;font-size:13px">全屏</button>
</div>

<div class="main">
  <section class="panel">
    <div class="big">
      <div class="ring">
        <svg viewBox="0 0 250 250" width="250" height="250">
          <circle cx="125" cy="125" r="108" fill="none" stroke="#16233c" stroke-width="16"/>
          <circle id="ringFg" cx="125" cy="125" r="108" fill="none" stroke="#22d3ee"
            stroke-width="16" stroke-linecap="round" stroke-dasharray="678.6"
            stroke-dashoffset="678.6"/>
        </svg>
        <div class="val"><div class="num" id="score">--</div><div class="lab">注意力分数</div></div>
      </div>
      <div class="statebox">
        <div class="st" id="stateLabel">待机</div>
        <div class="sub" id="subInfo">等待会话开始…</div>
        <div class="sub" id="sessionInfo"></div>
        <div id="goalWrap" style="display:none;margin-top:8px;width:220px">
          <div style="height:8px;background:#14203a;border-radius:4px;overflow:hidden">
            <i id="goalBar" style="display:block;height:100%;width:0;border-radius:4px;
               background:linear-gradient(90deg,#22d3ee,#2dd4bf)"></i>
          </div>
          <div class="sub" id="goalTxt" style="margin-top:5px"></div>
        </div>
      </div>
    </div>
  </section>

  <section class="panel">
    <h2>关键指标</h2>
    <div class="kpirow">
      <div class="kpi"><div class="v" id="kStudy">--</div><div class="l">专注时长</div></div>
      <div class="kpi"><div class="v" id="kStreak">--</div><div class="l">连续专注</div></div>
      <div class="kpi"><div class="v" id="kRisk">--</div><div class="l">30s 分心风险</div></div>
      <div class="kpi"><div class="v" id="kExpr">--</div><div class="l">表情状态</div></div>
      <div class="kpi"><div class="v" id="kPom">--</div><div class="l">番茄钟</div></div>
      <div class="kpi"><div class="v" id="kGoal">--</div><div class="l">目标进度</div></div>
    </div>
    <h2>七维能力（实时雷达）</h2>
    <canvas id="radarC" height="150" style="width:100%;height:150px"></canvas>
    <h2>实时事件</h2>
    <div id="events"><div class="ev">等待事件…</div></div>
  </section>

  <section class="panel">
    <h2>近 7 天注意力</h2>
    <div id="week"></div>
    <div class="kpirow" style="margin-top:6px">
      <div class="kpi"><div class="v" id="kTodayFocus">--</div><div class="l">今日专注</div></div>
      <div class="kpi"><div class="v" id="kTodaySess">--</div><div class="l">今日会话</div></div>
      <div class="kpi"><div class="v" id="wAvg">--</div><div class="l">7 日均分</div></div>
      <div class="kpi"><div class="v" id="wFocus">--</div><div class="l">7 日专注(分钟)</div></div>
      <div class="kpi"><div class="v" id="wHour">--</div><div class="l">黄金时段</div></div>
      <div class="kpi"><div class="v" id="wTotal">--</div><div class="l">累计专注(小时)</div></div>
    </div>
  </section>
</div>

<div class="main2">
  <section class="panel">
    <h2>成就徽章 <span id="achTitle" style="color:var(--accent-2)"></span></h2>
    <div id="achRow" style="display:flex;flex-wrap:wrap;gap:8px"><span style="color:var(--dim);font-size:13px">加载中…</span></div>
  </section>
  <section class="panel" id="groupPanel" style="display:none">
    <h2>学习小组排行 <span style="color:var(--dim);font-size:12px">仅同步数值、无画面</span></h2>
    <div id="groupBoard" style="font-size:14px"></div>
  </section>
</div>

<script src="/static/js/charts.js"></script>
<script>
const RING = 678.6;
const STATE_COLORS = {focused:'#22c55e', normal:'#38bdf8', distracted:'#f59e0b',
                      fatigued:'#a78bfa', away:'var(--dim)'};
const STATE_LABELS = {focused:'专注', normal:'一般', distracted:'分心',
                      fatigued:'疲劳', away:'离开'};
const radar = new HMCharts.RadarChart(document.getElementById('radarC'));
function fmtDur(s){ s = Math.max(0, Math.round(s||0));
  const m = Math.floor(s/60), sec = s%60;
  if (m >= 60) return Math.floor(m/60) + 'h' + String(m%60).padStart(2,'0') + 'm';
  return m + ':' + String(sec).padStart(2,'0'); }
function setConn(on, text){
  document.getElementById('dot').className = 'conn' + (on ? ' on' : '');
  document.getElementById('connText').textContent = text;
}
setInterval(() => {
  document.getElementById('clock').textContent = new Date().toLocaleTimeString();
}, 500);

// 顶部日期 + 学习格言轮播（投影场景更有氛围）
const MOTTOS = [
  '专注是这个时代最稀缺的能力',
  '每一次不分心，都是在为未来的自己加分',
  '保持节奏，胜过偶尔的爆发',
  '今天的专注时长，就是明天的底气',
  '把手机放远一点，把梦想拉近一点',
  '学习不难，难的是开始——你已经开始了',
  '复利不止在钱上，也在每一天的专注里',
];
let mottoIdx = 0;
function tickDate(){
  const d = new Date();
  const wd = ['周日','周一','周二','周三','周四','周五','周六'][d.getDay()];
  document.getElementById('dateBox').textContent =
    d.getFullYear() + ' 年 ' + (d.getMonth() + 1) + ' 月 ' + d.getDate() + ' 日 · ' + wd;
}
function tickMotto(){
  const el = document.getElementById('motto');
  el.style.opacity = '0';
  setTimeout(() => {
    mottoIdx = (mottoIdx + 1) % MOTTOS.length;
    el.textContent = '「 ' + MOTTOS[mottoIdx] + ' 」';
    el.style.opacity = '1';
  }, 600);
}
tickDate(); tickMotto();
setInterval(tickDate, 30000);
setInterval(tickMotto, 30000);

function renderMetrics(m){
  const score = Math.round(m.score || 0);
  document.getElementById('score').textContent = m.session_active ? score : '--';
  const color = STATE_COLORS[m.state] || '#22d3ee';
  const ring = document.getElementById('ringFg');
  ring.style.stroke = color;
  ring.style.strokeDashoffset = String(RING * (1 - Math.max(0, Math.min(100, score)) / 100));
  document.getElementById('stateLabel').textContent = m.session_active
    ? (m.state_label || STATE_LABELS[m.state] || m.state) : '待机';
  document.getElementById('stateLabel').style.color = m.session_active ? color : 'var(--muted)';
  document.getElementById('subInfo').textContent = m.session_active
    ? ('已学习 ' + fmtDur(m.t) + ' · 采样 ' + (m.records || 0) + ' 条')
    : '等待会话开始…';
  const g = m.goal || {};
  document.getElementById('sessionInfo').textContent = g.target_s
    ? ('目标 ' + Math.round(g.target_s/60) + ' 分钟 · 已完成 ' + Math.round((g.progress||0)*100) + '%')
    : '';
  const goalWrap = document.getElementById('goalWrap');
  if (g.target_s) {
    goalWrap.style.display = '';
    document.getElementById('goalBar').style.width =
      Math.round(Math.max(0, Math.min(1, g.progress || 0)) * 100) + '%';
    document.getElementById('goalBar').style.background = g.reached
      ? '#22c55e' : 'linear-gradient(90deg,#22d3ee,#2dd4bf)';
    document.getElementById('goalTxt').textContent = g.reached
      ? '学习目标已达成 ✓' : '已完成 ' + Math.round((g.study_time||0)/60) + ' / ' + Math.round(g.target_s/60) + ' 分钟';
  } else {
    goalWrap.style.display = 'none';
  }
  radar.set(m.components || {});
  radar.draw();
  document.getElementById('kStudy').textContent = fmtDur(m.study_time || m.t || 0);
  document.getElementById('kStreak').textContent = fmtDur(m.focus_streak || 0);
  const f = m.forecast || {};
  document.getElementById('kRisk').textContent = f.risk != null
    ? Math.round(f.risk * 100) + '%' : '--';
  const e = m.expression || {};
  document.getElementById('kExpr').textContent = e.label_cn || '--';
  const p = m.pomodoro || {};
  document.getElementById('kPom').textContent = p.active
    ? (p.phase === 'break' ? '休息中' : '专注中') + ' ' + Math.floor(p.remaining/60) + 'm'
    : (p.done ? p.done + ' 个' : '--');
  document.getElementById('kGoal').textContent = g.target_s
    ? Math.round((g.progress || 0) * 100) + '%' : '--';
}

function addEvent(ev){
  const box = document.getElementById('events');
  if (box.firstChild && box.firstChild.textContent === '等待事件…') box.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'ev ' + (ev.level || 'info');
  const t = Math.floor((ev.t || 0) / 60);
  div.innerHTML = '<span class="t">' + (t > 0 ? t + 'm' : Math.round(ev.t || 0) + 's') + '</span>' +
    String(ev.msg || '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 6) box.removeChild(box.lastChild);
}

async function loadWeek(){
  try{
    const data = await (await fetch('/api/analytics/overview?days=7')).json();
    const daily = data.daily || [];
    const max = Math.max(100, ...daily.map(d => d.avg_score || 0));
    document.getElementById('week').innerHTML = daily.map(d => {
      const v = d.avg_score;
      const hpx = v == null ? 4 : Math.max(8, v / max * 130);
      const color = v == null ? '#164e63' : (v >= 80 ? '#22c55e' : v >= 65 ? '#22d3ee' :
                    v >= 50 ? '#f59e0b' : '#ef4444');
      return '<div class="d" title="' + d.label + ' · ' + (v == null ? '无数据' : v + ' 分') + '">' +
        '<div class="bar" style="height:' + hpx + 'px;background:' + color + '"></div>' +
        '<div class="lb">' + d.label.slice(3) + '</div></div>';
    }).join('');
    const t = data.totals || {};
    const today = data.today || {};
    document.getElementById('kTodayFocus').textContent =
      today.focus_minutes != null ? fmtDur((today.focus_minutes || 0) * 60) : '--';
    document.getElementById('kTodaySess').textContent =
      today.sessions != null ? today.sessions + ' 个' : '--';
    document.getElementById('wAvg').textContent = t.avg_score == null ? '--' : t.avg_score;
    document.getElementById('wFocus').textContent = t.focus_minutes == null ? '--' : t.focus_minutes;
    const bh = t.best_hour;
    document.getElementById('wHour').textContent =
      bh != null ? (String(bh).padStart(2, '0') + ':00-' + String(bh + 1).padStart(2, '0') + ':00') : '--';
    document.getElementById('wTotal').textContent =
      t.focus_minutes != null ? ((t.focus_minutes / 60).toFixed(1)) : '--';
  }catch(e){}
}
loadWeek(); setInterval(loadWeek, 60000);

async function loadBadges(){
  try{
    const a = await (await fetch('/api/achievements')).json();
    document.getElementById('achTitle').textContent =
      '已解锁 ' + (a.earned || 0) + ' / ' + (a.total || 0);
    const badges = (a.badges || []);
    // 已解锁在前，其余展示进度前 6 个
    badges.sort((x, y) => (y.earned - x.earned) || (y.progress - x.progress));
    document.getElementById('achRow').innerHTML = badges.slice(0, 10).map(b => {
      const pct = Math.round((b.progress || 0) * 100);
      const col = b.earned ? '#2dd4bf' : 'var(--dim)';
      return '<div style="min-width:150px;background:#0a1220;border:1px solid ' +
        (b.earned ? '#2dd4bf55' : '#14203a') + ';border-radius:12px;padding:9px 12px">' +
        '<div style="font-size:13.5px;font-weight:700;color:' + (b.earned ? '#2dd4bf' : 'var(--text)') + '">' +
        (b.earned ? '★ ' : '') + String(b.name).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</div>' +
        '<div style="height:5px;background:#14203a;border-radius:3px;margin-top:6px;overflow:hidden">' +
        '<i style="display:block;height:100%;width:' + pct + '%;background:linear-gradient(90deg,#22d3ee,#2dd4bf)"></i></div>' +
        '<div style="font-size:11px;color:var(--dim);margin-top:4px">' + b.value + ' / ' + b.target + ' ' + b.unit + '</div></div>';
    }).join('');
  }catch(e){}
}
loadBadges(); setInterval(loadBadges, 60000);

async function loadGroup(){
  try{
    const b = await (await fetch('/api/group/board')).json();
    const board = b.board || b;
    const members = (board && board.members) || [];
    const panel = document.getElementById('groupPanel');
    if (!members.length){ panel.style.display = 'none'; return; }
    panel.style.display = '';
    document.getElementById('groupBoard').innerHTML =
      '<div style="color:var(--dim);font-size:12.5px;margin-bottom:8px">小组码 ' +
      String(board.code || '--') + ' · 在线 ' + members.filter(m => m.online).length + '/' + members.length + '</div>' +
      members.slice(0, 5).map(m => {
        const col = m.online ? '#22c55e' : 'var(--dim)';
        return '<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px dashed #14203a">' +
          '<span>№' + m.rank + ' ' + String(m.name).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</span>' +
          '<span style="color:' + col + '">' + (Number(m.score) || 0).toFixed(1) + ' 分</span></div>';
      }).join('');
  }catch(e){ /* 未加入小组时静默隐藏 */ }
}
loadGroup(); setInterval(loadGroup, 10000);

// ---- 轮播聚焦：每 12 秒轮流放大高亮一个面板（演示/展台场景）----
let spotOn = false, spotIdx = -1, spotTimer = null;
function spotPanels(){ return [...document.querySelectorAll('.main .panel, .main2 .panel')]; }
function toggleSpot(){
  spotOn = !spotOn;
  document.getElementById('spotBtn').style.borderColor = spotOn ? '#2dd4bf' : 'var(--line)';
  document.getElementById('spotBtn').style.color = spotOn ? '#2dd4bf' : 'var(--text)';
  if (spotOn) {
    spotTimer = setInterval(() => {
      const ps = spotPanels();
      ps.forEach(p => p.classList.remove('spot'));
      spotIdx = (spotIdx + 1) % ps.length;
      ps[spotIdx].classList.add('spot');
    }, 12000);
    // 立刻聚焦第一块
    const ps = spotPanels();
    ps.forEach(p => p.classList.remove('spot'));
    spotIdx = 0; ps[0].classList.add('spot');
  } else {
    clearInterval(spotTimer);
    spotPanels().forEach(p => p.classList.remove('spot'));
  }
}

// ---- 预警大横幅：alert/warn 级事件自动弹出 8 秒 ----
let bannerTimer = null;
function showBanner(msg, warn){
  const b = document.getElementById('banner');
  document.getElementById('bannerText').textContent = msg;
  b.className = warn ? 'warn' : '';
  b.classList.add('show');
  clearTimeout(bannerTimer);
  bannerTimer = setTimeout(() => b.classList.remove('show'), 8000);
}

(function connect(){
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.onopen = () => setConn(true, '实时连接');
  ws.onclose = () => { setConn(false, '重连中…'); setTimeout(connect, 2000); };
  ws.onerror = () => { try{ ws.close(); }catch(e){} };
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === 'hello') return;
    if (msg.type === 'metrics') renderMetrics(msg);
    else if (msg.type === 'event') {
      addEvent(msg);
      if (msg.level === 'alert' || msg.level === 'warn') {
        showBanner(msg.msg || '学习状态预警', msg.level === 'warn');
      }
    }
  };
})();
</script>
</body></html>"""


def _embed_html():
    """iframe 嵌入示例：模拟网课播放器，分心自动暂停 / 疲劳自动降速。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 嵌入示例（网课平台）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     padding:0}
.page{max-width:1080px;margin:0 auto;padding:26px 20px 0}
h1{font-size:22px;margin:0 0 4px}
.meta{color:var(--muted);font-size:13px;line-height:1.8}
a{color:#22d3ee;text-decoration:none}
.layout{display:grid;grid-template-columns:1fr 340px;gap:16px;margin-top:18px}
@media(max-width:860px){.layout{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;overflow:hidden}
.screen{height:330px;border-radius:12px;position:relative;overflow:hidden;
        background:linear-gradient(135deg,#123 0%,#1a2a4a 45%,#0c2233 100%)}
.screen::before{content:"";position:absolute;inset:0;
        background:radial-gradient(circle at 30% 20%,#2dd4bf22,transparent 55%);}
.play{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
      justify-content:center;gap:14px;color:var(--text)}
.play .circle{width:74px;height:74px;border-radius:50%;background:#0ea5b7;display:flex;
      align-items:center;justify-content:center;font-size:30px;color:#fff;cursor:pointer;
      box-shadow:0 8px 30px #0ea5b755}
.title{font-size:17px;font-weight:600}
.desc{font-size:12.5px;color:var(--muted)}
.bar{position:absolute;left:0;right:0;bottom:0;height:6px;background:#ffffff18}
.bar i{display:block;height:100%;width:0;background:#2dd4bf;transition:width .9s linear}
.overlay{position:absolute;inset:0;display:none;flex-direction:column;align-items:center;
         justify-content:center;gap:10px;background:var(--bg)cc;backdrop-filter:blur(3px);z-index:2}
.overlay .big{font-size:22px;font-weight:700}
.overlay .sm{font-size:13px;color:var(--text)}
.speed{position:absolute;top:12px;right:12px;background:var(--bg)aa;border:1px solid #fbbf2455;
       color:#fbbf24;border-radius:999px;padding:3px 10px;font-size:12px;display:none}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
button{background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:10px;
       padding:9px 14px;font-size:13px;cursor:pointer}
button:hover{border-color:#22d3ee;color:#22d3ee}
button.primary{background:#0ea5b7;border-color:#0ea5b7;color:#fff}
button.primary:hover{background:#22d3ee;color:#062a33}
input{background:var(--card-2);border:1px solid var(--line);color:var(--text);border-radius:10px;
      padding:9px 12px;font-size:13px;outline:none;flex:1;min-width:160px}
input:focus{border-color:#22d3ee}
.marks{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.marks span{font-size:12px;color:#fbbf24;border:1px solid #fbbf2455;border-radius:999px;
            padding:2px 10px}
.sparklive{position:absolute;left:0;right:0;bottom:6px;height:34px;opacity:.85;pointer-events:none}
.logbox{max-height:230px;overflow-y:auto;font-size:12.5px;line-height:1.9}
.logbox .lg{display:flex;gap:8px;padding:5px 8px;border-bottom:1px dashed var(--line)}
.logbox .lg .t{color:var(--dim);flex:none;font-family:var(--mono)}
.logbox .lg.act{color:#fbbf24}
.logbox .lg.rec{color:#86efac}
.codebox{position:relative;background:var(--bg);border:1px solid var(--line);border-radius:10px;
         padding:12px 12px 8px;margin-top:10px}
.codebox pre{margin:0;white-space:pre-wrap;word-break:break-all;font-size:12px;line-height:1.8;
             font-family:var(--mono),monospace;color:#a5f3fc}
.codebox .copy{position:absolute;top:8px;right:8px;background:var(--card-hover);border:1px solid var(--line);
               color:var(--muted);border-radius:8px;padding:3px 10px;font-size:11.5px;cursor:pointer}
.codebox .copy:hover{color:#22d3ee;border-color:#22d3ee}
.kv{display:flex;justify-content:space-between;font-size:13px;color:var(--muted);
    padding:7px 0;border-bottom:1px dashed var(--line)}
.kv b{color:var(--text)}
.note{background:var(--card-2);border-left:3px solid #22d3ee;border-radius:10px;padding:10px 14px;
      font-size:12.5px;color:var(--text);line-height:1.9;margin-top:14px}
code{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:1px 6px;font-size:12px}
</style></head><body>""" + pages.topbar("embed") + """<div class="page">
<h1>iframe 嵌入示例 · 第三方网课平台</h1>
<p class="meta">慧眸认知提供 <code>/widget</code> 状态卡片，任何网课站点一行 iframe 即可接入；
再通过 <code>/api/live</code> 实现「分心自动暂停、疲劳自动降速」的主动干预闭环。</p>

<div class="layout">
  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">模拟网课播放器</h2>
    <div class="screen">
      <div class="play" id="playLayer">
        <div class="circle" id="playBtn">▶</div>
        <div class="title">第 3 讲 · 二次函数与图像</div>
        <div class="desc">数学 · 高一 · 32 分钟</div>
      </div>
      <div class="overlay" id="overlay">
        <div class="big" id="ovTitle">已自动暂停</div>
        <div class="sm" id="ovSub">检测到注意力下降，已暂停播放</div>
      </div>
      <div class="speed" id="speedTag">已降速 0.75x</div>
      <svg class="sparklive" id="liveSpark" preserveAspectRatio="none" viewBox="0 0 300 34"></svg>
      <div class="bar"><i id="progress"></i></div>
    </div>
    <div class="controls">
      <button class="primary" onclick="togglePlay()" id="toggleBtn">暂停</button>
      <button onclick="trigger('distracted')">模拟分心（1）</button>
      <button onclick="trigger('fatigued')">模拟疲劳（2）</button>
      <button onclick="trigger('extra_face')">他人干扰（3）</button>
      <button onclick="trigger('away')">模拟离开</button>
      <button onclick="trigger('focused')">恢复正常</button>
    </div>
    <div class="controls" style="margin-top:8px">
      <input id="chInput" placeholder="章节标题（如：例 3 · 顶点式）">
      <button onclick="markChapter()">打点本章</button>
      <button onclick="exportChapters()">导出章节 CSV</button>
    </div>
    <div class="marks" id="marks"></div>
    <div class="desc" id="markTip" style="margin-top:6px">打点后，学习报告「课程低谷定位」会自动把注意力低谷对齐到课程内容。</div>
    <div class="note">演示：按 <b>1 / 2 / 3 / 4</b> 触发分心/疲劳/干扰/离开，<b>0</b> 恢复正常。播放器监听到状态变化后自动暂停或降速；
    主动干预 + 番茄钟 + 分心预测，形成「感知 → 决策 → 干预」闭环。</div>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">嵌入的状态卡片（/widget）</h2>
    <iframe src="/widget" title="慧眸认知状态卡片"
      style="width:100%;height:130px;border:0;border-radius:12px;background:transparent"></iframe>
    <div style="margin-top:12px">
      <div class="kv"><span>会话状态</span><b id="kActive">--</b></div>
      <div class="kv"><span>注意力分数</span><b id="kScore">--</b></div>
      <div class="kv"><span>当前状态</span><b id="kState">--</b></div>
      <div class="kv"><span>30s 分心风险</span><b id="kRisk">--</b></div>
      <div class="kv"><span>表情</span><b id="kExpr">--</b></div>
      <div class="kv"><span>widget postMessage 桥</span><b id="kBridge">未收到</b></div>
    </div>
    <div class="note">嵌入代码：<br><code>&lt;iframe src="http://你的IP:8012/widget"&gt;&lt;/iframe&gt;</code></div>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">接入代码（两步接入任何网课平台）</h2>
    <p class="meta" style="margin:0">① 一行 iframe 嵌入状态卡片：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codeIframe">&lt;iframe src="http://你的IP:8012/widget" style="width:360px;height:120px;border:0"&gt;&lt;/iframe&gt;</pre></div>
    <p class="meta" style="margin:12px 0 0">② 轮询 <code>/api/live</code> 实现主动干预（分心暂停 / 疲劳降速）：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codePoll">setInterval(async () => {
  const s = (await (await fetch('/api/live')).json()).session || {};
  if (s.state === 'distracted') player.pause();   // 分心 → 暂停
  if (s.state === 'fatigued')   player.rate(0.75); // 疲劳 → 降速
}, 1500);</pre></div>
    <p class="meta" style="margin:12px 0 0">也可用 WebSocket <code>/ws</code> 推送（10Hz，无需轮询），
    或监听 <code>postMessage</code>（跨域 iframe 友好，状态卡片每 2 秒向父页面推送）：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codeMsg">window.addEventListener('message', e => {
  if (e.data && e.data.type === 'huimou:state') {
    console.log('专注分', e.data.score, '状态', e.data.state_label,
                '风险', e.data.risk, '学习中', e.data.active);
  }
});</pre></div>
    <p class="meta" style="margin:12px 0 0">打点接口 <code>POST /api/session/chapter</code> 可把课程章节与注意力曲线对齐。</p>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">干预事件日志 <span class="pill" id="logCount">0</span>
      <button style="float:right" onclick="document.getElementById('logBox').innerHTML=''">清空</button></h2>
    <div class="logbox" id="logBox"><div class="lg"><span class="t">--:--:--</span>等待状态变化…（模拟触发 1/2/3/4/0 可看到播放器的自动干预）</div></div>
  </section>
</div>

<script>
let playing = true, progress = 0, autoPaused = false, speed = 1, wasState = '';
const overlay = document.getElementById('overlay');
const speedTag = document.getElementById('speedTag');
const progressEl = document.getElementById('progress');
const toggleBtn = document.getElementById('toggleBtn');
const playLayer = document.getElementById('playLayer');

// ---- 干预事件日志（给集成方看播放器收到什么、何时干预）----
let logN = 0;
function logLine(text, cls){
  const box = document.getElementById('logBox');
  if (box.firstChild && box.firstChild.textContent.indexOf('等待状态变化') >= 0) box.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'lg' + (cls ? ' ' + cls : '');
  div.innerHTML = '<span class="t">' + new Date().toTimeString().slice(0, 8) + '</span><span>' +
    String(text).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</span>';
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 30) box.removeChild(box.lastChild);
  document.getElementById('logCount').textContent = ++logN;
}

// ---- 播放器底部实时注意力曲线 ----
const sparkData = [];
function drawSpark(){
  const svg = document.getElementById('liveSpark');
  if (sparkData.length < 2){ svg.innerHTML = ''; return; }
  const n = sparkData.length;
  const pts = sparkData.map((v, i) =>
    (300 * i / (n - 1)).toFixed(1) + ',' + (32 - Math.max(0, Math.min(100, v)) / 100 * 30).toFixed(1));
  svg.innerHTML = '<polygon points="0,34 ' + pts.join(' ') + ' 300,34" fill="rgba(45,212,191,.18)"/>' +
    '<polyline points="' + pts.join(' ') + '" fill="none" stroke="#2dd4bf" stroke-width="1.6"/>';
}

function copyCode(btn){
  const pre = btn.parentElement.querySelector('pre');
  const txt = pre.textContent;
  const done = () => { btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(done).catch(() => {});
  } else {
    const ta = document.createElement('textarea');
    ta.value = txt; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); done(); } catch (e) {}
    ta.remove();
  }
}

function setPlaying(v){
  playing = v;
  toggleBtn.textContent = v ? '暂停' : '播放';
  playLayer.querySelector('.circle').textContent = v ? '❚❚' : '▶';
  if(v){ overlay.style.display = 'none'; autoPaused = false; }
}
function togglePlay(){ setPlaying(!playing); }

setInterval(() => {
  if (playing) {
    progress = (progress + 0.08 * speed) % 100;
    progressEl.style.width = progress + '%';
  }
}, 900);

async function trigger(kind){
  try{
    await fetch('/api/demo/trigger', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({kind})});
  }catch(e){}
}

async function poll(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session || {};
    const st = s.state || 'unknown';
    const f = s.forecast || {}, e = s.expression || {};
    document.getElementById('kActive').textContent = s.session_active ? '学习中' : '未开始';
    document.getElementById('kScore').textContent = Math.round(s.score||0) + ' 分';
    document.getElementById('kState').textContent = s.state_label || '--';
    document.getElementById('kRisk').textContent = f.risk!=null ? Math.round(f.risk*100)+'%' : '--';
    document.getElementById('kExpr').textContent = e.label_cn || '--';

    // 播放器底部实时注意力曲线（最近 60 个采样 ≈ 90 秒）
    if (s.session_active) {
      sparkData.push(s.score || 0);
      if (sparkData.length > 60) sparkData.shift();
      drawSpark();
    }

    if(st !== wasState && s.session_active){
      wasState = st;
      if(st === 'distracted' || st === 'away'){
        if(playing){ autoPaused = true; }
        setPlaying(false);
        overlay.style.display = 'flex';
        overlay.querySelector('.big').textContent = st === 'away' ? '已自动暂停（暂时离开）' : '已自动暂停';
        overlay.querySelector('.sm').textContent = st === 'away'
          ? '检测到暂时离开，暂停播放等待回来'
          : '检测到注意力下降，已暂停播放并提醒';
        speedTag.style.display = 'none'; speed = 1;
        logLine(st === 'away'
          ? '状态 → 暂时离开：player.pause()（回来后自动恢复）'
          : '状态 → 分心：player.pause() 并提醒学生', 'act');
      } else if(st === 'fatigued'){
        speed = 0.75;
        speedTag.style.display = 'block';
        speedTag.textContent = '已降速 0.75x';
        if(!playing) setPlaying(true);
        logLine('状态 → 疲劳：player.rate(0.75) 降速播放', 'act');
      } else if(st === 'focused'){
        const resumed = autoPaused;
        speed = 1; speedTag.style.display = 'none';
        if(resumed){ setPlaying(true); autoPaused = false; }
        logLine('状态 → 恢复专注：player.rate(1)' + (resumed ? '，恢复播放' : '，继续正常播放'), 'rec');
      } else {
        logLine('状态 → ' + (s.state_label || st), '');
      }
    }
  }catch(e){}
}
poll(); setInterval(poll, 1500);

document.addEventListener('keydown', ev => {
  const map = {'1':'distracted','2':'fatigued','3':'extra_face','4':'away','0':'focused'};
  if(map[ev.key]) trigger(map[ev.key]);
});

const COURSE_S = 32 * 60;
let chapters = [];
function fmtTs(s){ s = Math.max(0, Math.round(s)); return Math.floor(s/60) + ':' + String(s%60).padStart(2,'0'); }
function escHtml(s){ return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[m]); }
function renderMarks(){
  document.getElementById('marks').innerHTML = chapters.map((c, i) =>
    `<span>${i+1}. 会话 ${fmtTs(c.t)} 《${escHtml(c.title)}》 · 视频 ${fmtTs(c.course_pos || 0)}</span>`
  ).join('');
}
async function markChapter(){
  const inp = document.getElementById('chInput');
  const tip = document.getElementById('markTip');
  const title = inp.value.trim() || ('第 ' + (chapters.length + 1) + ' 课');
  const course_pos = Math.round(progress / 100 * COURSE_S);
  try{
    const r = await fetch('/api/session/chapter', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({title: title, course_pos: course_pos})});
    const d = await r.json();
    if(r.status !== 200){
      tip.textContent = '打点失败：' + (d.detail || '请先开始一次学习会话');
      return;
    }
    chapters.push({t: d.t, title: d.title, course_pos: d.course_pos});
    renderMarks();
    inp.value = '';
    tip.textContent = '已打点：' + d.title + '（会话 ' + fmtTs(d.t) + ' / 视频 ' + fmtTs(d.course_pos || 0) + '）';
  }catch(e){ tip.textContent = '无法连接本地服务（慧眸认知未启动？）'; }
}
document.getElementById('chInput').addEventListener('keydown', ev => {
  if(ev.key === 'Enter') markChapter();
});

function exportChapters(){
  if (!chapters.length){ alert('还没有章节打点，先打点本章。'); return; }
  const lines = ['序号,会话时间(秒),会话时间,视频时间(秒),视频时间,章节标题'];
  chapters.forEach((c, i) => {
    lines.push([i + 1, Math.round(c.t), fmtTs(c.t), Math.round(c.course_pos || 0),
      fmtTs(c.course_pos || 0), '"' + String(c.title).replace(/"/g, '""') + '"'].join(','));
  });
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '章节打点_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}

// postMessage 桥监听：widget 每 2 秒推一次状态（跨域 iframe 同样有效）
window.addEventListener('message', e => {
  const d = e.data;
  if (!d || d.type !== 'huimou:state') return;
  const el = document.getElementById('kBridge');
  el.textContent = '收到：' + d.score + ' 分 · ' + (d.state_label || d.state) +
    (d.risk != null ? ' · 风险 ' + Math.round(d.risk * 100) + '%' : '');
  logLine('postMessage 收到状态：' + d.score + ' 分 / ' + (d.state_label || d.state) +
    (d.risk != null ? ' / 风险 ' + Math.round(d.risk * 100) + '%' : ''), 'rec');
});
</script>
</div></body></html>"""


def _settings_html(settings, demo_mode=False, version=None):
    """设置页：运行时偏好（演示面板开关）。开关即时保存，无需提交按钮。"""
    ver = version or app_config.Config().version
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 设置</title>
<style>
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px 20px; margin-top:16px; }}
.card h2 {{ font-size:15.5px; margin:0 0 12px; }}
.row {{ display:flex; align-items:flex-start; justify-content:space-between; gap:18px; }}
.row .info {{ min-width:0; }}
.row .info b {{ font-size:14px; display:block; margin-bottom:5px; }}
.row .info p {{ margin:0; color:var(--muted); font-size:12.8px; line-height:1.85; }}
.switch {{ position:relative; flex:none; width:46px; height:26px; margin-top:2px; }}
.switch input {{ position:absolute; opacity:0; width:100%; height:100%; margin:0; cursor:pointer; z-index:2; }}
.switch i {{ position:absolute; inset:0; background:var(--card-2); border:1px solid var(--line);
  border-radius:999px; transition:background .18s, border-color .18s; }}
.switch i::after {{ content:""; position:absolute; top:2px; left:2px; width:20px; height:20px;
  border-radius:50%; background:#8b93a7; transition:transform .18s, background .18s; }}
.switch input:checked + i {{ background:rgba(45,212,191,.22); border-color:rgba(45,212,191,.55); }}
.switch input:checked + i::after {{ transform:translateX(20px); background:#2dd4bf; }}
.switch input:focus-visible + i {{ outline:2px solid #22d3ee66; outline-offset:2px; }}
.saved {{ color:var(--accent-2); font-size:12.5px; margin-left:10px; opacity:0; transition:opacity .25s; }}
.saved.show {{ opacity:1; }}
.chip {{ display:inline-block; padding:2px 10px; border-radius:999px; font-size:12px;
  border:1px solid var(--line); color:var(--muted); }}
.chip.on {{ color:var(--accent-2); border-color:rgba(45,212,191,.5); background:rgba(45,212,191,.1); }}
.hint {{ color:var(--muted); font-size:12.8px; line-height:1.9; }}
.kbd {{ background:var(--card-2); border:1px solid var(--line); border-radius:6px;
  padding:1px 7px; font-size:12px; font-family:var(--mono,monospace); }}
a {{ color:#22d3ee; text-decoration:none; }}
.links {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }}
.links a {{ background:var(--card-2); border:1px solid var(--line); border-radius:10px;
  padding:7px 14px; font-size:13px; color:var(--text); }}
.links a:hover {{ border-color:#22d3ee; color:#22d3ee; }}
</style></head><body>
{pages.topbar("settings")}
<div class="page">
<div class="page-head">
  <div><h1>设置</h1><p class="meta">界面与演示偏好 · 保存于本机 data/settings.json</p></div>
  <div class="actions"><span class="chip">版本 v{ver}</span>
  <span class="chip {'on' if demo_mode else ''}">当前数据源：{'演示模式' if demo_mode else '摄像头模式'}</span></div>
</div>

<section class="card">
  <h2>演示模式</h2>
  <div class="row">
    <div class="info">
      <b>在仪表盘显示答辩演示面板</b>
      <p>开启后，仪表盘右栏显示「答辩演示快捷键」面板（模拟分心 / 疲劳 / 他人干扰 / 离开 / 恢复），
      快捷键 <span class="kbd">1</span> <span class="kbd">2</span> <span class="kbd">3</span>
      <span class="kbd">4</span> <span class="kbd">0</span> 同步生效；关闭后面板隐藏、快捷键停用，
      日常学习不受干扰。演示触发在演示模式下会联动剧本跳转，摄像头模式下仅强制注入对应信号。</p>
    </div>
    <label class="switch" title="演示面板开关">
      <input type="checkbox" id="demoPanel" {'checked' if settings.get('demo_panel') else ''}>
      <i></i>
    </label>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="demoState">…</span><span class="saved" id="savedTip">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>桌面悬浮窗</h2>
  <div class="row">
    <div class="info">
      <b>启动时自动打开悬浮球</b>
      <p>开启后，桌面应用（run_app.py / start_app.bat / 桌面快捷方式）启动时会自动打开一个
      <b>置顶悬浮球</b>：小圆实时显示当前注意力分数，看网课/写作业时始终可见。
      单击圆球展开竖排详情（分数/状态/专注时长/番茄钟/目标/表情/键鼠/分心风险），
      圆球可按住拖动换位置，双击详情面板回到完整主界面，右键可退出悬浮窗。
      本开关在<b>下次启动桌面应用</b>时生效；直接用浏览器访问时不适用。</p>
    </div>
    <label class="switch" title="桌面悬浮窗开关">
      <input type="checkbox" id="floatingWidget" {'checked' if settings.get('floating') else ''}>
      <i></i>
    </label>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="floatingState">…</span><span class="saved" id="savedTip2">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>AI 大模型（DeepSeek 等，可选）</h2>
  <div class="row">
    <div class="info" style="flex:1">
      <b>评价/教练智能体接入配置</b>
      <p>填 OpenAI 兼容端点（推荐 DeepSeek：https://api.deepseek.com/v1 + deepseek-chat）。
      保存后<b>立即生效</b>并持久化，重启不再依赖 .env；三项留空 = 未启用（走离线规则引擎）。
      API Key 只显示是否已设置，输入框留空即保持现有 Key 不变。</p>
    </div>
  </div>
  <div style="display:flex; flex-wrap:wrap; gap:10px; margin-top:12px">
    <input id="llmUrl" placeholder="Base URL（如 https://api.deepseek.com/v1）"
           style="flex:1 1 260px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <input id="llmKey" type="password" placeholder="API Key（留空保持不变）"
           style="flex:1 1 200px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <input id="llmModel" placeholder="模型名（如 deepseek-chat）"
           style="flex:1 1 160px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <button id="btnLlmSave" class="btn primary" style="padding:9px 20px">保存</button>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="llmState">…</span><span class="saved" id="llmTip">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>隐私与数据</h2>
  <p class="hint">所有画面仅在本机处理，只保存数值化指标；顶栏「打码」按钮可随时开启人脸模糊 / 骨架化。
  历史会话可在 <a href="/reports">历史报告</a> 页逐条删除（记录 / 事件 / 评价一并清除）。</p>
</section>

<section class="card">
  <h2>快捷入口</h2>
  <div class="links">
    <a href="/">仪表盘</a>
    <a href="/analytics">学习画像</a>
    <a href="/reports">历史报告</a>
    <a href="/model">模型卡片</a>
    <a href="/about">关于本系统</a>
  </div>
</section>
</div>
<script>
let saveTimers = {{}};
async function saveSetting(key, checked, stateEl, tipEl) {{
  stateEl.textContent = checked ? '已开启' : '已关闭';
  try {{
    const body = {{}};
    body[key] = checked;
    const r = await fetch('/api/settings', {{method:'POST',
      headers:{{'Content-Type':'application/json'}},
      body: JSON.stringify(body)}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    tipEl.classList.add('show');
    clearTimeout(saveTimers[key]);
    saveTimers[key] = setTimeout(() => tipEl.classList.remove('show'), 1800);
  }} catch (e) {{
    stateEl.textContent = '保存失败：' + e.message + '（将回退）';
    return false;
  }}
  return true;
}}

/* 演示面板开关 */
const demoBox = document.getElementById('demoPanel');
const demoState = document.getElementById('demoState');
const demoTip = document.getElementById('savedTip');
function renderDemo(on) {{
  demoState.textContent = on ? '已开启 · 仪表盘显示演示面板' : '已关闭 · 仪表盘隐藏演示面板';
}}
renderDemo(demoBox.checked);
demoBox.addEventListener('change', async () => {{
  renderDemo(demoBox.checked);
  const ok = await saveSetting('demo_panel', demoBox.checked, demoState, demoTip);
  if (!ok) {{ demoBox.checked = !demoBox.checked; renderDemo(demoBox.checked); }}
}});

/* AI 大模型配置（回填脱敏值；key 留空=保持不变） */
const llmUrl = document.getElementById('llmUrl');
const llmKey = document.getElementById('llmKey');
const llmModel = document.getElementById('llmModel');
const llmState = document.getElementById('llmState');
const llmTip = document.getElementById('llmTip');
let llmKeySet = false;
async function loadLlm() {{
  try {{
    const s = (await (await fetch('/api/settings')).json()).settings || {{}};
    llmUrl.value = s.llm_base_url || '';
    llmModel.value = s.llm_model || '';
    llmKeySet = !!s.llm_api_key_set;
  }} catch (e) {{}}
  try {{
    const st = (await (await fetch('/api/coach/status')).json()) || {{}};
    llmState.textContent = st.engine === 'llm'
      ? '已接入 · 智能体模式（模型 ' + (st.model || '') + '）'
      : '未接入 · 离线规则引擎（填写并保存后自动切换）';
  }} catch (e) {{
    llmState.textContent = '状态未知';
  }}
}}
loadLlm();
document.getElementById('btnLlmSave').addEventListener('click', async () => {{
  const btn = document.getElementById('btnLlmSave');
  btn.disabled = true;
  try {{
    const body = {{llm_base_url: llmUrl.value.trim(), llm_model: llmModel.value.trim()}};
    if (llmKey.value.trim()) body.llm_api_key = llmKey.value.trim();
    const r = await fetch('/api/settings', {{method:'POST',
      headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(body)}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    llmKey.value = '';
    llmTip.classList.add('show');
    setTimeout(() => llmTip.classList.remove('show'), 1800);
    await loadLlm();
  }} catch (e) {{
    llmState.textContent = '保存失败：' + e.message;
  }}
  btn.disabled = false;
}});

/* 桌面悬浮窗开关 */
const flBox = document.getElementById('floatingWidget');
const flState = document.getElementById('floatingState');
const flTip = document.getElementById('savedTip2');
function renderFloating(on) {{
  flState.textContent = on ? '已开启 · 下次启动桌面应用时自动打开悬浮球'
                           : '已关闭 · 不显示悬浮球';
}}
renderFloating(flBox.checked);
flBox.addEventListener('change', async () => {{
  renderFloating(flBox.checked);
  const ok = await saveSetting('floating', flBox.checked, flState, flTip);
  if (!ok) {{ flBox.checked = !flBox.checked; renderFloating(flBox.checked); }}
}});
</script>
</div></body></html>"""


def _about_html(version=None):
    """关于页：项目名、版本、作者（Design by LHStudio）、技术栈与隐私声明。"""
    ver = version or app_config.Config().version
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 关于</title>
<style>
.hero {{ display:flex; flex-direction:column; align-items:center; text-align:center;
  padding:38px 16px 26px; }}
.hero img {{ width:84px; height:84px; border-radius:22px;
  box-shadow:0 12px 40px rgba(34,211,238,.16); }}
.hero h1 {{ font-size:26px; margin:16px 0 4px; letter-spacing:.5px; }}
.hero .en {{ color:var(--muted); font-size:13px; margin:0 0 10px; letter-spacing:1.5px;
  text-transform:uppercase; }}
.hero .slogan {{ color:var(--text); font-size:14px; margin:0 0 14px; opacity:.85; }}
.ver {{ display:inline-block; padding:3px 14px; border-radius:999px; font-size:12.5px;
  border:1px solid rgba(45,212,191,.5); color:var(--accent-2); background:rgba(45,212,191,.1); }}
.author {{ margin-top:14px; font-size:14.5px; color:var(--text); }}
.author b {{ color:var(--accent-2); }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:14px; margin-top:4px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px 18px; }}
.card h2 {{ font-size:14.5px; margin:0 0 10px; }}
.card p, .card li {{ color:var(--muted); font-size:12.8px; line-height:1.9; margin:0; }}
.card ul {{ margin:0; padding-left:17px; }}
.chips {{ display:flex; flex-wrap:wrap; gap:7px; }}
.chips span {{ background:var(--card-2); border:1px solid var(--line); border-radius:999px;
  padding:3px 11px; font-size:12px; color:var(--text); }}
.foot {{ text-align:center; color:var(--dim); font-size:12px; margin-top:22px; line-height:2; }}
a {{ color:#22d3ee; text-decoration:none; }}
</style></head><body>
{pages.topbar("about")}
<div class="page">
<div class="hero">
  <img src="/static/img/logo.svg" alt="慧眸认知">
  <h1>慧眸认知</h1>
  <p class="en">HuiMou Cognition</p>
  <p class="slogan">多模态学习状态感知系统 · 视线 / 头姿 / 眼动 / 表情 / 键鼠 / 身体姿态七维融合</p>
  <span class="ver">版本 v{ver}</span>
  <p class="author">Design by <b>LHStudio</b></p>
</div>

<div class="grid">
  <section class="card">
    <h2>技术栈</h2>
    <div class="chips">
      <span>Python</span><span>FastAPI</span><span>MediaPipe Face Mesh</span>
      <span>OpenCV</span><span>NumPy</span><span>WebSocket</span>
      <span>SQLite</span><span>纯 NumPy 自研时序模型</span>
    </div>
  </section>
  <section class="card">
    <h2>核心能力</h2>
    <ul>
      <li>实时注意力评分与状态机（专注 / 一般 / 分心 / 疲劳 / 离开）</li>
      <li>30 秒分心预警（逻辑回归 + 时序卷积双模型选型）</li>
      <li>番茄钟 / 学习目标 / 成就系统 / AI 学习教练</li>
      <li>课堂模式、学习小组、家长端、数据大屏、周报</li>
    </ul>
  </section>
  <section class="card">
    <h2>隐私声明</h2>
    <p>全部画面仅在本机处理，不上传任何视频或图像；只保存数值化指标。
    支持隐私打码模式（人脸模糊 / 骨架化）。AI 模型与数据来源声明见
    <a href="https://github.com/LHStudio/huimou-cognition" target="_blank" rel="noopener">项目仓库</a> docs 目录。</p>
  </section>
  <section class="card">
    <h2>运行环境</h2>
    <ul>
      <li>服务地址：<span id="hostInfo">…</span></li>
      <li>数据目录：data/（SQLite 会话库 + 报告）</li>
      <li>开源地址：<a href="https://github.com/LHStudio/huimou-cognition" target="_blank" rel="noopener">github.com/LHStudio/huimou-cognition</a></li>
    </ul>
  </section>
</div>
<p class="foot">慧眸认知 HuiMou Cognition v{ver} · Design by LHStudio ·
仅供参考与研究使用，不构成医疗或健康建议</p>
</div>
<script>
document.getElementById('hostInfo').textContent = location.host || '本机';
</script>
</div></body></html>"""
