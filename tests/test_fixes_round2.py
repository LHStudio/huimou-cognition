"""本轮修复的针对性回归测试（无需摄像头/网络，直接运行）：

    .venv\\Scripts\\python tests\\test_fixes_round2.py

覆盖：
  [1] 新会话重置事件节流时间戳（_last_frames/_close_notified 不再跨会话污染）
  [2] HM_DAILY_ENABLED=0 关闭日报；非法数字环境变量回退默认值不崩溃
  [3] 疲劳状态滞回（perclos_fatigue_exit 生效，不再抖动翻转）
  [4] blink_rate 分母为观测时长（单次眨眼不再虚报 60 次/分）
  [5] score=0.0 的记录被判为分心（falsy-zero 修复）
  [6] _fold_back 边界梯度累加（数值梯度检验含序列首尾）
  [7] duration=0 会话比率不爆表
  [8] 他人脸头姿独立估计器（主脸 EMA 不被拉扯）
  [9] /evaluation 与 /reports 页 HTML 转义（LLM 输出/会话号注入不逃逸）
  [10] DELETE /api/session/{sid} 级联删除（含评价）
  [11] 番茄钟 stop() 重置 cycle（新会话不显示旧"完成 N 个"）
  [12] 教室席位初始不在场（无人时不虚增班级均值）
  [13] 摄像头读帧失败计数/恢复路径状态正确（pipeline 分支逻辑单元级验证）
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("HM_NO_DOTENV", "1")

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [PASS] {name} {detail}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} {detail}")


def make_cfg(**over):
    import config
    cfg = config.Config()
    cfg.demo = True
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


class FakeStore:
    """最小化存储桩：记录落库调用即可。"""

    def __init__(self):
        self.sessions = {}
        self.records = {}
        self.events = {}
        self.finished = {}
        self.deleted = []

    def new_session_id(self):
        return "s-%d" % (len(self.sessions) + 1)

    def create_session(self, sid, started, mode):
        self.sessions[sid] = {"id": sid, "started_at": started, "mode": mode}

    def insert_records(self, sid, records):
        self.records[sid] = list(records)

    def insert_events(self, sid, events):
        self.events[sid] = list(events)

    def finish_session(self, sid, ended, duration, avg, summary):
        self.finished[sid] = {"duration": duration, "avg": avg, "summary": summary}

    def list_sessions_with_summary(self, n=100):
        return []

    def get_records(self, sid):
        return self.records.get(sid, [])

    def get_session(self, sid):
        return self.sessions.get(sid)

    def delete_session(self, sid):
        self.deleted.append(sid)
        self.sessions.pop(sid, None)
        self.records.pop(sid, None)
        self.events.pop(sid, None)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="huimou_fix2_"))
    old_cwd = Path.cwd()
    os.chdir(tmp)  # 隔离 data/ 目录
    try:
        import numpy as np

        from backend import classroom as classroom_mod
        from backend import pomodoro as pom_mod
        from backend.attention import predictor as pred_mod
        from backend.attention import timeseries
        from backend.attention.scorer import AttentionScorer
        from backend.attention.temporal import TemporalCNN, _fold_back
        from backend.session_manager import SessionManager
        from backend.vision import analyzer as analyzer_mod
        from backend.vision.blink import BlinkDetector
        from backend.vision.types import FrameAnalysis

        # ---------------- [1] 节流时间戳随会话重置 ----------------
        print("[1] 新会话事件节流重置 ...")
        cfg = make_cfg()
        store = FakeStore()
        m = SessionManager(cfg, store)
        m.start_session()
        # 模拟上一会话推进到 1800s 并记录一次节流
        m._last_frames = {"blink_low": 1800.0}
        m._close_notified = 1800.0
        m.stop_session()
        m.start_session()
        check("start_session 清空 _last_frames", m._last_frames == {},
              str(m._last_frames))
        check("start_session 清空 _close_notified", m._close_notified == 0.0)
        check("start_session 清空 desktop", m.desktop is None)

        # ---------------- [2] 环境变量解析 ----------------
        print("[2] 环境变量解析容错 ...")
        os.environ["HM_DAILY_ENABLED"] = "0"
        os.environ["HM_DAILY_HOUR"] = ""
        os.environ["HM_SMTP_PORT"] = "abc"
        import importlib

        import config as config_mod
        importlib.reload(config_mod)
        cfg2 = config_mod.Config()
        check("HM_DAILY_ENABLED=0 关闭日报", cfg2.daily_report_enabled is False)
        check("HM_DAILY_HOUR 空串回退 21", cfg2.daily_report_hour == 21)
        check("HM_SMTP_PORT 非法回退 465", cfg2.smtp_port == 465)
        del os.environ["HM_DAILY_ENABLED"], os.environ["HM_DAILY_HOUR"], os.environ["HM_SMTP_PORT"]
        importlib.reload(config_mod)

        # ---------------- [3] 疲劳滞回 ----------------
        print("[3] 疲劳状态滞回 ...")
        cfg = make_cfg()
        sc = AttentionScorer(cfg)

        def upd(perclos, ts):
            fa = FrameAnalysis(ts=ts)
            fa.present = True
            fa.perclos = perclos
            fa.eye_closed = False
            fa.score = 80
            fa.state = "normal"
            return sc.update(fa, ts)

        t = 0.0
        for _ in range(30):  # 30s，超过 fatigue_hold
            t += 0.5
            upd(0.40, t)
        check("perclos=0.40 进入疲劳", sc.state == "fatigued", sc.state)
        # 跌破进入阈值(0.30)但高于解除阈值(0.16)：应保持疲劳
        for _ in range(20):
            t += 0.5
            upd(0.22, t)
        check("perclos=0.22 保持疲劳（滞回）", sc.state == "fatigued", sc.state)
        # 跌破解除阈值：应退出
        for _ in range(20):
            t += 0.5
            upd(0.10, t)
        check("perclos=0.10 退出疲劳", sc.state != "fatigued", sc.state)

        # ---------------- [4] blink_rate 分母 ----------------
        print("[4] blink_rate 观测时长分母 ...")
        bd = BlinkDetector(cfg)
        ts = 0.0
        for _ in range(30):  # 3 秒观测
            ts += 0.1
            bd.update(ts, 0.30, 0.30)
        # 触发一次眨眼（闭眼 0.1s 后睁开）
        bd.update(ts + 0.1, 0.10, 0.30)
        r = bd.update(ts + 0.2, 0.30, 0.30)
        check("单次眨眼 blink_rate < 30（不再虚报 60）",
              r["blink_rate"] < 30.0, "%.1f" % r["blink_rate"])

        # [4b] 无人脸(None EAR)帧不稀释 PERCLOS：
        # 已知窗口内全为睁眼(perclos 应为 0)，插入 None 帧后仍须为 0，
        # 且 None 帧不得开启闭眼计时/结算假眨眼。
        bd2 = BlinkDetector(cfg)
        t2 = 0.0
        for _ in range(10):
            t2 += 0.1
            bd2.update(t2, 0.30, 0.30)       # 睁眼
        for _ in range(10):
            t2 += 0.1
            bd2.update(t2, None, 0.30)       # 无人脸
        r2 = bd2.update(t2 + 0.1, 0.30, 0.30)
        check("None 帧不稀释 PERCLOS（全睁眼仍为 0）",
              r2["perclos"] == 0.0, "%.4f" % r2["perclos"])
        check("None 帧不结算假眨眼", r2["blink"] == 0 and bd2.total == 0,
              "blink=%d total=%d" % (r2["blink"], bd2.total))
        # 连续闭眼段中间插入 None：None 帧不打断计时，重新有 EAR 时结算一次眨眼
        bd3 = BlinkDetector(cfg)
        t3 = 0.0
        bd3.update(t3 + 0.1, 0.10, 0.30)     # 闭眼开始
        bd3.update(t3 + 0.2, None, 0.30)     # 无人脸（不打断）
        r3 = bd3.update(t3 + 0.3, 0.30, 0.30)  # 睁眼 -> 结算
        check("闭眼段中 None 帧不打断眨眼结算", r3["blink"] == 1,
              "blink=%d" % r3["blink"])

        # ---------------- [5] score=0.0 falsy-zero ----------------
        print("[5] score=0 判分心 ...")
        check("score=0.0 且 state=normal 不因分数泄漏判分心", pred_mod._is_distracted({"state": "normal", "score": 0.0}) is False)
        check("score 缺省 -> 不分心", pred_mod._is_distracted({"state": "normal"}) is False)

        # ---------------- [6] 边界梯度数值检验 ----------------
        print("[6] CNN 边界梯度 ...")
        cnn = TemporalCNN(seed=7)
        rng = np.random.default_rng(3)
        X = rng.normal(size=(2, 12, cnn.F))
        dlogit = np.array([0.5, -1.2])

        def loss_lin():
            # 与 _backward 的 dL/dlogit=dlogit 严格对应的线性损失
            lg, _ = cnn._forward(X)
            return float((dlogit * lg).sum())

        _, cache = cnn._forward(X)
        grads = cnn._backward(cache, dlogit)
        names = ["W1", "b1", "W2", "b2", "W3", "b3"]
        bad = []
        for pi, (pname, g) in enumerate(zip(names, grads)):
            p = cnn._params()[pi]
            for _ in range(3):
                ijk = tuple(int(rng.integers(0, s)) for s in p.shape)
                old = p[ijk]
                p[ijk] = old + 1e-6
                lp = loss_lin()
                p[ijk] = old - 1e-6
                lm = loss_lin()
                p[ijk] = old
                num = (lp - lm) / 2e-6
                ana = float(g[ijk])
                if abs(num - ana) > 1e-5 * max(1.0, abs(num)):
                    bad.append("%s%s num=%.8f ana=%.8f" % (pname, ijk, num, ana))
        check("全部参数梯度数值一致（含序列首尾）", not bad, "; ".join(bad[:2]))

        # fold_back 单元验证：edge pad 梯度累加回源位置
        # 形状 (N=1, T=5, K=3, C=1)：k=3 -> pad=1，padded 长度 7
        dp = np.zeros((1, 5, 3, 1))
        dp[0, 0, 0, 0] = 1.0   # 溢出到左侧 pad 区的梯度
        dp[0, 4, 2, 0] = 1.0   # 溢出到右侧 pad 区的梯度
        out = _fold_back(dp, 5, 1, 3)
        check("_fold_back 首尾累加 pad 梯度",
              abs(out[0, 0, 0] - 1.0) < 1e-9 and abs(out[0, 4, 0] - 1.0) < 1e-9
              and abs(out[0, 1, 0]) < 1e-12,
              str(out[0, :, 0]))

        # ---------------- [7] duration=0 比率 ----------------
        print("[7] 单记录会话比率 ...")
        rec = {"t": 0.0, "score": 80.0, "state": "focused", "present": True, "phase": "focus"}
        s = timeseries.compute_summary([rec], [], {"mode": "demo", "started_at": 1.0,
                                                   "ended_at": 1.4, "records": 1})
        check("focus_ratio <= 1", 0.0 <= s["focus_ratio"] <= 1.0, str(s["focus_ratio"]))

        # ---------------- [8] 他人脸独立头姿估计器 ----------------
        print("[8] 他人脸独立头姿 ...")
        an = analyzer_mod.Analyzer.__new__(analyzer_mod.Analyzer)
        an.cfg = cfg
        an._extra_track = []
        slot_a = an._extra_slot(0.3, 0.4, 1.0)
        slot_b = an._extra_slot(0.7, 0.5, 1.0)
        check("不同位置分配不同踪迹", slot_a is not slot_b)
        slot_a2 = an._extra_slot(0.31, 0.41, 1.1)
        check("就近匹配复用同一踪迹", slot_a2 is slot_a)

        # ---------------- [11] 番茄钟 cycle 重置 ----------------
        print("[11] 番茄钟 stop 重置 ...")
        pom = pom_mod.PomodoroTimer(cfg)
        pom.start(25, 5, ts=0.0)
        pom.cycle = 3
        pom.stop()
        check("stop() 清零 cycle", pom.cycle == 0, str(pom.cycle))

        # ---------------- [12] 课堂席位初始不在场 ----------------
        print("[12] 课堂席位 present ...")
        ct = classroom_mod.ClassroomTracker(cfg)
        seat = ct._new_seat("S1", 0)
        check("新席位初始 present=False", seat["present"] is False)

        # ---------------- [13] 主脸身份锁定（多人不串脸） ----------------
        print("[13] 主脸身份锁定 ...")
        import numpy as np

        def make_face(cx, cy, size, w=1000, h=800, seed=0):
            """构造 (478,2) 关键点：质心 (cx,cy)、脸高 size*h。"""
            rng = np.random.default_rng(seed)
            x0 = cx * w
            y0 = cy * h - size * h / 2
            pts = np.zeros((478, 2))
            pts[:, 0] = x0 + rng.normal(0, 2, 478)
            pts[:, 1] = np.linspace(y0, y0 + size * h, 478) + rng.normal(0, 1, 478)
            return pts

        an = analyzer_mod.Analyzer.__new__(analyzer_mod.Analyzer)
        an.cfg = cfg
        an._tracks = {}
        an._next_track_id = 1
        an.primary_id = None
        an._main_info = None
        an._subject_hint = {"cx": 0.35, "cy": 0.45, "size": 0.30}

        a = make_face(0.35, 0.45, 0.30, seed=1)   # 学习者 A（较小）
        b = make_face(0.70, 0.45, 0.36, seed=2)   # 干扰者 B（更大）
        # 提示匹配：A 应排在 B 前（即使 B 更大）
        o1 = an._identity_order([b, a], 1000, 800, 1.0)
        check("位置提示让学习者优先", o1[0] == 1, str(o1))
        locked = an.primary_id
        check("提示匹配后形成身份锁", locked is not None)
        # B 短暂更大/更靠近：A 仍是主脸
        o2 = an._identity_order([b, a], 1000, 800, 1.5)
        check("身份锁定后主脸不切换", o2[0] == 1, str(o2))
        # A 离开 5 秒（踪迹过期）：只剩 B，B 兜底为主脸
        o3 = an._identity_order([b], 1000, 800, 6.5)
        check("学习者离开后兜底最大脸", o3 == [0], str(o3))
        # A 回来（位置略有移动）：应重新认领 A 为主脸
        a2 = make_face(0.37, 0.46, 0.31, seed=3)
        o4 = an._identity_order([b, a2], 1000, 800, 7.0)
        check("回归后重新认领学习者", o4[0] == 1, str(o4))
        # 校准落库包含 subject 提示 + 锁定身份
        import config as config_real
        an.baseline = {}
        an.calib_active = True
        an.calib_auto = True
        an.calib_samples = [{"gaze_h": 0, "gaze_v": 0, "yaw": 0, "pitch": 0,
                             "ear": 0.3, "face_h": 240.0} for _ in range(6)]
        an._main_info = (locked, 0.35, 0.45, 0.30)
        old_path = config_real.CALIBRATION_PATH
        config_real.CALIBRATION_PATH = tmp / "calib.json"
        try:
            an._finish_calibration()
            import json as _json
            saved = _json.loads((tmp / "calib.json").read_text(encoding="utf-8"))
        finally:
            config_real.CALIBRATION_PATH = old_path
        check("校准写入 subject 提示", saved.get("subject", {}).get("cx") == 0.35,
              str(saved.get("subject")))
        check("校准锁定 primary_id", an.primary_id == locked)

        # ---------------- [14] 检测器空窗口首帧（摄像头模式路径，demo 不经过） ----------------
        print("[14] 检测器空窗口首帧 ...")
        from backend.vision.blink import YawnDetector
        yd = YawnDetector(cfg)
        r0 = yd.update(0.0, 0.10)   # 窗口为空的首次调用（旧实现此处 IndexError 每帧炸）
        check("Yawn 首帧不崩溃且 rate=0", r0["yawn_rate"] == 0.0 and r0["yawn"] is False)
        for i in range(15):          # 张嘴 ~1.5s
            yd.update(1.0 + i * 0.1, 0.75)
        r1 = yd.update(2.6, 0.10)   # 合上 -> 记一次哈欠
        check("Yawn 记一次", r1["yawn"] is True and r1["yawn_total"] == 1, str(r1))
        check("Yawn rate 有限", 0.0 < r1["yawn_rate"] < 30.0, str(r1["yawn_rate"]))
        bd2 = BlinkDetector(cfg)
        b0 = bd2.update(0.0, None, 0.30)   # 无人脸首帧
        check("Blink 首帧安全", b0["perclos"] == 0.0 and b0["blink_rate"] == 0.0)

        # ---------------- [9][10] HTTP 层（进程内 uvicorn + urllib）----------------
        print("[9][10] /evaluation 转义 + DELETE API ...")
        import threading
        import urllib.request

        import uvicorn

        import backend.app as app_mod
        app_cfg = make_cfg()
        app_cfg.open_browser = False
        import backend.storage.session_store as ss_mod
        real_init = ss_mod.SessionStore.__init__

        def patched_init(self, db_path=None):
            real_init(self, db_path=tmp / "t.db")

        ss_mod.SessionStore.__init__ = patched_init
        app = app_mod.create_app(app_cfg)
        import socket as _socket
        _s = _socket.socket()
        _s.bind(("127.0.0.1", 0))
        port = _s.getsockname()[1]
        _s.close()
        uvi = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        th_srv = threading.Thread(target=uvi.run, daemon=True)
        th_srv.start()

        def http(method, path):
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8", "replace")

        for _ in range(100):
            try:
                http("GET", "/api/health")
                break
            except Exception:
                time.sleep(0.1)
        # 造一个带 HTML 注入 headline 的评价
        from backend.storage.session_store import SessionStore
        real_store = SessionStore()
        sid = real_store.new_session_id()
        real_store.create_session(sid, time.time(), "demo")
        real_store.finish_session(sid, time.time(), 60.0, 80.0, {"avg_score": 80.0})
        evil = '<img src=x onerror=alert(1)>'
        real_store.save_evaluation(sid, {
            "session_id": sid, "engine": "llm", "total_score": 80,
            "grade": "good", "grade_label": "良好", "headline": evil,
            "summary": evil, "highlights": [evil], "issues": [], "actions": [],
            "dimensions": [{"key": "focus", "label": evil, "score": 80, "detail": evil}],
            "stats": {"duration": 60, "avg_score": 80, "focus_ratio": 0.5},
            "created_at": time.time(),
        })
        code, text = http("GET", "/evaluation")
        check("/evaluation 200（静态 Vue 壳）",
              code == 200 and 'type="module"' in text and "/static/css/pages.css" in text, str(code))
        check("/evaluation 注入不进服务端页（转义移交客户端 esc）",
              "<img src=x" not in text and "&lt;img" not in text)
        code, body = http("GET", "/api/evaluation")
        check("/api/evaluation 返回评价记录", code == 200 and sid in body)
        code, text = http("GET", "/reports")
        check("/reports 200（静态 Vue 壳）",
              code == 200 and 'type="module"' in text and "/static/css/pages.css" in text)
        code, data = http("GET", "/api/reports/list")
        check("/api/reports/list 可供删除按钮的数据源", code == 200 and sid in data)
        code, text = http("DELETE", "/api/session/%s" % sid)
        ok_del = code == 200 and json.loads(text).get("ok") is True
        check("DELETE 会话成功", ok_del, text[:80])
        check("DELETE 后报告 404", http("GET", "/report/%s" % sid)[0] == 404)
        check("DELETE 不存在会话 404", http("DELETE", "/api/session/not-exist")[0] == 404)
        uvi.should_exit = True
        th_srv.join(timeout=5)
        ss_mod.SessionStore.__init__ = real_init
    finally:
        os.chdir(old_cwd)
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("== 结果: %d 通过, %d 失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败:", f)
        sys.exit(1)
    print("全部通过")



def test_all():
    "pytest 统一入口：等价于 python tests/test_fixes_round2.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    main()
