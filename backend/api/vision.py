"""校准 / 隐私 / 表情分类头域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import base64
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException, Request

from backend.api._ctx import AppContext


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    pipeline = ctx.pipeline
    pending_samples: dict[str, dict] = {}
    pending_lock = threading.Lock()
    sample_ttl_s = 300.0

    def current_expression_capture():
        """Validate and return one matching in-memory JPEG/blendshape sample."""
        if getattr(pipeline, "mode", None) != "camera" or not pipeline.video_available:
            raise HTTPException(status_code=409, detail="需要摄像头模式且画面已就绪")
        capture = pipeline.get_expression_capture()
        if not capture:
            raise HTTPException(status_code=409, detail="当前没有可用画面")
        jpeg = capture.get("jpeg")
        if jpeg is None:
            raise HTTPException(status_code=409, detail="当前没有可用画面")
        frame_ts = float(capture.get("captured_at", 0.0) or 0.0)
        frame_age = max(0.0, time.time() - frame_ts) if frame_ts else float("inf")
        if frame_age > 3.0:
            raise HTTPException(status_code=409, detail="摄像头画面已过期，请稍后重试")
        expr = ctx.expr_analyzer()
        feat = capture.get("features")
        feat_ts = capture.get("feature_ts")
        if expr is None:
            raise HTTPException(status_code=409, detail="表情分析器尚未就绪，请稍后重试")
        if not feat or feat_ts is None:
            raise HTTPException(status_code=409, detail="尚未检测到可用的人脸特征，请正对摄像头")
        feature_age = max(0.0, float(getattr(pipeline, "clock", 0.0)) - float(feat_ts))
        if feature_age > 3.0:
            raise HTTPException(status_code=409, detail="人脸特征已过期，请保持画面清晰后重新采集")
        try:
            features = [float(v) for v in feat]
        except (TypeError, ValueError):
            raise HTTPException(status_code=409, detail="当前人脸特征不可用，请重新采集") from None
        from backend.vision import expression_head as head_mod
        if (len(features) != len(head_mod.FEATURE_KEYS)
                or not all(0.0 <= value <= 1.0 for value in features)):
            raise HTTPException(status_code=409, detail="当前人脸特征格式无效，请重新采集")
        return capture, features, feature_age, expr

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

    @router.post("/api/expression/capture")
    async def expression_capture():
        """临时返回摄像头帧，并将同一时点的 blendshape 特征绑定为一次性标注样本。"""
        capture, features, feature_age, _expr = current_expression_capture()
        jpeg = capture["jpeg"]

        now_mono = time.monotonic()
        token = secrets.token_urlsafe(18)
        with pending_lock:
            expired = [key for key, item in pending_samples.items()
                       if now_mono - item["created_mono"] > sample_ttl_s]
            for key in expired:
                pending_samples.pop(key, None)
            while len(pending_samples) >= 32:
                pending_samples.pop(next(iter(pending_samples)))
            pending_samples[token] = {"features": features, "created_mono": now_mono,
                                      "frame_seq": int(capture.get("frame_seq", 0))}
        return {"ok": True, "sample_id": token,
                "frame_seq": int(capture.get("frame_seq", 0)),
                "camera_seq": int(capture.get("seq", 0)),
                "captured_at": int(time.time()), "feature_age_s": round(feature_age, 2),
                "image": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"),
                "image_persisted": False}

    @router.post("/api/expression/label-current")
    async def expression_label_current(request: Request):
        """One click: capture the current analyzed frame and save its expression label."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        label = str(body.get("label") or "").strip()
        from backend.vision import expression_head as head_mod
        if label not in head_mod.LABELS:
            raise HTTPException(status_code=400, detail="请选择有效的表情标签")
        capture, features, feature_age, expr = current_expression_capture()
        try:
            ok = expr.log_human_label(label, features=features)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=409, detail="当前画面没有可标注的人脸特征，请重试")
        return {"ok": True, "label": label,
                "frame_seq": int(capture.get("frame_seq", 0)),
                "feature_age_s": round(feature_age, 2),
                "image": "data:image/jpeg;base64," + base64.b64encode(capture["jpeg"]).decode("ascii"),
                "image_persisted": False,
                "message": "已记录人工标注"}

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
        from backend.vision import expression_head as head_mod
        if label not in head_mod.LABELS:
            raise HTTPException(status_code=400, detail="非法表情标签: %s" % label)
        sample_id = body.get("sample_id")
        try:
            if sample_id is not None:
                if not isinstance(sample_id, str) or not sample_id:
                    raise HTTPException(status_code=400, detail="sample_id 格式无效")
                with pending_lock:
                    sample = pending_samples.pop(sample_id, None)
                    if sample and time.monotonic() - sample["created_mono"] > sample_ttl_s:
                        sample = None
                if sample is None:
                    raise HTTPException(status_code=409, detail="该截图的标注已过期，请重新采集")
                ok = expr.log_human_label(label, features=sample["features"])
            else:
                # 保留旧客户端兼容；新工作台始终提交绑定好的 sample_id。
                ok = expr.log_human_label(label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": bool(ok), "label": label,
                "message": "已记录人工标注" if ok else "暂无可标注的最近帧"}

    @router.post("/api/expression/train")
    async def expression_train(request: Request):
        """用（蒸馏 + 规则 + 人工）样本重训表情分类头。"""
        from backend.vision import expression_head as head_mod
        expr = ctx.expr_analyzer()
        store = expr.head_store if expr is not None else head_mod.SampleStore()
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("require_human") is True:
            stats = await asyncio.to_thread(store.stats)
            human_by_label = stats.get("human_by_label") or {}
            covered_labels = sum(1 for n in human_by_label.values() if int(n or 0) > 0)
            if int(stats.get("human", 0)) < 5 or covered_labels < 2:
                raise HTTPException(status_code=409,
                                    detail="至少需要 5 条人工标注，并覆盖至少 2 种表情后再训练")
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

    @router.get("/api/distraction/labels")
    async def distraction_labels_status():
        from backend.attention.manual_labels import DistractionLabelStore
        return {"ok": True, **DistractionLabelStore().stats()}

    @router.post("/api/distraction/label-current")
    async def distraction_label_current(request: Request):
        """One click: label the observed 15s outcome using its preceding 30s features."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        label = str(body.get("label") or "").strip()
        from backend.attention import predictor as predictor_mod
        from backend.attention import temporal
        from backend.attention.manual_labels import LABELS, DistractionLabelStore
        if label not in LABELS:
            raise HTTPException(status_code=400, detail="请选择“过去15秒分心/未分心”标签")
        manager = ctx.manager
        if getattr(pipeline, "mode", None) != "camera" or not pipeline.video_available:
            raise HTTPException(status_code=409, detail="请先切到摄像头模式并确认画面已就绪")
        with manager._lock:
            if not manager.active or not manager.session_id:
                raise HTTPException(status_code=409, detail="请先开始一次真实学习会话")
            records = [dict(row) for row in manager.records]
            session_id = str(manager.session_id)
            started_at = float(manager.start_wall or 0.0)
        win = max(8, int(float(cfg.predict_window_s) * 2))
        fut = max(1, int(float(cfg.predict_horizon_s) * 2))
        if len(records) < win + fut:
            raise HTTPException(status_code=409,
                                detail=f"需要先积累 {int(cfg.predict_window_s + cfg.predict_horizon_s)} 秒会话数据")
        latest_start = len(records) - win - fut
        # Align to complete target intervals so repeated clicks in one 15s
        # period update the same label instead of multiplying near-duplicates.
        start_index = (latest_start // fut) * fut
        window = records[start_index:start_index + win]
        target = records[start_index + win:start_index + win + fut]
        try:
            window_span = float(window[-1]["t"]) - float(window[0]["t"])
            target_span = float(target[-1]["t"]) - float(target[0]["t"])
            all_spans = [float(b["t"]) - float(a["t"]) for a, b in zip(records[-(win + fut):],
                                                                           records[-(win + fut) + 1:])]
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status_code=409, detail="会话采样时间无效，请稍后重试") from None
        if (window_span < float(cfg.predict_window_s) * 0.7
                or target_span < float(cfg.predict_horizon_s) * 0.7
                or any(gap <= 0 or gap > 2.0 for gap in all_spans)):
            raise HTTPException(status_code=409, detail="最近会话数据不连续，请继续学习片刻再标注")
        x = predictor_mod._records_features(window)
        series = temporal.records_to_series(window)
        if x is None or series is None:
            raise HTTPException(status_code=409, detail="当前窗口特征不足，请继续学习片刻再标注")
        try:
            saved = DistractionLabelStore().append({
                "session_id": session_id, "started_at": started_at,
                "start_index": start_index, "label": label, "x": x,
                "series": series.tolist(),
            })
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "label": label, "replaced": saved["replaced"],
                "stats": saved["stats"],
                "target_start_s": round(float(target[0]["t"]), 1),
                "target_end_s": round(float(target[-1]["t"]), 1),
                "image_persisted": False}

    @router.post("/api/distraction/train")
    async def distraction_train():
        """Train the distraction model with SQLite labels plus eligible human corrections."""
        from backend.attention.manual_labels import DistractionLabelStore
        stats = DistractionLabelStore().stats()
        if (stats["total"] < 5
                or any(int(stats["by_label"].get(label, 0)) < 1
                       for label in ("not_distracted", "distracted"))):
            raise HTTPException(status_code=409,
                                detail="至少需要 5 条人工校正，且“分心/未分心”都各有 1 条后再训练")
        result = await asyncio.to_thread(ctx.manager.predictor.train_from_store, ctx.store)
        if not result.get("ok"):
            if result.get("reason") == "insufficient_samples":
                raise HTTPException(status_code=409,
                                    detail=f"有效训练窗口不足（当前 {result.get('samples', 0)}，至少 {cfg.predict_min_samples}）")
            if result.get("reason") == "training_in_progress":
                raise HTTPException(status_code=409, detail="模型正在训练，请稍后查看")
            raise HTTPException(status_code=409, detail="样本无法形成包含两类的时间训练集；继续积累并标注后重试")
        return {"ok": True, "meta": result}

    return router
