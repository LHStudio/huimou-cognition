# -*- coding: utf-8 -*-
"""原型：时序模型阈值标定实验（训练段时间尾部 + purge，零测试泄漏）。

对比三种口径（同一 purged holdout）：
  A. 现状：threshold=0.5 裸阈值（val_split=0 导致标定被跳过）
  B. 尾部标定 @ config target_far（0.15）
  C. 尾部标定 @ 尾部逻辑回归 FAR（FAR-matching：候选虚警预算对齐基线）

只读实验，不落盘任何模型。
"""
import sys, time, json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np
import config as app_config
from backend.storage.session_store import SessionStore
from backend.attention import temporal
from backend.attention.predictor import DistractionPredictor


def main():
    cfg = app_config.Config()
    store = SessionStore()
    pred = DistractionPredictor(cfg)
    pred2 = DistractionPredictor(cfg)  # 只为了拿 _fit 后的 logistic；避免共享状态

    samples = pred._collect_samples(store)
    print("samples:", len(samples))
    ordered = sorted(samples, key=lambda s: (s[3][0] if s[3] else 0.0,
                                             s[3][1] if s[3] else 0))
    cut = int(len(ordered) * 0.7)
    tr, te = pred._temporal_split(ordered, cut)
    print("train=%d test=%d" % (len(tr), len(te)))
    Xtr = np.asarray([s[2] for s in tr], dtype=np.float64)
    ytr = np.asarray([s[1] for s in tr], dtype=np.float64)
    Xte = np.asarray([s[2] for s in te], dtype=np.float64)
    yte = np.asarray([s[1] for s in te], dtype=np.float64)

    # ---- logistic 基线（和 _fit 相同口径：整个训练段）----
    pred2._fit(samples)   # 训练 logistic + _fit_temporal（旧口径）
    probs_lr_te = pred2._logistic_probs(te)
    thr = float(cfg.predict_risk_warn)
    m_l = temporal.evaluate(yte, probs_lr_te, thr)
    print("logistic: far=%.4f f1=%.4f mcc=%.4f rec=%.4f prec=%.4f" % (
        m_l["false_alarm_rate"], m_l["f1"], m_l["mcc"], m_l["recall"], m_l["precision"]))

    # ---- 时序模型：训练段 head 训练，tail 标定（purge 边界）----
    n = len(tr)
    tail_len = max(40, int(n * 0.2))
    # stride = win/3 个 2Hz 帧 => 窗口步长; purge 覆盖 (window+horizon)*2 秒的帧重叠
    stride_samples = max(1, int(cfg.predict_window_s * 2 / 3))  # win_s*2Hz/3
    support_frames = int((cfg.predict_window_s + cfg.predict_horizon_s) * 2)
    purge_windows = int(np.ceil(support_frames / stride_samples))
    tail_start = n - tail_len
    head_end = tail_start - purge_windows
    print("head=%d tail=%d purge=%d" % (head_end, tail_len, purge_windows))
    head, calib = tr[:head_end], tr[tail_start:]
    Xh = np.asarray([s[2] for s in head], dtype=np.float64)
    yh = np.asarray([s[1] for s in head], dtype=np.float64)
    Xc = np.asarray([s[2] for s in calib], dtype=np.float64)
    yc = np.asarray([s[1] for s in calib], dtype=np.float64)
    print("head pos=%d/%d calib pos=%d/%d" % ((yh > .5).sum(), len(yh), (yc > .5).sum(), len(yc)))

    model = temporal.TemporalCNN(seed=20261020)
    t0 = time.time()
    model.fit(Xh, yh, epochs=int(cfg.predict_temporal_epochs), val_split=0.0,
              target_far=float(cfg.predict_temporal_target_far))
    print("temporal trained %.1fs" % (time.time() - t0))

    # 尾部 Platt + 阈值标定
    def calibrate(logits, labels, target):
        a, b = temporal.fit_platt(logits, labels)
        p = temporal._sigmoid(a * logits + b)
        thr_c = temporal.calibrate_threshold(labels, p, target)
        return a, b, thr_c, p

    logit_c = model._forward(Xc)[0]
    # B: config target
    aB, bB, thrB, pB = calibrate(logit_c, yc, float(cfg.predict_temporal_target_far))
    # C: FAR-matching —— 尾部逻辑回归 FAR
    probs_lr_c = pred2._logistic_probs(calib)
    m_lc = temporal.evaluate(yc, probs_lr_c, thr)
    tail_far_lr = m_lc["false_alarm_rate"]
    print("tail logistic far=%.4f (n=%d pos=%d)" % (tail_far_lr, len(yc), int((yc>.5).sum())))
    aC, bC, thrC, pC = calibrate(logit_c, yc, max(0.01, tail_far_lr))

    # 测试集概率（同一模型，不同校准）
    raw_te = model._forward(Xte)[0]

    def report(tag, a, b, thr_t):
        p = temporal._sigmoid(a * raw_te + b)
        m = temporal.evaluate(yte, p, thr_t)
        print("%s: a=%.3f b=%.3f thr=%.4f -> far=%.4f f1=%.4f mcc=%.4f rec=%.4f prec=%.4f" % (
            tag, a, b, thr_t, m["false_alarm_rate"], m["f1"], m["mcc"], m["recall"], m["precision"]))
        return p, m

    pA, mA = report("A raw0.5  ", 1.0, 0.0, 0.5)
    pB, mB = report("B tgt0.15 ", aB, bB, thrB)
    pC, mC = report("C far-match", aC, bC, thrC)

    # 闸门检查
    limit = m_l["false_alarm_rate"] * 1.5
    for tag, m in [("A", mA), ("B", mB), ("C", mC)]:
        score = 0.5 * m["f1"] + 0.5 * m["mcc"]
        sl = 0.5 * m_l["f1"] + 0.5 * m_l["mcc"]
        print("%s gate: score=%.4f vs base=%.4f (ok=%s) far=%.4f <= limit %.4f (ok=%s) -> %s" % (
            tag, score, sl, score >= sl - 0.02, m["false_alarm_rate"], limit,
            m["false_alarm_rate"] <= limit,
            "PASS" if (score >= sl - 0.02 and m["false_alarm_rate"] <= limit) else "FAIL"))

    # ensemble with C calibration
    p_ens = [(a + b_) / 2.0 for a, b_ in zip(probs_lr_te, pC)]
    m_e = temporal.evaluate(yte, p_ens, thr)
    print("ens@warn-thr: far=%.4f f1=%.4f mcc=%.4f" % (m_e["false_alarm_rate"], m_e["f1"], m_e["mcc"]))


if __name__ == "__main__":
    main()
