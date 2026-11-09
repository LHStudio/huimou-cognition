# -*- coding: utf-8 -*-
"""慧眸认知 - LSTM 时序模型单元测试（纯 numpy，无服务器、无摄像头）

运行：
    .venv\\Scripts\\python tests\\test_temporal_lstm.py

覆盖：
  [1] BPTT 梯度有限差分校验（Wx/Wh/Wy 随机抽样若干权重，解析梯度 vs 数值梯度）
  [2] 合成数据训练收敛（分心类时间形态 vs 专注类，验证准确率 ≥ 0.75）
  [3] 概率输出在 (0,1)、确定性（同 seed 同输出）、批量与单条推理一致
  [4] JSON 序列化往返（载入后预测逐位一致）+ 参数量与元信息
  [5] load_temporal_any 分发：lstm arch → TemporalLSTM；cnn arch → TemporalCNN
"""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.attention import temporal  # noqa: E402
from backend.attention import temporal_lstm as tl  # noqa: E402
from backend.attention.temporal import TemporalCNN  # noqa: E402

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
    """与 test_temporal.py 相同的合成两类序列（分心类时间形态下滑）。"""
    rng = np.random.default_rng(seed)
    X, y = [], []
    for i in range(n_per_class):
        s = np.full((T, F), 0.1)
        s[:, 0] = 0.92 + rng.normal(0, 0.03, T)
        s[:, 2] = 0.4 + rng.normal(0, 0.05, T)
        X.append(s)
        y.append(0.0)
    for i in range(n_per_class):
        s = np.full((T, F), 0.1)
        s[:, 0] = np.linspace(0.95, 0.25, T) + rng.normal(0, 0.04, T)
        s[:, 1] = np.linspace(0.02, 0.45, T) + rng.normal(0, 0.03, T)
        s[:, 4] = np.linspace(0.05, 0.6, T)
        X.append(s)
        y.append(1.0)
    return np.asarray(X), np.asarray(y)


def test_gradient():
    """BPTT 梯度有限差分校验：解析梯度与数值梯度相对误差 < 1e-5。"""
    print("[1] BPTT 梯度有限差分校验 ...")
    rng = np.random.default_rng(42)
    N, T, F, H = 3, 12, 8, 6
    X = rng.normal(0.0, 0.5, (N, T, F))
    y = rng.integers(0, 2, N).astype(np.float64)

    def loss_of(model):
        logit, cache = model._forward(X)
        p = tl._sigmoid(logit)
        eps = 1e-12
        return -float(np.mean(y * np.log(p + eps) + (1 - y) * np.log(1 - p + eps)))

    model = tl.TemporalLSTM(seed=99, hidden=H)
    logit, cache = model._forward(X)
    dlogit = (tl._sigmoid(logit) - y) / N
    grads = model._backward(cache, dlogit)
    # grads 顺序与 _params() 一致：[Wx, Wh, b, Wy, by]
    picks_map = [("Wx", 0), ("Wh", 1), ("Wy", 3)]
    ok_all = True
    details = []
    for name, gi in picks_map:
        arr = getattr(model, name)
        g = grads[gi]
        flat = arr.reshape(-1)
        picks = rng.choice(flat.size, size=min(8, flat.size), replace=False)
        eps = 1e-6
        worst = 0.0
        for fi in picks:
            old = flat[fi]
            flat[fi] = old + eps
            lp = loss_of(model)
            flat[fi] = old - eps
            lm = loss_of(model)
            flat[fi] = old
            num = (lp - lm) / (2 * eps)
            ana = g.reshape(-1)[fi]
            denom = max(1.0, abs(num), abs(ana))
            worst = max(worst, abs(num - ana) / denom)
        details.append("%s max_rel=%.2e" % (name, worst))
        ok_all = ok_all and worst < 1e-5
    check("BPTT 梯度与数值梯度一致", ok_all, " ".join(details))


def test_train():
    print("[2] 合成数据训练收敛 ...")
    X, y = synth()
    m = tl.TemporalLSTM(seed=20261020)
    out = m.fit(X, y, epochs=60, val_split=0.2)
    check("验证准确率 ≥ 0.75", (out.get("val_acc") or 0) >= 0.75, str(out.get("val_acc")))
    check("损失下降", (out["history"][0]["loss"] if out.get("history") else 1)
          >= (out.get("train_loss") or 0), str(out.get("train_loss")))
    check("阈值已标定", 0.0 < (m.meta.get("threshold") or 0) <= 1.0,
          str(m.meta.get("threshold")))
    check("Platt 校准已拟合", abs(m.calib_a - 1.0) > 1e-6 or abs(m.calib_b) > 1e-6,
          "a=%s b=%s" % (m.calib_a, m.calib_b))


def test_predict():
    print("[3] 概率输出与确定性 ...")
    X, y = synth(n_per_class=20, seed=11)
    m = tl.TemporalLSTM(seed=5)
    m.fit(X, y, epochs=15, val_split=0.15)
    p1 = m.predict_proba(X)
    p2 = m.predict_proba(X)
    check("概率在 (0,1)", float(p1.min()) > 0 and float(p1.max()) < 1)
    check("确定性（同输入同输出）", bool(np.allclose(p1, p2)))
    single = m.predict_proba(X[0])
    check("单条/批量一致", bool(np.allclose(single[0], p1[0])), str(single[0]))


def test_serialize():
    print("[4] JSON 序列化往返 ...")
    X, y = synth(n_per_class=25, seed=13)
    m = tl.TemporalLSTM(seed=7)
    m.fit(X, y, epochs=10, val_split=0.15)
    d = m.to_json()
    m2 = tl.TemporalLSTM.from_json(d)
    check("往返预测一致", bool(np.allclose(m.predict_proba(X), m2.predict_proba(X))))
    check("参数量一致", m.param_count() == m2.param_count() > 0,
          str(m.param_count()))
    check("arch 元信息", "lstm" in (m.meta.get("arch") or ""), str(m.meta.get("arch")))

    tmp = Path(tempfile.mkdtemp()) / "lstm.json"
    tmp.write_text(m.to_json() and __import__("json").dumps(m.to_json(), ensure_ascii=False),
                   encoding="utf-8")
    loaded = tl.load_temporal_any(tmp)
    check("load_temporal_any 分发 LSTM", isinstance(loaded, tl.TemporalLSTM)
          and bool(np.allclose(m.predict_proba(X), loaded.predict_proba(X))))

    mc = TemporalCNN(seed=7)
    mc.fit(X, y, epochs=5, val_split=0.15)
    tmp2 = Path(tempfile.mkdtemp()) / "cnn.json"
    import json as _json
    tmp2.write_text(_json.dumps(mc.to_json(), ensure_ascii=False), encoding="utf-8")
    loaded2 = tl.load_temporal_any(tmp2)
    check("load_temporal_any 分发 CNN", isinstance(loaded2, TemporalCNN))


def test_predictor_switch():
    print("[5] predictor 后端开关 ...")
    import tempfile
    import config as app_config
    # 关键：把 DATA_DIR 指到临时目录后再导入 predictor，
    # 否则训练会把 LSTM 权重写进仓库的 data/predictor_temporal.json（污染运行时状态）
    app_config.DATA_DIR = Path(tempfile.mkdtemp(prefix="huimou_test_"))
    from backend.attention.predictor import DistractionPredictor, FEATURES
    cfg = app_config.Config()
    cfg.predict_temporal_model = "lstm"
    p = DistractionPredictor(cfg)
    X, y = synth(n_per_class=70, seed=17)     # 140 条 ≥ min_samples(120)，确保进入训练
    # 真实样本结构：(十维聚合特征, 标签, 时序序列 (T,8), (会话序号, 墙钟))
    samples = []
    for i in range(len(X)):
        x10 = [float(np.mean(X[i][:, 0])), float(np.std(X[i][:, 0])),
               float(X[i][-1, 0] - X[i][0, 0]), float(np.mean(X[i][:, 1])),
               float(np.mean(X[i][:, 2])), float(np.mean(X[i][:, 3])),
               float(np.mean(X[i][:, 4])), float(np.mean(X[i][:, 5])),
               float(np.mean(X[i][:, 6])), float(np.mean(X[i][:, 7]))]
        assert len(x10) == len(FEATURES)
        # 按真实类别交错排序，两个时间会话都包含两类且标签仍与特征对应。
        label = float(i % 2)
        class_index = i // 2 + (70 if label else 0)
        session_id = 1.0 if i < 70 else 2.0
        samples.append((x10, label, X[class_index], (session_id, i)))
    # 走真实训练顺序：先逻辑回归（建立 self.model），再时序对比
    p._fit(samples)
    p._fit_temporal(samples)
    comp = (p.model or {}).get("comparison") or {}
    check("LSTM 训练后 temporal_model 为 LSTM 实例",
          isinstance(p.temporal_model, tl.TemporalLSTM), type(p.temporal_model).__name__)
    check("arch 为 lstm", "lstm" in (p.temporal_model.meta.get("arch") or ""),
          str(p.temporal_model.meta.get("arch")))
    check("选型结果有效", comp.get("active") in ("logistic", "temporal", "ensemble"),
          str(comp.get("active")))


def main():
    test_gradient()
    test_train()
    test_predict()
    test_serialize()
    test_predictor_switch()
    print()
    print("== 结果: %d 项通过, %d 项失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项:")
        for f in FAIL:
            print("  -", f)
        return 1
    print("全部通过")
    return 0


def test_all():
    """pytest 统一入口：等价于 `python tests/test_temporal_lstm.py`。"""
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"


if __name__ == "__main__":
    sys.exit(main())
