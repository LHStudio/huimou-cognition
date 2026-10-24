# -*- coding: utf-8 -*-
"""分心预测预警：双模型架构（逻辑回归 + 时序卷积），无 GPU、零额外依赖。

思路（"分心前 30s 预警"）：
  1. 特征：最近 30 秒（6 维信号）的窗口统计 —— 分数均值/方差/斜率、
     PERCLOS、眨眼率、小动作、视线偏离、离开占比、哈欠、阶段。
  2. 标签：该窗口之后 30 秒内是否出现"分心"（state=distracted 或分数 < 45）。
  3. 训练：每次会话结束后用 SQLite 里的历史记录增量重训（梯度下降 + L2），
     样本不足时退化为人工标定的启发式权重，保证开箱即用。
  4. 推理由 SessionManager 每 2 秒调用一次，风险超阈值即产生 `distraction_risk` 事件。

双模型选型（v1.4 新增）：
  * 逻辑回归（基线）：对窗口做 10 维聚合统计后线性判别；
  * 时序卷积 1D-CNN（backend/attention/temporal.py）：保留逐帧 8 维信号的时序形态；
  * 两者在同一份历史数据上按时间 70/30 切分做回测对比（accuracy/precision/
    recall/F1/虚警率），F1 占优者作为在线推理模型，对比结果写入模型卡片页。
"""
import json
import math
import threading
import time

import numpy as np

import config as app_config
from backend.attention import temporal
from backend.attention import temporal_lstm

MODEL_PATH = app_config.DATA_DIR / "predictor.json"
TEMPORAL_PATH = app_config.DATA_DIR / "predictor_temporal.json"

FEATURES = (
    "score_mean", "score_std", "score_slope", "perclos_mean", "blink_mean",
    "fidget_mean", "gaze_dev_mean", "absent_ratio", "yawn_rate", "phase_break",
)

FEATURE_LABELS = {
    "score_mean": "注意力均分",
    "score_std": "注意力波动",
    "score_slope": "下滑速度",
    "perclos_mean": "闭眼占比",
    "blink_mean": "眨眼频率",
    "fidget_mean": "坐姿波动",
    "gaze_dev_mean": "视线偏离",
    "absent_ratio": "离开画面占比",
    "yawn_rate": "哈欠频次",
    "phase_break": "休息阶段占比",
}

# 启发式兜底权重（原始特征尺度，样本不足时使用）
# 特征 0（分数均值）与 2（分数斜率）为“越高越好”，权重必须为负：
# 越专注/越在好转 -> 分心风险越低。旧版误用正权重，导致好转中的窗口
# 反而被判为高风险（与训练模型符号相反）。
HEURISTIC_W = (-3.2, 0.6, -1.8, 2.6, -0.5, 1.4, 1.6, 1.8, 0.9, 0.3)
HEURISTIC_B = -2.35


def _sigmoid(z):
    if z < -30.0:
        return 0.0
    if z > 30.0:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def _records_features(records):
    """records（2Hz，按时间升序）-> 特征向量；不足返回 None。"""
    n = len(records)
    if n < 8:
        return None
    scores = [float(r.get("score") or 0.0) for r in records]
    mean = sum(scores) / n
    var = sum((s - mean) ** 2 for s in scores) / n
    t0, t1 = float(records[0].get("t") or 0.0), float(records[-1].get("t") or 0.0)
    span_min = (t1 - t0) / 60.0
    half = max(1, n // 2)
    early = sum(scores[:half]) / half
    late = sum(scores[half:]) / max(1, n - half)
    # 时间戳缺失/退化（span≈0）时趋势无意义，置 0 而不是放大 50 倍污染特征
    slope = ((late - early) / span_min / 20.0) if span_min > 1e-3 else 0.0
    perclos = sum(float(r.get("perclos") or 0.0) for r in records) / n
    blink = sum(float(r.get("blink_rate") or 0.0) for r in records) / n
    fidget = sum(float(r.get("fidget") or 0.0) for r in records) / n
    gaze_dev = sum(abs(float(r.get("combined_h") or 0.0)) for r in records) / n / 45.0
    present = sum(1 for r in records if r.get("present")) / n
    break_ratio = sum(1 for r in records if r.get("phase") == "break") / n
    yawn_n = sum(1 for r in records if r.get("yawning"))
    return [
        mean / 100.0,
        math.sqrt(var) / 40.0,
        slope,
        perclos,
        blink / 30.0,
        fidget,
        gaze_dev,
        1.0 - present,
        min(1.0, yawn_n / 3.0),
        break_ratio,
    ]


def _is_distracted(r):
    # score==0.0（长时间离开后 EMA 衰减到 0）是有效低分，不能被 or 误当缺省 100
    sc = r.get("score")
    sc = 100.0 if sc is None else float(sc)
    return r.get("state") == "distracted" or sc < 45.0


class DistractionPredictor:
    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()
        self.model = None            # {w, b, mean, std, samples, pos_rate, accuracy, source, updated_at}
        self.temporal_model = None   # 时序卷积模型（TemporalCNN 实例）
        self.active_arch = "logistic"
        self.training = False
        self._load()

    # ------------------------------------------------------------------
    def _load(self):
        try:
            with open(MODEL_PATH, "r", encoding="utf-8") as f:
                m = json.load(f)
            # 旧格式文件可能缺 mean/std：predict() 会直接下标它们，必须先校验
            if (isinstance(m, dict) and len(m.get("w", [])) == len(FEATURES)
                    and len(m.get("mean", [])) == len(FEATURES)
                    and len(m.get("std", [])) == len(FEATURES)):
                self.model = m
        except Exception:
            self.model = None
        # 时序模型后端按权重文件元信息分发（CNN/LSTM 同一落盘协议，v1.6.1）
        self.temporal_model = temporal_lstm.load_temporal_any(TEMPORAL_PATH)
        comp = (self.model or {}).get("comparison") or {}
        self.active_arch = comp.get("active") or "logistic"

    def _save(self):
        try:
            MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(MODEL_PATH, "w", encoding="utf-8") as f:
                json.dump(self.model, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def status(self):
        m = self.model or {}
        return {
            "ready": True,
            "source": m.get("source", "heuristic"),
            "samples": int(m.get("samples", 0)),
            "accuracy": m.get("accuracy"),
            "pos_rate": m.get("pos_rate"),
            "updated_at": m.get("updated_at"),
            "training": self.training,
            "horizon_s": self.cfg.predict_horizon_s,
        }

    # ------------------------------------------------------------------
    def train_async(self, store):
        t = threading.Thread(target=self.train_from_store, args=(store,),
                             name="huimou-predict-train", daemon=True)
        t.start()

    def train_from_store(self, store):
        """用历史会话记录训练（后台线程调用；失败静默保持旧模型）。"""
        if self.training:
            return
        self.training = True
        try:
            samples = self._collect_samples(store)
            if len(samples) >= self.cfg.predict_min_samples:
                self._fit(samples)
        except Exception:
            pass
        finally:
            self.training = False

    def _collect_samples(self, store):
        """滑动窗口构造样本。窗口 30s、步长 10s、未来 30s 标签。

        样本元素：(x, y, series, order)
            x       10 维聚合特征（逻辑回归用）
            y       未来 30s 是否分心
            series  (T=60, 8) 逐帧特征序列（时序卷积用）
            order   (会话开始时间, 窗口起点) 用于时间切分回测
        """
        win = int(self.cfg.predict_window_s * 2)       # 2Hz
        fut = int(self.cfg.predict_horizon_s * 2)
        stride = max(1, int(win / 3))
        samples = []
        for sess in store.list_sessions_with_summary(200):
            try:
                records = store.get_records(sess["id"])
            except Exception:
                continue
            started = float(sess.get("started_at") or 0.0)
            n = len(records)
            for start in range(0, max(0, n - win - fut + 1), stride):
                window = records[start:start + win]
                future = records[start + win:start + win + fut]
                x = _records_features(window)
                if x is None:
                    continue
                y = 1.0 if any(_is_distracted(r) for r in future) else 0.0
                series = temporal.records_to_series(window)
                if series is None:
                    continue
                samples.append((x, y, series, (started, start)))
        return samples

    def _fit(self, samples):
        import random
        rng = random.Random(20261018)
        rng.shuffle(samples)
        n_feat = len(FEATURES)
        # 标准化参数
        mean = [0.0] * n_feat
        for x, _y, _s, _o in samples:
            for i in range(n_feat):
                mean[i] += x[i]
        mean = [m / len(samples) for m in mean]
        std = [1e-6] * n_feat
        for x, _y, _s, _o in samples:
            for i in range(n_feat):
                std[i] += (x[i] - mean[i]) ** 2
        std = [math.sqrt(s / len(samples)) or 1.0 for s in std]

        xs = [[(x[i] - mean[i]) / std[i] for i in range(n_feat)] for x, _y, _s, _o in samples]
        ys = [y for _x, y, _s, _o in samples]
        pos = sum(ys)
        pos_rate = pos / len(ys)
        # 类别不平衡加权
        w_pos = (len(ys) - pos) / max(1.0, pos * 1.0) if pos > 0 else 1.0
        w_pos = min(6.0, max(1.0, w_pos))
        w = [0.0] * n_feat
        b = 0.0
        lr = 0.25
        l2 = 1e-3
        for _ in range(260):
            gw = [0.0] * n_feat
            gb = 0.0
            for x, y in zip(xs, ys):
                z = b + sum(w[i] * x[i] for i in range(n_feat))
                p = _sigmoid(z)
                err = (p - y) * (w_pos if y > 0.5 else 1.0)
                for i in range(n_feat):
                    gw[i] += err * x[i]
                gb += err
            m = float(len(xs))
            for i in range(n_feat):
                w[i] -= lr * (gw[i] / m + l2 * w[i])
            b -= lr * gb / m

        # 训练集准确率（参考值）
        correct = 0
        for x, y in zip(xs, ys):
            p = _sigmoid(b + sum(w[i] * x[i] for i in range(n_feat)))
            correct += 1 if (p >= 0.5) == (y >= 0.5) else 0
        acc = round(correct / len(xs), 3)

        self.model = {
            "w": [round(v, 6) for v in w],
            "b": round(b, 6),
            "mean": [round(v, 6) for v in mean],
            "std": [round(v, 6) for v in std],
            "samples": len(xs),
            "pos_rate": round(pos_rate, 3),
            "accuracy": acc,
            "source": "trained",
            "updated_at": int(time.time()),
            "features": list(FEATURES),
        }
        # 时序卷积模型 + 双模型回测对比（样本足够时；失败静默保持逻辑回归）
        try:
            self._fit_temporal(samples)
        except Exception:
            pass
        self._save()

    # ------------------------------------------------------------------
    def _logistic_probs(self, xs):
        """用当前逻辑回归模型给 (x, y, series, order) 列表算风险概率。"""
        m = self._model_snapshot()
        w, b = m["w"], m["b"]
        mean = m.get("mean") or [0.0] * len(FEATURES)
        std = m.get("std") or [1.0] * len(FEATURES)
        out = []
        for x, _y, _s, _o in xs:
            z = b
            for i in range(len(FEATURES)):
                z += w[i] * (x[i] - mean[i]) / (std[i] or 1.0)
            out.append(_sigmoid(z))
        return out

    def _fit_temporal(self, samples):
        """训练时序卷积模型，并在同一份数据上与逻辑回归做时间切分回测对比。"""
        min_need = int(getattr(self.cfg, "predict_temporal_min_samples", 120) or 120)
        if len(samples) < min_need:
            return
        # 按时间排序切分：前 70% 训练，后 30% 测试（模拟"未来数据"）
        ordered = sorted(samples, key=lambda s: (s[3][0] if s[3] else 0.0,
                                                 s[3][1] if s[3] else 0))
        cut = max(1, int(len(ordered) * 0.7))
        tr, te = ordered[:cut], ordered[cut:]
        if len(te) < 5 or len(set(s[1] for s in tr)) < 2 or len(set(s[1] for s in te)) < 2:
            # 类别单一时退回随机切分
            import random as _rnd
            shuffled = list(ordered)
            _rnd.Random(20261018).shuffle(shuffled)
            cut = max(1, int(len(shuffled) * 0.7))
            tr, te = shuffled[:cut], shuffled[cut:]
            if len(te) < 2:
                return
        Xtr = np.asarray([s[2] for s in tr], dtype=np.float64)
        ytr = np.asarray([s[1] for s in tr], dtype=np.float64)
        Xte = np.asarray([s[2] for s in te], dtype=np.float64)
        yte = np.asarray([s[1] for s in te], dtype=np.float64)

        backend = str(getattr(self.cfg, "predict_temporal_model", "cnn") or "cnn").lower()
        if backend == "lstm":
            model = temporal_lstm.TemporalLSTM(seed=20261020)
        else:
            model = temporal.TemporalCNN(seed=20261020)
        model.fit(Xtr, ytr, epochs=int(getattr(self.cfg, "predict_temporal_epochs", 160) or 160),
                  val_split=0.15,
                  target_far=float(getattr(self.cfg, "predict_temporal_target_far", 0.15) or 0.15))

        thr = float(self.cfg.predict_risk_warn)
        probs_te = model.predict_proba(Xte)
        probs_lr = self._logistic_probs(te)
        # 时序模型用其验证集标定出的阈值（与逻辑回归同虚警口径对比）
        thr_t = float((model.meta or {}).get("threshold") or thr)
        m_t = temporal.evaluate(yte, probs_te, thr_t)
        m_l = temporal.evaluate(yte, probs_lr, thr)
        # 集成候选：两个模型校准后概率的平均（降低方差、统一尺度）
        probs_ens = [(a + b) / 2.0 for a, b in zip(probs_lr, probs_te)]
        m_e = temporal.evaluate(yte, probs_ens, thr)
        f1_t = m_t.get("f1") or 0.0
        f1_l = m_l.get("f1") or 0.0
        f1_e = m_e.get("f1") or 0.0
        far_t = m_t.get("false_alarm_rate")
        far_l = m_l.get("false_alarm_rate")
        far_e = m_e.get("false_alarm_rate")
        # 选型规则：F1 不低于基线 0.02，且虚警率不超过基线的 1.5 倍（预警系统宁可漏报也不误报）
        far_ok = True
        if far_t is not None and far_l is not None and far_l > 0:
            far_ok = far_t <= far_l * 1.5
        if f1_e >= max(f1_l, f1_t) - 0.02:
            active = "ensemble"
        elif f1_t >= f1_l - 0.02 and far_ok:
            active = "temporal"
        else:
            active = "logistic"
        comparison = {
            "split": "time_70_30",
            "train_samples": int(len(tr)),
            "test_samples": int(len(te)),
            "threshold": thr,
            "temporal_threshold": thr_t,
            "logistic": m_l,
            "temporal": m_t,
            "ensemble": m_e,
            "active": active,
            "rule": "F1 ≥ 基线-0.02 且虚警率 ≤ 基线×1.5；三者同切分对比，取满足条件者",
            "compared_at": int(time.time()),
        }
        self.model["comparison"] = comparison
        self.active_arch = active
        # 落盘时序模型权重
        try:
            TEMPORAL_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(TEMPORAL_PATH, "w", encoding="utf-8") as f:
                json.dump(model.to_json(), f, ensure_ascii=False)
            self.temporal_model = model
        except Exception:
            self.temporal_model = model

    # ------------------------------------------------------------------
    def _model_snapshot(self):
        """训练模型或启发式兜底模型的统一快照（只读）。"""
        with self._lock:
            if self.model:
                return dict(self.model)
        return {
            "w": list(HEURISTIC_W), "b": HEURISTIC_B,
            "mean": [0.0] * len(FEATURES), "std": [1.0] * len(FEATURES),
            "samples": 0, "source": "heuristic", "updated_at": None,
        }

    def _risk(self, x):
        model = self._model_snapshot()
        w, b = model["w"], model["b"]
        mean = model.get("mean") or [0.0] * len(FEATURES)
        std = model.get("std") or [1.0] * len(FEATURES)
        z = b
        for i in range(len(FEATURES)):
            z += w[i] * (x[i] - mean[i]) / (std[i] or 1.0)
        return _sigmoid(z)

    def card(self):
        """模型卡片：特征权重、样本量、准确率与推理参数（答辩展示用）。"""
        m = self._model_snapshot()
        feats = []
        for i, key in enumerate(FEATURES):
            feats.append({
                "key": key,
                "label": FEATURE_LABELS.get(key, key),
                "w": float(m["w"][i]),
                "heuristic_w": float(HEURISTIC_W[i]),
            })
        comparison = m.get("comparison") or None
        temporal_meta = None
        if self.temporal_model is not None:
            tm = dict(self.temporal_model.meta or {})
            tm["arch"] = tm.get("arch") or "conv1d(8->12,k5)-conv1d(12->12,k3)-gap-fc1"
            temporal_meta = tm
        return {
            "source": m.get("source", "heuristic"),
            "trained": m.get("source") == "trained",
            "samples": int(m.get("samples", 0)),
            "pos_rate": m.get("pos_rate"),
            "accuracy": m.get("accuracy"),
            "bias": m.get("b"),
            "updated_at": m.get("updated_at"),
            "training": self.training,
            "window_s": float(self.cfg.predict_window_s),
            "horizon_s": float(self.cfg.predict_horizon_s),
            "interval_s": float(self.cfg.predict_interval_s),
            "warn_threshold": float(self.cfg.predict_risk_warn),
            "high_threshold": float(self.cfg.predict_risk_high),
            "min_samples": int(self.cfg.predict_min_samples),
            "features": feats,
            # ---- 双模型选型（v1.4 新增，不影响上面任何既有字段）----
            "active_arch": comparison.get("active") if comparison else self.active_arch,
            "comparison": comparison,
            "temporal": temporal_meta,
        }

    def backtest(self, store, days=7):
        """近 N 天回测：预警（risk≥阈值）后 horizon 秒内是否真的分心。

        与 predict() 同口径（同窗口/同模型选择/同阈值），用历史记录离线重放：
        active_arch 为 temporal/ensemble 时，逐窗口合成与时序模型一致的风险，
        而不是只回放逻辑回归（否则模型卡片展示的命中率不是在线模型的表现）。
        """
        now = time.time()
        since = now - float(days) * 86400.0
        sessions = [s for s in store.list_sessions_with_summary(200)
                    if s.get("started_at") and float(s["started_at"]) >= since]
        win = int(self.cfg.predict_window_s * 2)          # 2Hz
        step = max(1, win // 2)                           # 15s 步长
        fut = float(self.cfg.predict_horizon_s)
        thr = float(self.cfg.predict_risk_warn)
        use_temporal = (self.active_arch in ("temporal", "ensemble")
                        and self.temporal_model is not None)
        alpha = 0.5 if self.active_arch == "ensemble" else 1.0
        preds = hits = used = 0
        for sess in sessions[:30]:
            try:
                records = store.get_records(sess["id"])
            except Exception:
                continue
            if len(records) < win + 4:
                continue
            used += 1
            for start in range(0, len(records) - win + 1, step):
                window = records[start:start + win]
                x = _records_features(window)
                if x is None:
                    continue
                risk = self._risk(x)
                if use_temporal and risk is not None:
                    series = temporal.records_to_series(window)
                    if series is not None:
                        try:
                            rt = float(self.temporal_model.predict_proba(series)[0])
                            risk = alpha * rt + (1.0 - alpha) * risk
                        except Exception:
                            pass
                if risk is None or risk < thr:
                    continue
                preds += 1
                t_end = float(window[-1].get("t") or 0.0)
                if any(r.get("t") is not None and t_end < float(r["t"]) <= t_end + fut
                       and _is_distracted(r)
                       for r in records[start + win:]):
                    hits += 1
        return {
            "days": int(days),
            "sessions": used,
            "predictions": preds,
            "hits": hits,
            "hit_rate": round(hits / preds, 3) if preds else None,
            "threshold": thr,
            "horizon_s": fut,
            "arch": self.active_arch,
        }

    # ------------------------------------------------------------------
    def predict(self, records):
        """当前会话最近记录 -> {risk, level, model, arch, samples, lead_s, updated_at}。

        records 需为 2Hz 升序；数据不足返回 None。
        arch = temporal | logistic | heuristic —— 在线实际参与推理的模型架构。
        """
        win = int(self.cfg.predict_window_s * 2)
        tail = records[-win:]
        x = _records_features(tail)
        if x is None:
            return None
        model = self._model_snapshot()
        trained = model.get("source") == "trained"
        risk = None
        arch = "heuristic" if not trained else "logistic"
        # 逻辑回归风险（始终可算，作为集成与回退的基础）
        w, b = model["w"], model["b"]
        mean = model.get("mean") or [0.0] * len(FEATURES)
        std = model.get("std") or [1.0] * len(FEATURES)
        z = b
        for i in range(len(FEATURES)):
            z += w[i] * (x[i] - mean[i]) / (std[i] or 1.0)
        risk_lr = _sigmoid(z)
        # 双模型选型：F1 占优者（或集成）参与在线推理
        if trained and self.active_arch in ("temporal", "ensemble") and self.temporal_model is not None:
            series = temporal.records_to_series(tail)
            if series is not None:
                try:
                    risk_t = float(self.temporal_model.predict_proba(series)[0])
                    if self.active_arch == "ensemble":
                        risk = 0.5 * (risk_lr + risk_t)
                        arch = "ensemble"
                    else:
                        risk = risk_t
                        arch = "temporal"
                except Exception:
                    risk = None
        if risk is None:
            risk = risk_lr
            arch = "logistic" if trained else "heuristic"
        level = ("high" if risk >= self.cfg.predict_risk_high
                 else ("medium" if risk >= self.cfg.predict_risk_warn else "low"))
        return {
            "risk": round(risk, 3),
            "level": level,
            "model": model.get("source", "heuristic"),
            "arch": arch,
            "samples": int(model.get("samples", 0)),
            "lead_s": int(self.cfg.predict_horizon_s),
            "updated_at": model.get("updated_at"),
        }
