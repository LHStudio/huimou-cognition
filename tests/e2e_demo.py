# -*- coding: utf-8 -*-
"""慧眸认知 - 端到端冒烟测试（演示模式，无需摄像头）

流程：启动演示服务器 -> 设定目标开始会话 + 番茄钟 -> WebSocket 采集实时指标 ->
校验新事件（他人干扰/光线不足/低头）-> 结束会话 -> 校验报告/CSV/分析接口 -> 关闭。

运行：
    python tests/e2e_demo.py            # 使用当前 Python 环境
    .venv\\Scripts\\python tests/e2e_demo.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import Config  # noqa: E402  版本号断言跟随 config.py，避免每次发版都改测试

APP_VERSION = Config().version
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
SPEED = 20.0          # 演示倍速：约 13 秒真实时间 ≈ 260 秒模拟会话
WS_MESSAGES = 135     # 约 13.5 秒实时数据
# 服务器日志写入文件而非管道：管道缓冲区（4KB）写满会阻塞 uvicorn 事件循环
SERVER_LOG = Path(tempfile.gettempdir()) / "huimou_e2e_server.log"

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [PASS] {name} {detail}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} {detail}")


def http(method, path, timeout=10, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, method=method, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def http_status(method, path, timeout=10):
    """返回状态码（不抛异常），用于校验 404 等。"""
    try:
        req = urllib.request.Request(BASE + path, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def http_status_json(method, path, payload, timeout=10):
    """发送 JSON body 并返回状态码（不抛异常），用于校验畸形输入不 500。"""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, method=method, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def wait_server(timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            status, body = http("GET", "/api/health", timeout=3)
            if status == 200:
                return json.loads(body)
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("服务器启动超时")


async def collect_ws(n):
    """两个客户端同时在线采集 n 条指标，各再留 1.5s 排空尾部事件后退出。

    事件广播校验用：demo 剧本的事件密集段在会话中后段，第二客户端若早退，
    其在线窗口内几乎没有事件可比；两客户端全程重叠时，旧版 drain_events
    共享队列会让双方各"抢"到约一半事件，B 在 A 的窗口内应漏掉大量事件；
    每连接独立队列（广播）修复后 B 应收到 A 同窗口的几乎全部事件。
    """
    import websockets

    async def run(state, need, linger=1.5):
        async with websockets.connect(f"ws://127.0.0.1:{PORT}/ws", max_size=2 ** 20) as ws:
            deadline = time.time() + 40
            done_at = None
            while time.time() < deadline:
                if done_at is None and len(state["metrics"]) >= need:
                    done_at = time.time() + linger
                if done_at is not None and time.time() >= done_at:
                    break
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
                msg = json.loads(raw)
                if msg.get("type") == "hello":
                    state["hello"] = msg
                elif msg.get("type") == "event":
                    state["events"].append(msg)
                elif msg.get("type") == "metrics":
                    state["metrics"].append(msg)

    a = {"hello": None, "metrics": [], "events": []}
    b = {"hello": None, "metrics": [], "events": []}
    await asyncio.gather(run(a, n), run(b, n))
    return a, b


def main():
    print("== 慧眸认知 E2E 冒烟测试（演示模式）==")
    log_file = open(SERVER_LOG, "w", encoding="utf-8", errors="replace")
    # 测试必须是确定性的：强制子进程走离线规则引擎（不调用云端大模型），
    # 否则本机配置了 HM_LLM_* 时，教练问答会等待网络往返导致用例超时。
    env = dict(os.environ)
    for k in ("HM_LLM_BASE_URL", "HM_LLM_API_KEY", "HM_LLM_MODEL",
              "HM_LLM_AGENT", "HM_DAILY_ENABLED", "HM_SMTP_HOST",
              "HM_SMTP_USER", "HM_SMTP_PASS", "HM_SMTP_TO", "HM_WEBHOOK"):
        env.pop(k, None)
    env["HM_NO_DOTENV"] = "1"      # 禁止加载项目根目录 .env，保证离线确定性
    proc = subprocess.Popen(
        [sys.executable, "run.py", "--demo", "--demo-speed", str(SPEED),
         "--port", str(PORT), "--no-browser"],
        cwd=str(ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    try:
        print("[1] 启动服务器 ...")
        health = wait_server()
        check("健康检查", health.get("ok") is True)
        check("演示模式标记", health.get("demo") is True)
        check("视频流关闭(演示)", health.get("video_available") is False)
        check("诊断字段", "frames_total" in health and "camera_index" in health)
        check("版本号 " + APP_VERSION, health.get("version") == APP_VERSION, str(health.get("version")))
        check("校准状态字段", all(k in (health.get("calibration") or {})
                                  for k in ("active", "remaining", "samples", "failed", "fail_reason")))
        check("预测器状态字段", all(k in (health.get("predictor") or {})
                                    for k in ("ready", "source", "samples", "horizon_s")))
        check("教练状态字段", all(k in (health.get("coach") or {})
                                  for k in ("engine", "configured", "model", "samples")))
        check("日报通知状态字段", all(k in (health.get("notify") or {})
                                      for k in ("configured", "enabled", "schedule", "mail", "webhook")))
        check("隐私模式状态", health.get("privacy") in (True, False)
              and health.get("privacy_style") in ("blur", "skeleton"))

        check("课堂状态字段", isinstance(health.get("classroom"), dict)
              and health["classroom"].get("active") is False)
        print("[1b] 校准流程（演示模式虚拟校准，验证可正常结束） ...")
        status, body = http("POST", "/api/calibration/start")
        check("校准启动", status == 200 and json.loads(body).get("ok") is True)
        time.sleep(0.5)
        status, body = http("GET", "/api/calibration/status")
        cst = json.loads(body)
        check("校准正常结束(不卡死)", cst.get("active") is False, str(cst))
        check("演示校准成功", cst.get("failed") is False and cst.get("calibrated") is True)

        print("[2] 设定目标并开始会话 ...")
        # 目标取 1 分钟 / 65 分：演示剧本刻意包含分心、疲劳、离开阶段，
        # 全周期均分约 68~70，且自适应番茄钟会合法地提前结束专注段，
        # 因此这里用"可稳定达成"的阈值来验证目标机制本身。
        status, body = http("POST", "/api/session/start",
                            payload={"goal_minutes": 1.0, "goal_score": 65.0})
        start = json.loads(body)
        check("会话创建", start.get("ok") is True, start.get("id", ""))
        check("目标已接收", (start.get("goal") or {}).get("target_s") == 60.0)
        sid = start.get("id")

        print("[3] 启动番茄钟（2 分钟专注 / 1 分钟休息）...")
        status, body = http("POST", "/api/pomodoro/start",
                            payload={"focus_min": "abc", "break_min": [1]})
        pbad = json.loads(body)
        check("番茄钟非法参数不 500", status == 200 and pbad.get("ok") is True,
              str(pbad.get("error", "")))
        status, body = http("POST", "/api/pomodoro/start",
                            payload={"focus_min": 2.0, "break_min": 1.0})
        pom_start = json.loads(body)
        check("番茄钟启动", pom_start.get("ok") is True and pom_start.get("active") is True)

        print(f"[4] WebSocket 双客户端采集 {WS_MESSAGES} 条实时指标 ...")
        client_a, client_b = asyncio.run(collect_ws(WS_MESSAGES))
        hello = client_a["hello"]
        metrics = client_a["metrics"]
        events = client_a["events"]
        check("WS hello 消息", hello is not None and hello.get("demo") is True)
        check("WS 指标数量", len(metrics) >= WS_MESSAGES - 5, f"收到 {len(metrics)} 条")

        # 多端事件广播：客户端 B 在其在线窗口内应收到 A 同窗口的几乎全部事件
        if client_b["metrics"]:
            t0b = client_b["metrics"][0].get("t", 0)
            t1b = client_b["metrics"][-1].get("t", 0)
            in_win = [e for e in events if t0b <= (e.get("t") or 0) <= t1b + 1.0]
            got = {"%s@%s" % (e.get("etype"), e.get("t")) for e in client_b["events"]}
            hit = sum(1 for e in in_win if "%s@%s" % (e.get("etype"), e.get("t")) in got)
            check("多端事件广播", len(in_win) >= 3 and hit >= len(in_win) * 0.8,
                  f"窗口内 {len(in_win)} 事件, 客户端B收到 {hit}")
        else:
            check("多端事件广播", False, "客户端B未收到指标")
        if metrics:
            last = metrics[-1]
            for key in ("score", "state", "gaze", "head", "eye", "behavior",
                        "components", "pomodoro", "goal", "focus_streak", "env",
                        "expression", "input", "forecast"):
                check(f"指标字段 {key}", key in last)
            check("七维融合分", all(k in (last.get("components") or {})
                                    for k in ("gaze", "head", "stability", "alertness",
                                              "engagement", "expression", "posture")))
            expr_last = last.get("expression") or {}
            check("表情字段", all(k in expr_last for k in ("confusion", "boredom", "smile",
                                                            "label", "label_cn")), str(expr_last))
            check("键鼠活跃度", (last.get("input") or {}).get("rate", 0) > 0,
                  str(last.get("input")))
            desk_any = next((m.get("desktop") for m in metrics
                             if isinstance(m.get("desktop"), dict)), None)
            check("桌面活动字段", desk_any is not None, str(desk_any))
            check("桌面分类有效", (desk_any or {}).get("category") in
                  ("study", "fun", "neutral", "idle", "unknown"),
                  str((desk_any or {}).get("category")))
            check("娱乐时长字段", "fun_time" in last)
            check("分数范围", 0 <= last.get("score", -1) <= 100, f"score={last.get('score')}")
            check("会话时长推进", last.get("t", 0) > 200, f"t={last.get('t')}s (模拟)")
            check("采样记录", last.get("records", 0) > 200, f"records={last.get('records')}")
            check("目标进度推进", (last.get("goal") or {}).get("progress", 0) > 0.5,
                  f"progress={(last.get('goal') or {}).get('progress')}")
            check("番茄钟周期", (last.get("pomodoro") or {}).get("cycle", 0) >= 1,
                  f"cycle={(last.get('pomodoro') or {}).get('cycle')}")

        etypes = {e.get("etype") for e in events}
        check("状态事件产生", len(events) >= 4, f"收到 {len(events)} 个事件")
        check("他人干扰事件", "extra_face" in etypes, str(sorted(etypes)))
        check("光线不足事件", "low_light" in etypes)
        check("低头提醒事件", "head_down" in etypes)
        check("番茄钟事件", "pomodoro_break" in etypes or "pomodoro_focus" in etypes)
        check("目标达成事件", "goal_reached" in etypes)
        check("娱乐应用提醒事件", "entertainment" in etypes)
        check("回归学习事件", "study_back" in etypes)
        check("表情事件(无聊/困惑)", "bored" in etypes or "confused" in etypes, str(sorted(etypes)))

        print("[4b] 课程章节打点（课程内容对齐）...")
        status, body = http("POST", "/api/session/chapter",
                            payload={"title": "第 3 讲 · 二次函数与图像", "course_pos": 210.0})
        ch1 = json.loads(body)
        check("章节打点(API)", status == 200 and ch1.get("ok") is True and ch1.get("t", -1) >= 0,
              str(ch1))
        status, body = http("POST", "/api/session/chapter", payload={"title": "例题精讲"})
        ch2 = json.loads(body)
        check("章节打点(无视频位置)", status == 200 and ch2.get("ok") is True
              and ch2.get("course_pos") is None, str(ch2))
        status = http_status("POST", "/api/session/chapter")
        check("章节空标题 400", status == 400, f"status={status}")
        status, body = http("GET", "/api/session/chapters")
        chs = json.loads(body)
        check("章节打点列表", status == 200 and chs.get("ok") is True
              and len(chs.get("chapters") or []) == 2, str(chs.get("chapters")))

        print("[5] 结束会话并生成报告 ...")
        status, body = http("POST", "/api/session/stop")
        stop = json.loads(body)
        check("会话正常结束", stop.get("ok") is True)
        summary = stop.get("summary", {})
        check("汇总非空", summary.get("empty") is False)
        check("平均分范围", 0 <= summary.get("avg_score", -1) <= 100,
              f"avg={summary.get('avg_score')}")
        check("时长统计", summary.get("duration", 0) > 200, f"duration={summary.get('duration')}s")
        check("专注片段统计", "segments" in summary and "state_time" in summary)
        check("维度均值", all(k in (summary.get("component_avgs") or {})
                              for k in ("gaze", "head", "stability", "alertness",
                                        "engagement", "expression")))
        check("表情统计字段", all(k in summary for k in ("confusion_avg", "boredom_avg",
                                                         "smile_avg", "expression_time",
                                                         "confused_events")))
        check("表情时长统计", sum((summary.get("expression_time") or {}).values()) > 100,
              str(summary.get("expression_time")))
        check("键鼠统计", summary.get("input_rate_avg", 0) > 0,
              f"input={summary.get('input_rate_avg')}")
        check("风险统计字段", "risk_max" in summary and "risk_avg" in summary
              and "risk_events" in summary,
              f"risk_max={summary.get('risk_max')}")
        # 专注/休息的"会计恒等式"：两者之和应约等于会话总时长。
        # （不写死体量：演示剧本含分心/疲劳段，自适应番茄钟会合法地提前结束专注段）
        dur_s = float(summary.get("duration") or 0)
        study_s = float(summary.get("study_time") or 0)
        break_s = float(summary.get("break_time") or 0)
        check("学习阶段统计", study_s > 30 and break_s > 10
              and abs((study_s + break_s) - dur_s) <= max(30.0, dur_s * 0.25),
              f"study={study_s}s break={break_s}s dur={dur_s}s")
        check("番茄钟汇总", (summary.get("pomodoro") or {}).get("done", 0) >= 1)
        check("目标达成汇总", (summary.get("goal") or {}).get("reached") is True,
              str(summary.get("goal")))
        check("光线统计", summary.get("brightness_min", 255) < 60,
              f"min={summary.get('brightness_min')}")
        check("他人干扰统计", summary.get("extra_face_events", 0) >= 1)
        zones = summary.get("gaze_zones") or {}
        check("视线方位分布", zones.get("down", 0) > 0 and zones.get("center", 0) > 0, str(zones))
        dsum = summary.get("desktop") or {}
        check("桌面活动汇总", bool(dsum) and bool(dsum.get("category_time")),
              str((dsum.get("category_time") or {}).keys()))
        check("桌面娱乐时长", dsum.get("fun_time", 0) > 0, f"fun={dsum.get('fun_time')}")
        check("桌面常用应用", len(dsum.get("top_apps") or []) >= 1)
        check("娱乐事件计数", summary.get("fun_events", 0) >= 1)

        print("[6] 校验报告页面 / CSV / 分析接口 ...")
        status, html = http("GET", f"/report/{sid}")
        check("报告页面 200", status == 200)
        check("报告标题", "慧眸认知" in html)
        check("报告图表(SVG)", html.count("<svg") >= 7, f"svg x{html.count('<svg')}")
        check("智能建议", "智能学习建议" in html)
        check("番茄钟/目标板块", "番茄钟完成" in html and "学习目标达成" in html)
        check("新增图表板块", "视线方位分布" in html and "环境光线曲线" in html)
        check("桌面活动板块", "桌面活动分布" in html)
        check("娱乐时长 KPI", "娱乐应用时长" in html)
        check("新 KPI（困惑/预警/键鼠）", "困惑提醒" in html and "分心预警" in html
              and "键鼠活跃度" in html)
        check("报告版本 v1.5", "慧眸认知 v1.5" in html)
        check("报告含AI教练卡片", "AI 学习教练" in html and "coach-input" in html)
        check("报告含课程低谷定位", "课程低谷定位" in html)
        check("报告引用打点章节", "二次函数与图像" in html and "例题精讲" in html)

        print("[6a] AI 学习教练（离线规则引擎问答）...")
        status, body = http("GET", "/api/coach/status")
        cst = json.loads(body)
        check("教练状态接口", status == 200 and cst.get("engine") in ("llm", "offline")
              and len(cst.get("samples") or []) >= 1, str(cst.get("engine")))
        # v1.6.0 轻量 RAG：search_notes 工具注册 + 本地资料检索可用
        check("教练含资料检索工具", "search_notes" in (cst.get("tools") or []),
              str((cst.get("tools") or [])[-2:]))

        status, body = http("POST", "/api/coach/chat",
                            payload={"question": "我为什么这段时间分心？", "session_id": sid})
        chat1 = json.loads(body)
        ans1 = chat1.get("answer") or ""
        check("教练问答(分心解读)", status == 200 and chat1.get("ok") is True
              and len(ans1) >= 30 and chat1.get("source") in ("llm", "offline"),
              f"source={chat1.get('source')} len={len(ans1)}")
        check("分心解读引用真实数据", "注意力" in ans1 and "分" in ans1,
              (ans1.splitlines() or [""])[0][:56])

        status, body = http("POST", "/api/coach/chat",
                            payload={"question": "和上周比怎么样？", "session_id": sid})
        chat2 = json.loads(body)
        ans2 = chat2.get("answer") or ""
        check("教练问答(周对比)", status == 200 and chat2.get("ok") is True
              and ("7 天" in ans2 or "周" in ans2) and len(ans2) >= 20,
              (ans2.splitlines() or [""])[0][:56])

        status, body = http("POST", "/api/coach/chat",
                            payload={"question": "疲劳情况如何？", "session_id": sid})
        chat3 = json.loads(body)
        check("教练问答(疲劳)", status == 200 and chat3.get("ok") is True
              and "疲劳" in (chat3.get("answer") or ""))

        status, body = http("POST", "/api/coach/chat", payload={"question": "   "})
        check("教练空问题被拒", json.loads(body).get("ok") is False)

        print("[6c] 模型卡片（预测器可解释性）...")
        status, body = http("GET", "/api/model/card")
        mc = json.loads(body)
        check("模型卡片接口", status == 200 and len(mc.get("features") or []) == 10
              and mc.get("source") in ("trained", "heuristic"), str(mc.get("source")))
        check("特征权重字段", all(("label" in f and "w" in f and "heuristic_w" in f)
                                  for f in (mc.get("features") or [])))
        bt = mc.get("backtest_7d") or {}
        check("7 天回测字段", all(k in bt for k in ("sessions", "predictions", "hits",
                                                    "hit_rate", "threshold", "horizon_s")),
              str({k: bt.get(k) for k in ("sessions", "predictions", "hits")}))
        status, html = http("GET", "/model")
        check("模型卡片页", status == 200 and "模型卡片" in html and "特征权重" in html
              and "预警回测" in html)
        # v1.4 新增：双模型选型对比 + 表情自训练分类头
        check("双模型对比字段", "comparison" in mc and "active_arch" in mc
              and "temporal" in mc, str(mc.get("active_arch")))
        check("模型卡片页含选型对比", "双模型选型对比" in html and "时序模型" in html)
        check("模型卡片页含表情分类头", "表情自训练分类头" in html)
        check("表情分类头状态", isinstance(mc.get("expression_head"), dict)
              and "ready" in (mc.get("expression_head") or {}))
        status, body = http("GET", "/api/expression/head")
        eh = json.loads(body)
        check("表情分类头接口", status == 200 and eh.get("ok") is True
              and "ready" in eh, str({k: eh.get(k) for k in ("ready", "source", "samples")}))

        print("[6d] AI 学习评价（会话结束自动生成）...")
        status, body = http("GET", "/api/evaluation/current")
        evc = json.loads(body)
        ev = evc.get("evaluation") or {}
        check("评价接口", status == 200 and evc.get("ok") is True and bool(ev),
              str({k: ev.get(k) for k in ("engine", "total_score", "grade_label")}))
        check("评价六维", len(ev.get("dimensions") or []) == 6,
              str([d.get("label") for d in (ev.get("dimensions") or [])]))
        check("评价维度分数有效", all(0 <= float(d.get("score") or 0) <= 100
                                      for d in (ev.get("dimensions") or [])))
        check("评价有等级与总评", bool(ev.get("grade_label")) and bool(ev.get("headline")))
        check("评价有亮点/问题/建议", bool(ev.get("highlights")) and bool(ev.get("issues"))
              and bool(ev.get("actions")))
        status, body = http("GET", "/api/evaluation")
        evl = json.loads(body)
        check("评价历史接口", status == 200 and evl.get("ok") is True
              and len(evl.get("evaluations") or []) >= 1)
        status, body = http("POST", "/api/evaluation/generate", payload={})
        regen = json.loads(body)
        check("评价重新生成", status == 200 and regen.get("ok") is True
              and bool(regen.get("evaluation")))
        status, body = http("POST", "/api/evaluation/ask",
                            payload={"question": "我为什么容易分心？"})
        ask = json.loads(body)
        check("评价追问", status == 200 and ask.get("ok") is True
              and len(ask.get("answer") or "") > 10)
        status, html = http("GET", "/evaluation")
        check("AI 评价页(静态 Vue 壳)", status == 200 and "AI 学习评价" in html
              and 'type="module"' in html)
        status, body = http("GET", "/api/evaluation")
        check("评价历史接口", status == 200 and sid in body,
              str(json.loads(body).get("ok")))
        status, html = http("GET", f"/report/{sid}")
        check("报告含 AI 学习评价板块", status == 200 and "AI 学习评价" in html
              and "下一步动作" in html)

        status, csv_body = http("GET", f"/api/session/{sid}/export.csv")
        rows = [r for r in csv_body.splitlines() if r.strip()]
        check("CSV 导出", status == 200 and len(rows) > 300, f"{len(rows)} 行")
        check("CSV 新列", "阶段" in csv_body and "环境亮度" in csv_body)
        check("CSV 桌面列", "当前应用" in csv_body and "桌面分类" in csv_body)
        check("CSV v1.3 列", "困惑度" in csv_body and "表情" in csv_body
              and "键鼠频次" in csv_body and "分心风险" in csv_body)

        status, body = http("GET", f"/api/session/{sid}")
        detail = json.loads(body)
        check("汇总接口", status == 200 and detail.get("summary") is not None)

        status, body = http("GET", "/api/analytics/overview")
        over = json.loads(body)
        check("分析接口", status == 200 and len(over.get("daily", [])) == 7)
        check("分析今日数据", (over.get("today") or {}).get("sessions", 0) >= 1)
        check("分析累计会话", (over.get("totals") or {}).get("sessions", 0) >= 1)

        status, html = http("GET", "/analytics")
        check("分析页面(静态 Vue 壳)", status == 200 and "学习画像" in html
              and 'type="module"' in html)
        status, body = http("GET", "/api/achievements")
        check("画像成就板块", status == 200
              and len(json.loads(body).get("badges") or []) >= 8)

        print("[6b] v1.3 新能力（隐私打码 / 演示触发 / 成就 / 日报 / 嵌入页）...")
        status, body = http("GET", "/api/privacy")
        pv = json.loads(body)
        check("隐私状态接口", status == 200 and "privacy" in pv)
        status, body = http("POST", "/api/privacy", payload={"enabled": True, "style": "blur"})
        pv = json.loads(body)
        check("隐私打码开启", pv.get("privacy") is True and pv.get("style") == "blur")
        status, body = http("GET", "/api/health")
        check("隐私状态同步健康检查", json.loads(body).get("privacy") is True)
        status, body = http("POST", "/api/privacy", payload={"enabled": False})
        check("隐私打码关闭", json.loads(body).get("privacy") is False)

        status, body = http("POST", "/api/demo/trigger", payload={"kind": "distracted"})
        trg = json.loads(body)
        check("演示触发(分心)", status == 200 and trg.get("ok") is True
              and trg.get("label") == "分心", str(trg))
        check("演示触发跳转剧本", trg.get("demo_jump") is True)
        status, body = http("GET", "/api/health")
        check("触发状态可见(session.forced)", (json.loads(body).get("session") or {})
              .get("forced") == "distracted")
        status, body = http("POST", "/api/demo/trigger", payload={"kind": "focused"})
        check("恢复正常触发", json.loads(body).get("ok") is True)
        check("非法触发 400", http_status("POST", "/api/demo/trigger") == 400)
        check("非法 kind(数字) 400 而非 500",
              http_status_json("POST", "/api/demo/trigger", {"kind": 123}) == 400)
        check("数组 body 400 而非 500",
              http_status_json("POST", "/api/demo/trigger", []) == 400)

        status, body = http("GET", "/api/achievements")
        ach = json.loads(body)
        check("成就接口", status == 200 and len(ach.get("badges") or []) >= 8, str(ach.get("earned")))
        check("成就结构", all(k in ach for k in ("earned", "total", "streak_days",
                                                 "week", "today_focus_minutes")))
        check("成就已解锁", ach.get("earned", 0) >= 1)

        status, body = http("GET", "/api/report/daily")
        daily = json.loads(body)
        check("日报 JSON", status == 200 and daily.get("sessions", 0) >= 1, str(daily.get("sessions")))
        check("日报文本", "慧眸认知" in (daily.get("text") or "")
              and daily.get("focus_minutes", 0) > 0)

        status, body = http("GET", "/api/notify/status")
        check("通知状态接口", status == 200 and "configured" in json.loads(body))

        status, html = http("GET", "/m")
        check("手机家长端页面", status == 200 and "家长端" in html and "/api/live" in html)
        status, html = http("GET", "/widget")
        check("嵌入卡片页面", status == 200 and "conic-gradient" in html)
        status, html = http("GET", "/embed")
        check("嵌入示例页面", status == 200 and "iframe" in html
              and "分心自动暂停" in html)
        check("embed 章节打点控件", "markChapter" in html and "打点本章" in html)

        check("浏览器插件请求 204", http_status("GET", "/hybridaction/zybTrackerStatisticsAction") == 204)

        check("快照接口(演示应 404)", http_status("GET", "/api/snapshot") == 404)

        status, body = http("POST", "/api/camera/restart")
        check("摄像头重启接口", status == 200 and json.loads(body).get("ok") is False)

        print("[7] 学习小组（创建 -> 成员上报 -> 排行榜 -> 成员端回环加入 -> 退出）...")
        status, body = http("POST", "/api/group/create", payload={"name": "组长甲"})
        gcreate = json.loads(body)
        gc = gcreate.get("code", "")
        check("创建小组", gcreate.get("ok") is True and len(gc) == 4, f"code={gc}")
        status, body = http("GET", "/api/group/current")
        gcur = json.loads(body)
        check("小组角色(组长)", gcur.get("role") == "host" and gcur.get("code") == gc)
        status, body = http("POST", f"/api/group/{gc}/join",
                            payload={"member_id": "e2e-m1", "name": "成员乙"})
        check("成员入组(组长端)", json.loads(body).get("ok") is True)
        status, body = http("POST", f"/api/group/{gc}/report",
                            payload={"member_id": "e2e-m1", "name": "成员乙",
                                     "stats": {"score": 88.5, "state": "专注",
                                               "study_time": 600.0, "fun_time": 30.0}})
        check("成员数值上报", json.loads(body).get("ok") is True)
        status, body = http("GET", f"/api/group/{gc}/board")
        board = json.loads(body)
        members = board.get("members") or []
        check("排行榜成员数", len(members) >= 2, f"{len(members)} 人")
        check("排行榜排序", bool(members) and members[0].get("rank") == 1 and all(
            float(members[i].get("score") or 0) >= float(members[i + 1].get("score") or 0)
            for i in range(len(members) - 1)))
        check("成员分数入库", any(m.get("name") == "成员乙" and m.get("score") == 88.5
                                  for m in members))

        # 周榜/打卡：会话进行中的上报按真实间隔累计当日专注秒数
        status, body = http("POST", f"/api/group/{gc}/report",
                            payload={"member_id": "e2e-m1", "name": "成员乙",
                                     "stats": {"score": 82.0, "state": "专注",
                                               "session_active": True, "demo": True}})
        check("学习中上报(计打卡)", status == 200 and json.loads(body).get("ok") is True)
        status, body = http("GET", f"/api/group/{gc}/board")
        wk = (json.loads(body) or {}).get("week") or {}
        wk_rows = wk.get("rows") or []
        m1w = next((r for r in wk_rows if r.get("member_id") == "e2e-m1"), None)
        check("周榜接口结构", wk.get("days") == 7 and wk.get("checkin_min") == 10.0
              and isinstance(wk_rows, list), str(wk.get("days")))
        check("周榜累计专注", bool(m1w) and m1w.get("week_focus_min", 0) > 0
              and len(m1w.get("days") or []) == 7,
              str(m1w and m1w.get("week_focus_min")))
        check("周榜打卡字段", bool(m1w) and "streak_days" in m1w
              and "checked_in_today" in m1w and m1w.get("checked_in_today") is False,
              str(m1w and {k: m1w.get(k) for k in ("streak_days", "checked_in_today")}))

        # 脏数据上报：score 非数值 / 借 stats 覆盖身份字段，均应被白名单过滤
        status, body = http("POST", f"/api/group/{gc}/report",
                            payload={"member_id": "e2e-m1", "name": "成员乙",
                                     "stats": {"score": "abc", "name": "伪造者",
                                               "rank": 99, "online": False}})
        check("脏数据上报被接受", status == 200 and json.loads(body).get("ok") is True)
        status, body = http("GET", f"/api/group/{gc}/board")
        board2 = json.loads(body)
        m1 = next((m for m in (board2.get("members") or [])
                   if m.get("name") == "成员乙"), None)
        check("脏数据后排行榜不崩", status == 200 and m1 is not None)
        check("非法score归零", bool(m1) and m1.get("score") == 0.0,
              str(m1 and m1.get("score")))
        check("stats不能伪造身份", bool(m1) and isinstance(m1.get("rank"), int)
              and m1.get("online") is not None, str(m1))

        # 畸形输入健壮性：数字昵称/容器 member_id/非对象 body 均不得 500
        check("数字昵称入组不 500", http_status_json(
            "POST", f"/api/group/{gc}/join",
            {"member_id": "e2e-m2", "name": 123}) == 200)
        check("容器 member_id 上报不 500", http_status_json(
            "POST", f"/api/group/{gc}/report",
            {"member_id": ["x"], "name": 123, "stats": "bad"}) in (200, 400, 404))
        check("数组 body 上报 400 而非 500", http_status_json(
            "POST", f"/api/group/{gc}/report", []) == 400)

        status, body = http("GET", "/api/group/discover?timeout=1.2")
        disc = json.loads(body)
        dgroups = disc.get("groups") or []
        mine = [g for g in dgroups if g.get("code") == gc]
        check("附近小组自动发现", status == 200 and disc.get("ok") is True and bool(mine),
              f"{len(dgroups)} 个")
        check("发现结果标记本机(免误加自己)", bool(mine) and mine[0].get("self") is True)

        status, body = http("POST", "/api/group/join",
                            payload={"host": f"127.0.0.1:{PORT}", "code": gc, "name": "成员丙"})
        mjoin = json.loads(body)
        check("成员端加入(回环)", mjoin.get("ok") is True and mjoin.get("role") == "member",
              str(mjoin.get("detail", "")))
        status, body = http("GET", "/api/group/board")
        mboard = json.loads(body)
        check("成员端榜单代理", mboard.get("role") == "member"
              and mboard.get("board") is not None,
              str(mboard.get("error", "")))
        check("成员端可见排名", len((mboard.get("board") or {}).get("members") or []) >= 2)
        check("成员端周榜可见", isinstance(((mboard.get("board") or {}).get("week")
                                            or {}).get("rows"), list))

        status, html = http("GET", "/group")
        check("小组页面", status == 200 and "学习小组" in html)
        check("小组页周榜区块", "本周专注榜" in html and "weekRows" in html)
        check("小组页自动发现入口", "重新扫描附近小组" in html and "高级" in html
              and "组长地址" in html)
        status, html = http("GET", f"/group/{gc}")
        check("小组码直达页面",
              status == 200 and "学习小组" in html
              and 'decodeURIComponent((location.pathname' in html,
              "静态小组页：INIT_CODE 由前端解析 pathname，与路径无关地 200")
        status, html = http("GET", "/group/%3Cimg%20src%3Dx%20onerror%3D%26%2397%3Blert(1)%3E")
        check("小组码路径注入被消毒",
              status == 200 and "<img src=x" not in html.lower()
              and "onerror" not in html.lower()
              and 'decodeURIComponent((location.pathname' in html,
              "静态小组页不再服务端回显小组码，注入向量只作为浏览器路径存在")

        status, body = http("POST", "/api/group/leave")
        check("退出小组", json.loads(body).get("ok") is True)
        status, body = http("GET", "/api/group/current")
        check("退出后无角色", (json.loads(body) or {}).get("role") is None)
        status, body = http("GET", "/api/group/discover?timeout=0.8")
        left_groups = json.loads(body).get("groups") or []
        check("退出后停止广播(不再被扫到)",
              all(g.get("code") != gc for g in left_groups))

        check("favicon 无 404", http_status("GET", "/favicon.ico") in (200, 204))

        print("[7b] 课堂模式（多脸逐人统计 + 教师端分布）...")
        status, body = http("POST", "/api/classroom/start", payload={"seats": 6})
        cb = json.loads(body)
        check("课堂模式启动", status == 200 and cb.get("active") is True
              and cb.get("seats") == 6, str(cb.get("seats")))
        time.sleep(2.5)
        status, body = http("GET", "/api/classroom/board")
        cboard = json.loads(body)
        crows = cboard.get("rows") or []
        check("逐人统计行数", len(crows) == 6, str(len(crows)))
        check("逐人分数与状态", all(0 <= r.get("score", -1) <= 100 for r in crows)
              and all(r.get("state") in ("focused", "normal", "distracted",
                                         "fatigued", "away") for r in crows),
              str([r.get("state") for r in crows]))
        check("班级分布统计", isinstance(cboard.get("distribution"), dict)
              and cboard.get("class_avg") is not None
              and sum(cboard["distribution"].values()) == 6,
              f"avg={cboard.get('class_avg')} dist={cboard.get('distribution')}")
        check("逐人轨迹与镜头位", all(len(r.get("hist") or []) >= 2 for r in crows))
        # v1.6.0 考勤签到：演示模式全员自动签到，含到课率与逐人签到/在场时长
        att = cboard.get("attendance") or {}
        check("考勤签到统计", att.get("arrived") == 6 and att.get("of") == 6
              and att.get("ratio") == 1.0, str(att))
        check("逐人签到字段", all(r.get("first_seen") is not None
                                  and (r.get("present_s") or 0) >= 0 for r in crows))
        status, html = http("GET", "/classroom")
        check("教师端页面", status == 200 and "课堂模式" in html
              and "逐人注意力" in html and "api/classroom" in html)
        check("座位布局视图与签到表", "podium" in html and "seat-row" in html
              and "考勤签到" in html and "attRows" in html)
        status, body = http("GET", "/api/health")
        check("健康检查含课堂状态", (json.loads(body).get("classroom") or {}).get("active") is True)
        status, body = http("POST", "/api/classroom/stop")
        check("课堂模式停止", json.loads(body).get("active") is False)

        print("[7c] 小补强：注意力周报 / 数据大屏 / 快捷键浮层...")
        status, body = http("GET", "/api/weekly")
        wk = json.loads(body)
        check("周报接口", status == 200 and wk.get("ok") is True
              and isinstance(wk.get("week"), dict) and wk["week"].get("minutes") is not None,
              f"week={wk.get('week')}")
        check("周报对比上周", isinstance(wk.get("prev"), dict)
              and wk["prev"].get("minutes") is not None
              and wk.get("delta_minutes") is not None,
              f"prev={wk.get('prev')} delta={wk.get('delta_minutes')}")
        check("周报正文与建议", len(wk.get("sentences") or []) >= 1
              and len(wk.get("tips") or []) >= 1
              and wk.get("streak_days") is not None,
              f"sentences={len(wk.get('sentences') or [])} tips={len(wk.get('tips') or [])}")
        check("周报每日数据", len(wk.get("daily") or []) == 7
              and (wk.get("daily") or [{}])[-1].get("date") is not None)
        status, html = http("GET", "/weekly")
        check("周报页面", status == 200 and "注意力周报" in html
              and "本周总结" in html and "行动建议" in html and "<svg" in html)
        status, html = http("GET", "/screen")
        check("数据大屏页面", status == 200 and "数据大屏" in html
              and 'id="ringFg"' in html and "api/analytics/overview" in html
              and "WebSocket" in html and 'id="events"' in html)

        print("[7d] 子页面顶栏统一（与首页一致的顶部导航）...")
        for path, active in (("/analytics", "/analytics"), ("/reports", "/reports"),
                             ("/model", "/model"), ("/group", "/group"),
                             ("/classroom", "/classroom"), ("/weekly", "/weekly"),
                             ("/m", "/m"), ("/embed", "/embed"), ("/screen", "/screen")):
            status, html = http("GET", path)
            check(f"统一顶栏 {path}", status == 200 and 'class="topnav"' in html
                  and "/static/css/pages.css" in html
                  and f'class="active" href="{active}"' in html,
                  f"status={status}")
        check("子页面顶栏入口完整", all(
            x in html for x in ('href="/analytics"', 'href="/reports"',
                                'href="/group"', 'href="/m"', 'href="/embed"',
                                'href="/classroom"', 'href="/model"',
                                'href="/weekly"', 'href="/screen"')))

        status, html = http("GET", "/reports")
        check("历史报告页(静态 Vue 壳)", status == 200 and "历史报告" in html
              and 'type="module"' in html)
        status, body = http("GET", "/api/reports/list")
        check("报告列表接口", status == 200 and sid in body)
        status, html = http("GET", f"/report/{sid}")
        check("单次报告统一顶栏", status == 200 and 'class="topnav"' in html
              and "/static/css/pages.css" in html)

        status, html = http("GET", "/")
        check("仪表盘页面", status == 200 and "慧眸认知" in html
              and "学习计划" in html and "近 7 天趋势" in html)
        check("紧凑 KPI 条布局", "kpi-strip" in html)
        check("学习计划大卡", "plan-card prominent" in html)
        check("桌面活动展示位", 'id="deskText"' in html)
        check("静态资源新版本", "v=%s" % APP_VERSION in html)
        check("品牌图标(非文字)", "/static/img/logo.svg" in html and ">慧<" not in html)
        check("小组入口", "/group" in html)
        check("顶部导航入口", 'class="topnav"' in html and all(
            x in html for x in ('href="/analytics"', 'href="/reports"',
                                'href="/group"', 'href="/m"', 'href="/embed"',
                                'href="/classroom"', 'href="/model"',
                                'href="/weekly"', 'href="/screen"',
                                'href="/settings"', 'href="/about"')))
        check("答辩快捷键入口", "答辩演示快捷键" in html and "data-demo" in html)
        # 演示面板默认隐藏，由设置页开关控制（v1.5.6）
        check("演示面板默认隐藏", "demo-card hidden" in html)
        check("设置页", (lambda r: r[0] == 200 and "demoPanel" in r[1]
                         and "演示模式" in r[1])(http("GET", "/settings")))
        check("设置页悬浮窗开关", (lambda r: r[0] == 200 and "floatingWidget" in r[1]
                                   and "桌面悬浮窗" in r[1])(http("GET", "/settings")))
        check("关于页", (lambda r: r[0] == 200 and "LHStudio" in r[1]
                         and ("v%s" % APP_VERSION) in r[1]
                         and "HuiMou Cognition" in r[1])(http("GET", "/about")))
        st0 = http("GET", "/api/settings")[1]
        check("设置 API 读取", '"demo_panel"' in st0)
        st1 = http("POST", "/api/settings", payload={"demo_panel": True})[1]
        check("设置 API 写入", '"demo_panel":true' in st1)
        st2 = http("POST", "/api/settings", payload={"demo_panel": False})[1]
        check("设置 API 回写默认", '"demo_panel":false' in st2)
        check("快捷键帮助浮层", 'id="helpModal"' in html and 'id="btnHelp"' in html
              and "help-table" in html and "F1" in html)
        check("隐私打码入口", 'id="btnPrivacy"' in html)
        check("新 KPI 展示位", all(x in html for x in ('id="exprVal"', 'id="riskVal"',
                                                        'id="inputVal"', 'id="forecastBox"')))

        print("[8] 端口占用友好提示（复用主服务器占用的端口启动第二实例）...")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        r2 = subprocess.run(
            [sys.executable, "run.py", "--demo", "--port", str(PORT), "--no-browser"],
            cwd=str(ROOT), capture_output=True, timeout=120, env=env)
        out2 = ((r2.stdout or b"") + (r2.stderr or b"")).decode("utf-8", errors="replace")
        check("端口占用退出码 1", r2.returncode == 1, f"rc={r2.returncode}")
        check("端口占用中文提示", "端口" in out2 and "占用" in out2 and "--port" in out2,
              out2.strip().splitlines()[-1] if out2.strip() else "")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()

    print()
    print(f"== 结果: {len(PASS)} 项通过, {len(FAIL)} 项失败 ==")
    if FAIL:
        print("失败项:")
        for f in FAIL:
            print("  -", f)
        try:
            tail = SERVER_LOG.read_text(encoding="utf-8", errors="replace")[-2000:]
            print(f"--- 服务器日志尾部（{SERVER_LOG}）---")
            print(tail)
        except Exception:
            pass
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
