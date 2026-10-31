"""AI 教练与学习评价域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

import config as app_config
from backend import coach, evaluation
from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager

    @router.get("/api/coach/status")
    async def coach_status():
        return coach.status(cfg)

    @router.post("/api/coach/chat")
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
                                      ctx.agent_services())
        return {"ok": True, **res}

    @router.post("/api/coach/reset")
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

    @router.post("/api/coach/chat/stream")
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
            return coach.answer_stream(store, cfg, sid, question, ctx.agent_services(),
                                       thread_key=thread_id)

        return StreamingResponse(_ndjson(_events()),
                                 media_type="application/x-ndjson")

    @router.get("/api/coach/plan")
    async def coach_plan_get():
        """读取持久化的学习计划（无则为 null）。"""
        plan = await asyncio.to_thread(coach.load_plan)
        return {"ok": True, "plan": plan}

    @router.post("/api/coach/plan/generate")
    async def coach_plan_generate():
        """生成学习计划：LLM 优先，失败回退规则引擎；生成即落盘。"""
        plan = await asyncio.to_thread(coach.generate_plan, store, cfg, "")
        return {"ok": True, "plan": plan}

    @router.put("/api/coach/plan")
    @router.post("/api/coach/plan")  # 同路径 POST 别名（前端兼容）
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

    @router.delete("/api/coach/plan")
    async def coach_plan_delete():
        """删除学习计划（plan.json）。"""
        await asyncio.to_thread(coach.clear_plan)
        return {"ok": True}

    @router.get("/coach", response_class=HTMLResponse)
    async def coach_page():
        return FileResponse(
            app_config.STATIC_DIR / "app" / "pages" / "coach" / "index.html",
            headers={"Cache-Control": "no-store"})

    @router.get("/evaluation", response_class=HTMLResponse)
    async def evaluation_page():
        """AI 评价页：最近一次评价详情 + 历史评价列表。"""
        return FileResponse(
            app_config.STATIC_DIR / "app" / "pages" / "evaluation" / "index.html",
            headers={"Cache-Control": "no-store"})

    @router.get("/api/evaluation/current")
    async def evaluation_current():
        """当前（无则最近一次）会话的 AI 评价。"""
        sid = manager.session_id
        if not sid:
            rows = store.list_sessions(1)
            sid = rows[0]["id"] if rows else None
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        return {"ok": True, "evaluation": ev, "session_id": sid}

    @router.get("/api/evaluation/{sid}")
    async def evaluation_detail(sid: str):
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        if ev is None:
            raise HTTPException(status_code=404, detail="该会话暂无评价")
        return {"ok": True, "evaluation": ev}

    @router.get("/api/evaluation")
    async def evaluation_list():
        """最近的评价列表（历史）。"""
        rows = await asyncio.to_thread(store.list_evaluations, 30)
        return {"ok": True, "evaluations": rows}

    @router.post("/api/evaluation/generate")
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
                                     ctx.agent_services())
        if ev is None:
            return {"ok": False, "error": "暂无可评价的已结束会话"}
        return {"ok": True, "evaluation": ev}

    @router.post("/api/evaluation/ask")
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
                                      ctx.agent_services())
        return {"ok": True, **res}

    return router
