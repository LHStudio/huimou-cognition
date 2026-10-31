"""学习小组域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

import config as app_config
from backend import group as group_mod
from backend.api._ctx import AppContext


def _safe_group_code(code):
    """小组码消毒：只保留 ASCII 字母数字并大写。

    小组码会经 URL 进入页面并被嵌入 innerHTML，直接透传可被 HTML 实体
    （如 &#97;）绕过大小写限制注入脚本，因此在此统一消毒。
    """
    return "".join(ch for ch in str(code or "") if ch.isascii() and ch.isalnum())[:8].upper()


def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    manager = ctx.manager
    pipeline = ctx.pipeline
    group_store = ctx.group_store
    group_history = ctx.group_history
    gstate = ctx.gstate
    discovery = ctx.discovery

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

    _board_last_record = 0.0

    def _board_payload(code):
        nonlocal _board_last_record

        local = None
        if gstate["role"] == "host" and gstate["code"] == (code or "").upper():
            local = (gstate["name"], _local_stats())
            # 看板每 3 秒轮询一次，逐次写库既是写放大也会阻塞事件循环：5 秒节流
            now = time.time()
            if now - _board_last_record >= 5.0:
                _board_last_record = now
                group_history.record(code, "host", local[0], local[1])
        b = group_store.board(code, local)
        if b is not None:
            b["week"] = group_history.weekly_board(code)
        return b

    @router.get("/group", response_class=HTMLResponse)
    @router.get("/group/{code}", response_class=HTMLResponse)
    async def group_page(code: str = ""):
        return FileResponse(app_config.STATIC_DIR / "app" / "pages" / "group" / "index.html",
                            headers={"Cache-Control": "no-store"})


    @router.post("/api/group/create")
    async def group_create(request: Request):
        name = "组长"
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("name"):
                name = str(body["name"]).strip()[:12] or "组长"
        except Exception:
            pass
        ctx.leave_group()
        code = group_store.create(name)
        gstate.update({"role": "host", "code": code, "host": None,
                       "member_id": "host", "name": name, "joined_at": time.time()})
        return {"ok": True, "role": "host", "code": code, "name": name}

    @router.post("/api/group/join")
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
        ctx.leave_group()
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

    @router.post("/api/group/leave")
    async def group_leave():
        ctx.leave_group()
        return {"ok": True}

    @router.get("/api/group/discover")
    async def group_discover(timeout: float = 1.6):
        """局域网自动发现附近的小组（UDP 广播探针，免手输 IP/端口）。"""
        port = getattr(cfg, "group_discovery_port", group_mod.DISCOVERY_PORT_DEFAULT)
        groups = await asyncio.to_thread(
            group_mod.discover_groups,
            max(0.5, min(4.0, float(timeout or 1.6))), port, discovery.instance_id)
        return {"ok": True, "groups": groups}

    @router.get("/api/group/current")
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

    @router.get("/api/group/board")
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

    @router.post("/api/group/{code}/join")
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

    @router.post("/api/group/{code}/report")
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

    @router.get("/api/group/{code}/board")
    async def group_host_board(code: str):
        """组长端：排行榜（含组长本人实时数值）。"""
        b = _board_payload(code)
        if b is None:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        return b

    return router
