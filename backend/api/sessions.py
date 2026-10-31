"""会话与番茄钟域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import csv
import io
import logging
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend import evaluation
from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager

    @router.post("/api/session/start")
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

    @router.post("/api/session/stop")
    async def session_stop():
        res = manager.stop_session()
        # 会话结束自动生成 AI 学习评价（规则部分同步、智能体部分后台异步）
        try:
            sid = res.get("id") or res.get("session_id")
            if sid:
                await asyncio.to_thread(evaluation.generate, store, cfg, sid, ctx.agent_services())
        except Exception:
            logging.exception("会话 %s 自动生成评价失败", res.get("id"))
        return res

    @router.post("/api/session/chapter")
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

    @router.get("/api/session/chapters")
    async def session_chapters():
        """当前会话（无则最近一次）的章节打点列表。"""
        sid = manager.session_id
        if not sid:
            rows = store.list_sessions(1)
            sid = rows[0]["id"] if rows else None
        return {"ok": True, "session_id": sid,
                "chapters": store.get_chapters(sid) if sid else []}

    @router.get("/api/session/current")
    async def session_current():
        snap = manager.snapshot()
        return {
            "active": snap["session_active"],
            "id": snap["session_id"],
            "elapsed": snap["t"],
            "records": snap["records"],
        }

    @router.get("/api/sessions")
    async def sessions_list():
        return {"sessions": store.list_sessions(100)}

    @router.get("/api/session/{sid}")
    async def session_detail(sid: str):
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        return sess

    @router.delete("/api/session/{sid}")
    async def session_delete(sid: str):
        """删除历史会话（级联清理记录/事件/章节/评价，隐私清除用）。"""
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if sid == manager.session_id:
            raise HTTPException(status_code=400, detail="不能删除进行中的会话，请先结束")
        await asyncio.to_thread(store.delete_session, sid)
        return {"ok": True, "id": sid}

    @router.get("/api/sessions/export.csv")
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

    @router.get("/api/session/{sid}/export.csv")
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

    @router.post("/api/pomodoro/start")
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

    @router.post("/api/pomodoro/stop")
    async def pomodoro_stop():
        return manager.stop_pomodoro()

    return router
