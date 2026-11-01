# -*- coding: utf-8 -*-
"""慧眸认知 - AI 教练（流式回答 + 学习计划）纯离线测试（v1.11）。

说明：本机 fastapi/starlette 组合要求 httpx 才能构造 TestClient（仓库约定
不新增第三方依赖），因此 HTTP 用例改用「线程内 uvicorn.Server + urllib」
拉起 create_app 实例，思路与 tests/e2e_demo.py 一致，纯标准库 + uvicorn。

测试保证纯离线：启动前 HM_NO_DOTENV=1 屏蔽 .env、清空全部 HM_LLM_* 环
境变量、Config 的 llm_base_url/llm_model 强制置空 —— 绝不发起网络请求；
数据目录整体指向临时目录（测试残留记不得污染真实 data/）。
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- 环境隔离
# ① 屏蔽 .env、清空 LLM 变量（必须发生在 import config / backend 之前）
os.environ["HM_NO_DOTENV"] = "1"
for _k in list(os.environ):
    if _k.startswith("HM_LLM_"):
        os.environ.pop(_k)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# ② 全部数据目录指向临时目录（patch 模块级 config 常量：所有运行时读取点
#    —— session_store / app / coach._plan_path —— 均跟随临时目录）
_TMP = Path(tempfile.mkdtemp(prefix="huimou-coach-test-"))
import config as app_config  # noqa: E402
app_config.DATA_DIR = _TMP / "data"
app_config.REPORT_DIR = _TMP / "reports"
app_config.DB_PATH = app_config.DATA_DIR / "sessions.db"
app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
app_config.REPORT_DIR.mkdir(parents=True, exist_ok=True)

from backend import coach  # noqa: E402
from backend.storage.session_store import SessionStore  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        print("  [PASS] %s %s" % (name, detail))
    else:
        print("  [FAIL] %s %s" % (name, detail))
    (PASS if cond else FAIL).append(name)


def make_summary(**over):
    """构造一份典型会话统计摘要（字段口径与 session_manager 一致）。"""
    base = {
        "empty": False, "duration": 900.0, "avg_score": 78.0, "p50_score": 80.0,
        "max_score": 90.0, "score_std": 6.0, "trend_slope": 0.3,
        "focus_ratio": 0.72, "on_screen_ratio": 0.9, "distracted_ratio": 0.08,
        "perclos_avg": 0.05, "blink_rate_avg": 16.0, "yawn_count": 0,
        "longest_focus_s": 600.0,
        "state_time": {"focused": 640.0, "normal": 180.0, "distracted": 60.0,
                       "fatigued": 10.0, "away": 10.0},
        "distracted_events": 2, "risk_events": 0, "risk_max": 0.0,
        "extra_face_events": 0, "confused_events": 0,
        "low_light_ratio": 0.02, "brightness_avg": 120.0, "input_rate_avg": 30.0,
        "study_time": 820.0, "break_time": 80.0,
        "expression_time": {"confused": 0.0, "bored": 0.0, "happy": 0.0},
        "desktop": {"category_time": {"study": 700.0, "fun": 60.0, "neutral": 140.0},
                    "fun_time": 60.0, "switches": 3,
                    "top_apps": [{"app": "wps", "s": 700.0}]},
        "goal": {"target_s": 900.0, "target_score": 70.0, "achieved_s": 820.0,
                 "ratio": 0.91, "reached": False},
        "events": [],
        "per_minute": [{"minute": 0, "avg_score": 80.0, "distracted_s": 5.0},
                       {"minute": 3, "avg_score": 72.0, "distracted_s": 8.0}],
    }
    base.update(over)
    return base


def seed_sessions(store):
    """造两条已结束会话：今天的 1 段 15 分钟 + 上周的状态较差的对比样本。"""
    rec = {"t": 1.0, "score": 80, "state": "focused", "yaw": 0, "pitch": 0,
           "roll": 0, "gaze_h": 0, "gaze_v": 0, "combined_h": 0, "combined_v": 0,
           "ear": 0.3, "perclos": 0.1, "blink_rate": 15, "mar": 0.1,
           "fidget": 0.1, "closeness": 1.0, "present": 1, "phase": "focus"}
    store.create_session("c-1", time.time() - 300.0, "demo")
    store.insert_records("c-1", [dict(rec), dict(rec, t=2.5, score=75)])
    store.finish_session("c-1", time.time() - 60.0, 900.0, 78.0, make_summary())
    store.create_session("c-2", time.time() - 86400.0 * 7, "demo")
    store.insert_records("c-2", [dict(rec, t=0.5, score=70, state="distracted")])
    store.finish_session("c-2", time.time() - 86400.0 * 7 - 60.0, 600.0, 62.0,
                         make_summary(avg_score=62.0, duration=600.0,
                                      focus_ratio=0.45))


# ---------------------------------------------------------------- 单元用例
def run_units():
    print("[1] coach.answer_stream 离线路径（纯 offline）")
    cfg = app_config.Config()
    cfg.llm_base_url = ""      # 强制纯离线：绝不触碰网络
    cfg.llm_model = ""
    check("engine==offline", coach.engine(cfg) == "offline")

    store = SessionStore()
    seed_sessions(store)
    events = list(coach.answer_stream(store, cfg, "c-1", "和上周比怎么样？"))
    check("事件非空", len(events) > 0, "%d 个" % len(events))
    first = events[0]
    check("首个事件 type=phase", first.get("type") == "phase"
          and first.get("phase") == "thinking")
    texts = "".join(e.get("text") or "" for e in events if e.get("type") == "text")
    final = events[-1]
    check("最后事件 type=final", final.get("type") == "final")
    check("text 增量拼接 == final.answer", texts == final.get("answer"),
          "len=%s" % len(final.get("answer") or ""))
    check("final.source==offline", final.get("source") == "offline")
    check("final.model 为空", final.get("model") == "")
    check("final.tools 为空列表", final.get("tools") == [])
    check("final.answer 非空", bool(final.get("answer")))
    # 规则引擎应引用具体数字（周对比路径给出均分/分钟等）
    check("回答含数字", any(ch.isdigit() for ch in final.get("answer") or ""))

    # 计划单元：规则兜底（engine==offline 必走 _rule_plan）
    plan = coach.generate_plan(store, cfg, "c-1")
    items = plan.get("items") or []
    check("generate_plan 落盘可用", coach.load_plan() == plan)
    check("计划 4-6 条", 4 <= len(items) <= 6, str(len(items)))
    check("计划字段齐全", all(all(k in it for k in ("id", "text", "tag", "done"))
                             for it in items))
    check("计划带数字/文件 id", all(it.get("id").startswith("p") for it in items))
    coach.clear_plan()
    check("clear_plan 后为 None", coach.load_plan() is None)


# ---------------------------------------------------------------- HTTP 用例
def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """线程内 uvicorn.Server（lifespan=off：不启动摄像头等后台任务）。"""

    def __init__(self, app, port):
        import uvicorn
        self.config = uvicorn.Config(app, host="127.0.0.1", port=port,
                                     lifespan="off", log_level="error")
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        for _ in range(200):  # 最多等 20s
            if self.server.started:
                return
            time.sleep(0.1)
        raise AssertionError("uvicorn 未能在 20s 内完成启动")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)


def http(path, data=None, method="GET"):
    """向测试实例发一次 HTTP 请求，返回 (status, body_text)。"""
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    kw = {"method": method}
    if data is not None:
        kw["data"] = json.dumps(data).encode("utf-8")
        kw["headers"] = {"Content-Type": "application/json"}
    req = urllib.request.Request(url, **kw)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def run_http():
    from backend.app import create_app
    cfg = app_config.Config()
    cfg.llm_base_url = ""
    cfg.llm_model = ""
    app = create_app(cfg)
    global PORT
    PORT = free_port()
    server = Server(app, PORT)
    print("[2] POST /api/coach/chat/stream（流式 NDJSON）")
    server.start()
    try:
        status, body = http("/api/coach/chat/stream",
                            {"question": "和上周比怎么样？", "thread_id": "t1"},
                            method="POST")
        check("状态码 200", status == 200, str(status))
        lines = [l for l in body.strip().splitlines() if l.strip()]
        parsed, ok_json = [], True
        for line in lines:
            try:
                parsed.append(json.loads(line))
            except ValueError:
                ok_json = False
        check("每行可 json.loads", ok_json and len(lines) > 0,
              "%d 行" % len(lines))
        final = parsed[-1] if parsed else {}
        check("最后一行 type=final", final.get("type") == "final")
        check("来源 offline", final.get("source") == "offline")

        print("[3] POST /api/coach/plan/generate（LLM 未配置走规则兜底）")
        status, body = http("/api/coach/plan/generate", method="POST")
        d = json.loads(body)
        check("generate ok=True", d.get("ok") is True)
        plan = d.get("plan") or {}
        items = plan.get("items") or []
        check("4-6 条计划", 4 <= len(items) <= 6, str(len(items)))
        check("字段齐全 id/text/tag/done",
              all(all(k in it for k in ("id", "text", "tag", "done"))
                  for it in items))

        print("[4] 计划读改删（GET / PUT / DELETE /api/coach/plan）")
        status, body = http("/api/coach/plan")
        d = json.loads(body)
        check("GET plan 非空", status == 200 and d.get("plan") is not None)
        check("id 与生成版一致",
              [i["id"] for i in (d.get("plan") or {}).get("items") or []]
              == [i["id"] for i in items])
        upd = [dict(it, done=True) for it in items[:1]] + items[1:]
        status, body = http("/api/coach/plan", {"items": upd}, method="PUT")
        d = json.loads(body)
        check("PUT ok=True", d.get("ok") is True)
        got = (http("/api/coach/plan")[1])
        saved = json.loads(got).get("plan") or {}
        first = (saved.get("items") or [{}])[0]
        check("PUT 修改 done 生效", first.get("done") is True)
        status, body = http("/api/coach/plan", method="DELETE")
        check("DELETE ok=True", json.loads(body).get("ok") is True)
        status2, body2 = http("/api/coach/plan")
        check("DELETE 后 GET plan 为 null", json.loads(body2).get("plan") is None)
        # 非法 body 应 400
        bad_status = http("/api/coach/plan", data={"items": []}, method="PUT")[0]
        check("非法 PUT 返回 400", bad_status == 400, str(bad_status))

        print("[5] GET /coach 页面（Vue MPA 构建产物页）")
        has_front = (app_config.STATIC_DIR / "app" / "pages" / "coach" / "index.html").is_file()
        status, body = http("/coach")
        check("页面 200", status == 200, str(status))
        check("包含「慧眸」", "慧眸" in body)
        if has_front:
            # MPA 构建页：检查 Vue 宿主与全站样式链接
            check("构建页含 #app 宿主", 'id="app"' in body)
            check("构建页引 pages.css", "/static/css/pages.css" in body)
        else:
            check("降级页含构建提示", "npm run build" in body)
    finally:
        server.stop()


def main():
    print("== 慧眸认知 AI 教练（流式 + 学习计划）测试 ==")
    print("临时数据目录: %s" % _TMP)
    try:
        run_units()
        run_http()
    finally:
        # 测试 finally 清理：删除测试残留 plan.json 与临时数据目录
        coach.clear_plan()
        import shutil
        shutil.rmtree(_TMP, ignore_errors=True)
        print("已清理测试残留 plan.json / 临时目录 %s" % _TMP)
    print("\n== 结果: %d 通过, %d 失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        print("  失败: %s" % "; ".join(FAIL))
    else:
        print("全部通过")
    return 1 if FAIL else 0



def test_all():
    "pytest 统一入口：等价于 python tests/test_coach_ai.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    sys.exit(main())
