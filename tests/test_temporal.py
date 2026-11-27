# -*- coding: utf-8 -*-
"""慧眸认知 - 时序卷积模型单元测试（纯 numpy，无服务器、无摄像头）

运行：
    .venv\\Scripts\\python tests\\test_temporal.py
"""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.attention import temporal  # noqa: E402

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL.append(name)
        print("  [FAIL] %s %s" % (name, detail))


def synth(n_per_class=90, T=60, F=8, seed=7):
    """合成两类序列：分心类后段分数走低+闭眼升高；专注类平稳高分。"""
    rng = np.random.default_rng(seed)
    X, y = [], []
    for i in range(n_per_class):
        s = np.full((T, F), 0.1)
        s[:, 0] = 0.92 + rng.normal(0, 0.03, T)      # score
        s[:, 2] = 0.4 + rng.normal(0, 0.05, T)       # blink
        s[:, 5] = 0.0
        X.append(s)
        y.append(0.0)
    for i in range(n_per_class):
        s = np.full((T, F), 0.1)
        base = np.linspace(0.95, 0.25, T)            # 分数随时间下滑
        s[:, 0] = base + rng.normal(0, 0.04, T)
        s[:, 1] = np.linspace(0.02, 0.45, T) + rng.normal(0, 0.03, T)   # perclos 升高
        s[:, 4] = np.linspace(0.05, 0.6, T)          # 视线偏离增大
        s[:, 5] = 0.0
        X.append(s)
        y.append(1.0)
    return np.asarray(X), np.asarray(y)


def test_features():
    print("[1] 序列特征构造 ...")
    recs = [{"score": 80, "perclos": 0.1, "blink_rate": 15, "fidget": 0.2,
             "combined_h": 10.0, "present": True, "yawning": False, "phase": "focus",
             "t": i * 0.5} for i in range(20)]
    s = temporal.records_to_series(recs)
    check("序列形状 (60,8)", s is not None and s.shape == (60, 8), str(None if s is None else s.shape))
    check("分数归一化", s is not None and 0.0 <= s[:, 0].max() <= 1.0)
    check("视线偏离归一化", s is not None and s[:, 4].max() <= 45.0 / 45.0 + 1e-9)
    check("过短序列返回 None", temporal.records_to_series(recs[:3]) is None)
    check("空序列返回 None", temporal.records_to_series([]) is None)
    # 缺字段容错
    weird = [{"score": 50, "t": 0}, {"score": 51, "t": 1}, {"score": 52, "t": 2},
             {"score": 53, "t": 3}, {"score": 54, "t": 4}, {"score": 55, "t": 5},
             {"score": 56, "t": 6}, {"score": 57, "t": 7}, {"score": 58, "t": 8}]
    s2 = temporal.records_to_series(weird)
    check("缺字段容错", s2 is not None and s2.shape == (60, 8))


def test_train():
    print("[2] 时序卷积训练与评估 ...")
    X, y = synth()
    m = temporal.TemporalCNN(seed=20261020)
    check("参数量", m.param_count() == 949, str(m.param_count()))
    out = m.fit(X, y, epochs=120, val_split=0.2)
    check("验证准确率 ≥ 0.75", (out.get("val_acc") or 0) >= 0.75, str(out.get("val_acc")))
    check("训练损失下降", (out.get("train_loss") or 9) < 0.7, str(out.get("train_loss")))
    p = m.predict_proba(X)
    check("概率在 [0,1]", float(p.min()) >= 0.0 and float(p.max()) <= 1.0)
    check("两类可分", float(p[y == 1].mean()) > float(p[y == 0].mean()),
          "pos=%.3f neg=%.3f" % (float(p[y == 1].mean()), float(p[y == 0].mean())))
    # 单条推理
    p1 = m.predict_proba(X[0])
    check("单条推理形状", p1.shape == (1,))


def test_determinism_and_serialization():
    print("[3] 确定性与序列化 ...")
    X, y = synth(n_per_class=40)
    m1 = temporal.TemporalCNN(seed=20261020)
    m1.fit(X, y, epochs=25, val_split=0.2)
    m2 = temporal.TemporalCNN(seed=20261020)
    m2.fit(X, y, epochs=25, val_split=0.2)
    check("同种子权重一致", np.allclose(m1.W1, m2.W1) and np.allclose(m1.W3, m2.W3))
    check("概率校准系数一致", abs(m1.calib_a - m2.calib_a) < 1e-9
          and abs(m1.calib_b - m2.calib_b) < 1e-9)
    d = m1.to_json()
    m3 = temporal.TemporalCNN.from_json(d)
    check("to_json/from_json 往返", np.allclose(m3.W1, m1.W1) and np.allclose(m3.b3, m1.b3))
    check("校准系数随权重保存", abs(m3.calib_a - m1.calib_a) < 1e-9)
    check("meta 保留", m3.meta.get("params") == m1.meta.get("params"))


def test_threshold_calibration():
    print("[4] 阈值标定与评估指标 ...")
    rng = np.random.default_rng(3)
    y = np.array([0.0] * 100 + [1.0] * 40)
    probs = np.concatenate([rng.normal(0.2, 0.05, 100), rng.normal(0.8, 0.08, 40)])
    thr = temporal.calibrate_threshold(y, probs, target_far=0.15)
    ev = temporal.evaluate(y, probs, thr)
    check("标定阈值合理", 0.0 < thr <= 1.0, "thr=%.3f" % thr)
    check("虚警率达标", (ev.get("false_alarm_rate") or 1.0) <= 0.16,
          str(ev.get("false_alarm_rate")))
    # 平局概率边界：同分负样本不得因 >= thr 一并入选而突破 target_far
    y_tie = np.array([1.0, 0.0, 0.0, 0.0])
    p_tie = np.array([0.5, 0.5, 0.5, 0.5])
    thr_tie = temporal.calibrate_threshold(y_tie, p_tie, target_far=0.15)
    check("平局概率不越界虚警率", float(((p_tie >= thr_tie) & (y_tie < 0.5)).sum()) / 3.0 <= 0.15,
          "thr_tie=%.3f" % thr_tie)
    check("F1 有值", ev.get("f1") is not None, str(ev.get("f1")))
    empty = temporal.evaluate([], [], 0.65)
    check("空集安全", empty.get("n") == 0 and empty.get("accuracy") is None)


def test_predictor_integration():
    print("[5] 预测器集成（双模型选型）...")
    from backend.attention import predictor as pred_mod
    from backend.storage.session_store import SessionStore

    tmp = Path(tempfile.mkdtemp(prefix="huimou-temporal-"))
    orig_model, orig_temporal = pred_mod.MODEL_PATH, pred_mod.TEMPORAL_PATH
    pred_mod.MODEL_PATH = tmp / "predictor.json"
    pred_mod.TEMPORAL_PATH = tmp / "predictor_temporal.json"
    try:
        import config as app_config
        cfg = app_config.Config()
        cfg.predict_temporal_min_samples = 40
        cfg.predict_temporal_epochs = 30

        # 假 store：两段会话，各 1200 条记录（2Hz），产生足够的独立时间留出样本。
        def make_records(n, distracted_tail):
            out = []
            for i in range(n):
                t = i * 0.5
                if distracted_tail and n * 0.6 <= i < n * 0.9:
                    score, state = 30.0, "distracted"
                else:
                    score, state = 90.0, "focused"
                out.append({"t": t, "score": score, "state": state, "perclos": 0.1,
                            "blink_rate": 15.0, "fidget": 0.1, "combined_h": 2.0,
                            "present": True, "yawning": False, "phase": "focus"})
            return out

        class FakeStore:
            def __init__(self):
                self.sessions = [
                    {"id": "s1", "started_at": 1000.0},
                    {"id": "s2", "started_at": 2000.0},
                ]

            def list_sessions_with_summary(self, n=100):
                return self.sessions

            def get_records(self, sid):
                # 每段 1200 条记录（2Hz ≈ 10 分钟），保证滑窗样本量足够触发训练
                return make_records(1200, distracted_tail=(sid == "s2"))

        store = FakeStore()
        p = pred_mod.DistractionPredictor(cfg)
        p.train_from_store(store)
        card = p.card()
        check("单类训练段不拟合虚假分类器", card.get("source") != "trained", str(card.get("source")))
        comp = card.get("comparison") or {}
        # 连续的单类时间留出不能支持泛化指标；必须跳过选型而非随机切分造出高分。
        check("单类时间留出跳过对比", not comp and card.get("active_arch") == "logistic",
              str(comp))
        check("单类时间留出不训练时序模型", card.get("temporal") is None,
              str(card.get("temporal")))
        check("特征仍是 10 维", len(card.get("features") or []) == 10)
        # 在线推理返回 arch 字段
        res = p.predict(make_records(60, distracted_tail=False))
        check("推理返回 arch 字段", res is not None and "arch" in res,
              str(None if res is None else res.get("arch")))
        check("推理风险在 [0,1]", res is not None and 0.0 <= res["risk"] <= 1.0)
    finally:
        pred_mod.MODEL_PATH, pred_mod.TEMPORAL_PATH = orig_model, orig_temporal
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def main():
    print("== 慧眸认知 时序卷积模型测试（纯 numpy）==")
    test_features()
    test_train()
    test_determinism_and_serialization()
    test_threshold_calibration()
    test_predictor_integration()
    print("\n== 结果: %d 通过, %d 失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败: %s" % f)
        sys.exit(1)
    print("全部通过")



def test_all():
    "pytest 统一入口：等价于 python tests/test_temporal.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    main()
