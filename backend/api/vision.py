"""校准 / 隐私 / 表情分类头域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio

from fastapi import APIRouter, HTTPException, Request

from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    pipeline = ctx.pipeline

    @router.post("/api/calibration/start")
    async def calibration_start():
        ok = pipeline.begin_calibration()
        return {"ok": ok, "duration": cfg.calibration_duration_s}

    @router.get("/api/calibration/status")
    async def calibration_status():
        return pipeline.calibration_status()

    @router.post("/api/calibration/reset")
    async def calibration_reset():
        pipeline.reset_calibration()
        return {"ok": True}

    @router.get("/api/privacy")
    async def privacy_get():
        return {"privacy": pipeline.privacy, "style": pipeline.privacy_style}

    @router.post("/api/privacy")
    async def privacy_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        return pipeline.set_privacy(body.get("enabled"), body.get("style"))

    @router.get("/api/expression/head")
    async def expression_head_status():
        return {"ok": True, **ctx.expression_head_payload()}

    @router.post("/api/expression/label")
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
        expr = ctx.expr_analyzer()
        if expr is None:
            raise HTTPException(status_code=400, detail="演示模式无法标注，请使用摄像头模式")
        try:
            ok = expr.log_human_label(label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": bool(ok), "label": label,
                "message": "已记录人工标注" if ok else "暂无可标注的最近帧"}

    @router.post("/api/expression/train")
    async def expression_train():
        """用（蒸馏 + 规则 + 人工）样本重训表情分类头。"""
        from backend.vision import expression_head as head_mod
        expr = ctx.expr_analyzer()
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

    return router
