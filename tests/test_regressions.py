# -*- coding: utf-8 -*-
"""针对性回归测试：P0 逻辑缺陷 + 数据持久化 + 安全/健壮性修复。

无需摄像头、无需网络，直接运行：
    .venv\\Scripts\\python tests\\test_regressions.py

覆盖：
  [1] 视线水平估计不再因左右眼符号相反而抵消（镜像/非镜像几何、单眼验证）
  [2] 专注片段遇长分心会关闭、短间隙可合并（longest_focus_s 不再虚高）
  [3] 启发式分心预测方向正确（好转 -> 低风险，恶化 -> 高风险）
  [4] records 表 yawning/app/app_category 持久化 + 旧库自动迁移
  [5] 小组输入健壮性（非字符串昵称/容器 member_id/历史记录强转）
  [6] /group 小组码消毒（防 HTML 注入到页面 innerHTML）
  [7] 自动校准样本不足时记录失败原因（不再静默失败）
"""
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [PASS] {name} {detail}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} {detail}")


# ------------------------------------------------------------------
# [1] 视线水平估计
# ------------------------------------------------------------------
def eye_pts(mirrored=True, look=0, eye="both", iris_dy=0):
    """合成人脸关键点：look=+1 向用户右侧看；eye 选择只移动哪只眼的虹膜。"""
    pts = np.zeros((478, 2))
    right_shift = look * 4.0 if eye in ("both", "right") else 0.0
    left_shift = look * 4.0 if eye in ("both", "left") else 0.0
    if mirrored:
        pts[33] = (140, 100); pts[133] = (110, 100); pts[159] = (125, 96); pts[145] = (125, 104)
        pts[468] = (125 + right_shift, 100 + iris_dy)
        pts[263] = (60, 100); pts[362] = (90, 100); pts[386] = (75, 96); pts[374] = (75, 104)
        pts[473] = (75 + left_shift, 100 + iris_dy)
    else:
        pts[33] = (60, 100); pts[133] = (90, 100); pts[159] = (75, 96); pts[145] = (75, 104)
        pts[468] = (75 - right_shift, 100 + iris_dy)
        pts[263] = (140, 100); pts[362] = (110, 100); pts[386] = (125, 96); pts[374] = (125, 104)
        pts[473] = (125 - left_shift, 100 + iris_dy)
    return pts


def test_gaze():
    from backend.vision.gaze import compute_gaze
    for mirrored in (True, False):
        tag = "镜像" if mirrored else "原始"
        h0, _ = compute_gaze(eye_pts(mirrored, look=0), None)
        check(f"视线中心≈0({tag})", abs(h0) < 1e-6, f"h={h0:+.4f}")
        hr, _ = compute_gaze(eye_pts(mirrored, look=+1), None)
        hl, _ = compute_gaze(eye_pts(mirrored, look=-1), None)
        check(f"向右看 h>0({tag})", hr > 0.2, f"h={hr:+.3f}")
        check(f"向左看 h<0({tag})", hl < -0.2, f"h={hl:+.3f}")
        # 单眼验证：旧版正是两眼符号相反、求均值抵消
        h_re, _ = compute_gaze(eye_pts(mirrored, look=+1, eye="right"), None)
        h_le, _ = compute_gaze(eye_pts(mirrored, look=+1, eye="left"), None)
        check(f"仅右眼偏移仍向右({tag})", h_re > 0.1, f"h={h_re:+.3f}")
        check(f"仅左眼偏移仍向右({tag})", h_le > 0.1, f"h={h_le:+.3f}")
    _, vup = compute_gaze(eye_pts(True, look=0, iris_dy=-2), None)
    check("虹膜上移 v<0", vup < -0.4, f"v={vup:+.3f}")


# ------------------------------------------------------------------
# [2] 专注片段提取
# ------------------------------------------------------------------
def test_focus_segments():
    from backend.attention.timeseries import extract_focus_segments

    def rec(t, s):
        return {"t": t, "score": s}

    # 20s 专注 + 110s 分心：片段必须只覆盖专注段，不能吞掉分心时间
    recs = [rec(i * 0.5, 90.0 if i < 40 else 30.0) for i in range(260)]
    segs = extract_focus_segments(recs)
    check("长分心后片段关闭", len(segs) == 1 and segs[0]["duration"] <= 20.0,
          str([(s["start"], s["end"], s["duration"]) for s in segs]))

    # 短间隙（2.5s）允许合并为一段
    recs2 = ([rec(i * 0.5, 90.0) for i in range(12)] +
             [rec(6.0 + i * 0.5, 30.0) for i in range(4)] +
             [rec(8.5 + i * 0.5, 90.0) for i in range(12)])
    segs2 = extract_focus_segments(recs2)
    check("短间隙合并为一段", len(segs2) == 1 and segs2[0]["duration"] >= 14.0,
          str([(s["start"], s["end"], s["duration"]) for s in segs2]))

    # 长间隙（>5s）必须分成两段，且不把中间分心算进任一段
    recs3 = ([rec(i * 0.5, 90.0) for i in range(25)] +          # 0~12s
             [rec(12.5 + i * 0.5, 30.0) for i in range(24)] +   # 12.5~24s
             [rec(24.5 + i * 0.5, 90.0) for i in range(42)])    # 24.5~45s
    segs3 = extract_focus_segments(recs3)
    check("长间隙分成两段", len(segs3) == 2, str([(s["start"], s["end"]) for s in segs3]))
    check("两段总时长≈32s(不含分心)",
          len(segs3) == 2 and abs(sum(s["duration"] for s in segs3) - 32.5) < 1.5,
          str([s["duration"] for s in segs3]))


# ------------------------------------------------------------------
# [3] 启发式分心预测方向
# ------------------------------------------------------------------
def test_heuristic_predictor():
    import config as app_config
    from backend.attention import predictor as P

    def rec(t, s):
        return {"t": t, "score": s, "perclos": 0.05, "blink_rate": 16.0,
                "fidget": 0.1, "combined_h": 2.0, "present": True}

    focused = [rec(i * 0.5, 85.0) for i in range(60)]
    declining = [rec(i * 0.5, 90.0 - 1.2 * i) for i in range(60)]   # 90 -> 21
    improving = [rec(i * 0.5, 21.0 + 1.2 * i) for i in range(60)]   # 21 -> 90

    check("启发式权重方向正确(分数/斜率均为负)",
          P.HEURISTIC_W[0] < 0 and P.HEURISTIC_W[2] < 0, str(P.HEURISTIC_W[:3]))

    # 走真实推理路径（无模型时的兜底快照）
    p = object.__new__(P.DistractionPredictor)
    p.cfg = app_config.Config()
    p.model = None
    p.training = False
    p._lock = threading.Lock()

    r_foc = p._risk(P._records_features(focused))
    r_dec = p._risk(P._records_features(declining))
    r_imp = p._risk(P._records_features(improving))
    check("稳定专注 -> 低风险", r_foc < 0.3, f"risk={r_foc:.3f}")
    check("持续恶化 -> 高风险(超预警阈值)", r_dec > 0.65, f"risk={r_dec:.3f}")
    check("恶化风险 > 好转风险",
          r_dec > r_imp and r_imp < 0.3, f"dec={r_dec:.3f} imp={r_imp:.3f}")


# ------------------------------------------------------------------
# [4] 数据持久化 + 旧库迁移
# ------------------------------------------------------------------
def test_storage_persistence():
    import sqlite3
    from backend.storage.session_store import SessionStore

    tmp_dir = Path(tempfile.mkdtemp(prefix="huimou_reg_"))
    try:
        db = tmp_dir / "old.db"
        # 旧版 schema：没有 yawning/app/app_category
        conn = sqlite3.connect(str(db))
        conn.executescript("""
        CREATE TABLE records (session_id TEXT, t REAL, score REAL, state TEXT,
         yaw REAL, pitch REAL, roll REAL, gaze_h REAL, gaze_v REAL, combined_h REAL,
         combined_v REAL, ear REAL, perclos REAL, blink_rate REAL, mar REAL, fidget REAL,
         closeness REAL, present INTEGER, phase TEXT, brightness REAL, extra_faces INTEGER,
         confusion REAL, boredom REAL, smile REAL, expression TEXT, input_rate REAL,
         risk REAL, c_gaze REAL, c_head REAL, c_stability REAL, c_alertness REAL);""")
        conn.commit()
        conn.close()

        st = SessionStore(db)
        cols = {r[1] for r in st._conn.execute("PRAGMA table_info(records)").fetchall()}
        check("旧库自动迁移新增三列",
              {"yawning", "app", "app_category"} <= cols, str(sorted(cols))[:120])

        st.create_session("reg-1", 0.0, "camera")
        st.insert_records("reg-1", [{
            "t": 0.5, "score": 80.0, "present": True, "yawning": True,
            "app": "chrome.exe", "app_category": "fun",
            "components": {"gaze": 0.9, "head": 0.9, "stability": 0.9,
                           "alertness": 0.9, "engagement": 0.9, "expression": 0.9},
        }])
        rec = st.get_records("reg-1")[0]
        check("yawning 落库并读回", rec["yawning"] == 1, str(rec["yawning"]))
        check("app/app_category 落库并读回",
              rec["app"] == "chrome.exe" and rec["app_category"] == "fun",
              f"{rec['app']}/{rec['app_category']}")

        # 预测器训练特征可见 yawning（train/serve 一致性）
        from backend.attention.predictor import _records_features
        rows = [dict(rec, t=i * 0.5) for i in range(10)]
        fv = _records_features(rows)
        check("预测器特征读取 yawning", fv is not None and fv[8] > 0, str(fv[8] if fv else None))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ------------------------------------------------------------------
# [5] 小组输入健壮性
# ------------------------------------------------------------------
def test_group_robustness():
    from backend import group as G

    gs = G.GroupStore()
    code = gs.create(123)                     # 数字昵称不再崩溃
    mid = gs.join(code, {"bad": 1}, 456)      # 容器 member_id + 数字昵称
    check("create/join 接受异常类型", bool(mid) and isinstance(mid, str), repr(mid))
    check("report 接受异常类型",
          gs.report(code, "m1", ["x"], {"score": "abc"}) is True)
    check("report 拒绝容器 member_id", gs.report(code, ["x"], "n", {}) is False)
    b = gs.board(code)
    check("异常类型后排行榜不崩", b is not None and len(b["members"]) >= 2)
    check("数字昵称已转文本", any(m["name"] == "456" for m in b["members"]),
          str([m["name"] for m in b["members"]]))
    check("normalize_host 拒绝非字符串",
          G.normalize_host(123) == "" and G.normalize_host(None) == "")
    check("normalize_host 正常地址",
          G.normalize_host("10.0.0.2:8012/") == "http://10.0.0.2:8012")
    check("sanitize_stats 拒绝非字典", G.sanitize_stats("bad") == {})

    # 发现回复解析：非数字 members/port 不得清空已收集结果（解析级验证）
    check("_finite_float 兜底非数字", G._finite_float("abc", 0) == 0.0
          and G._finite_float("12.5") == 12.5)

    # 历史周榜：异常昵称不再触发 500
    tmp_dir = Path(tempfile.mkdtemp(prefix="huimou_reg_hist_"))
    try:
        hist = G.GroupHistory(tmp_dir / "hist.db")
        hist.record(code, "m1", 123, {"session_active": True, "score": 80.0})
        wk = hist.weekly_board(code)
        check("GroupHistory 接受数字昵称", wk is not None and len(wk.get("rows") or []) >= 1)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ------------------------------------------------------------------
# [6] 小组码消毒（XSS）
# ------------------------------------------------------------------
def test_group_code_xss():
    import io
    import os
    from pathlib import Path

    from backend.api.group import _safe_group_code

    evil = '/group/<img src=x onerror=&#97;lert(1)>'
    safe = _safe_group_code(evil)
    check("消毒后仅保留 ASCII 字母数字", safe.isalnum() and safe.isascii(), repr(safe))
    # 小组页已是 Vue MPA 静态产物：小组码不再服务端注入，
    # 由前端从 location.pathname 解析（浏览器路由本身已过雏编码）
    html_path = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) \
        / "frontend" / "pages" / "group" / "index.html"
    html = io.open(html_path, encoding="utf-8").read()
    check("静态小组页存在", html.strip().startswith("<!DOCTYPE html"))
    check("页面不含注入标签/事件", "<img src=x" not in html.lower()
          and "onerror" not in html.lower())
    check("小组码由前端解析 pathname",
          'decodeURIComponent((location.pathname.split("/").pop()' in html)
    check("小写码转大写", "AB12" in _safe_group_code("ab12") and "ab12" not in _safe_group_code("ab12"))


# ------------------------------------------------------------------
# [7] 自动校准失败反馈
# ------------------------------------------------------------------
def test_calibration_failure():
    import config as app_config
    from backend.vision.analyzer import Analyzer

    cfg = app_config.Config()

    def stub(samples, auto):
        a = object.__new__(Analyzer)
        a.cfg = cfg
        a.calib_samples = samples
        a.calib_auto = auto
        a.calib_active = True
        a.calib_just_finished = False
        a.baseline = {}
        a.calib_failed = False
        a.calib_fail_reason = ""
        a._auto_calib_retry_at = 0.0
        a._save_baseline = lambda: None
        return a

    a = stub([{"gaze_h": 0.0, "gaze_v": 0.0, "yaw": 0.0, "pitch": 0.0,
               "ear": 0.3, "face_h": 100.0}] * 3, auto=True)
    a._finish_calibration()
    check("自动校准样本不足 -> 记录失败原因",
          a.calib_failed is True and "重试" in a.calib_fail_reason, a.calib_fail_reason)
    check("失败后校准窗口关闭", a.calib_active is False and a.calib_just_finished is True)

    a2 = stub([{"gaze_h": 0.0, "gaze_v": 0.0, "yaw": 0.0, "pitch": 0.0,
                "ear": 0.3, "face_h": 100.0}] * 6, auto=True)
    a2._finish_calibration()
    check("样本充足 -> 自动基线写入",
          a2.calib_failed is False and a2.baseline.get("source") == "auto")


def main():
    print("== 慧眸认知 针对性回归测试 ==")
    print("[1] 视线水平估计 ...")
    test_gaze()
    print("[2] 专注片段提取 ...")
    test_focus_segments()
    print("[3] 启发式分心预测方向 ...")
    test_heuristic_predictor()
    print("[4] 数据持久化与旧库迁移 ...")
    test_storage_persistence()
    print("[5] 小组输入健壮性 ...")
    test_group_robustness()
    print("[6] 小组码消毒(XSS) ...")
    test_group_code_xss()
    print("[7] 自动校准失败反馈 ...")
    test_calibration_failure()
    print(f"\n== 结果: {len(PASS)} 通过, {len(FAIL)} 失败 ==")
    if FAIL:
        print("失败项:")
        for name in FAIL:
            print("  -", name)
        return 1
    print("全部通过")
    return 0



def test_all():
    "pytest 统一入口：等价于 python tests/test_regressions.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    sys.exit(main())
