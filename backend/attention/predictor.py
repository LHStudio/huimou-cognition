"""分心预测预警：双模型架构（逻辑回归 + 时序卷积），无 GPU、零额外依赖。

思路（"分心前 15s 预警"，v1.9 起提前量 30s→15s）：
  1. 特征：最近 30 秒（6 维信号）的窗口统计 —— 分数均值/方差/斜率、
     PERCLOS、眨眼率、小动作、视线偏离、离开占比、哈欠、阶段。
  2. 标签：该窗口之后 15 秒内是否出现"分心"（默认仅 state=distracted；
     不再混入 score<45 —— 分数本身就是特征第 1 维，混入标签构成标签泄漏，
     模型只需学"分数低→分数还低"就能拿到虚假的 100% 召回，v1.9 修正）。
  3. 训练：每次会话结束后用 SQLite 里的历史记录增量重训（梯度下降 + L2），
     样本不足时退化为人工标定的启发式权重，保证开箱即用。
  4. 推理由 SessionManager 每 2 秒调用一次，风险超阈值即产生 `distraction_risk` 事件。

双模型选型（v1.4 新增，v1.9 加固评估）：
  * 逻辑回归（基线）：对窗口做 10 维聚合统计后线性判别；
  * 时序卷积 1D-CNN（backend/attention/temporal.py）：保留逐帧 8 维信号的时序形态；
  * 两者在同一份历史数据上按时间 70/30 切分做回测对比
    （accuracy/precision/recall/F1/虚警率/MCC/PR-AUC + 多数类基线对照），
    F1 与 MCC 综合占优者作为在线推理模型，对比结果写入模型卡片页。
  * 评估遵循成熟实践（scikit-learn 不平衡分类范式）：类别不平衡时
    accuracy/recall 会虚高，MCC 为主选型指标；任何 100% 指标都会触发
    perfect_score_warning（通常意味着切分失真或泄漏，不可直接采信）。
"""
import json
import logging
import math
import os
import tempfile
import threading
import time

import numpy as np

import config as app_config
from backend.attention import temporal, temporal_lstm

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
    """样本标签：未来窗口内是否进入"分心状态"。

    v1.9 起标签只用外生状态 state=="distracted"，不再混入 score<45：
    分数均值是特征第 1 维，标签里再含分数即构成标签泄漏（label leakage），
    模型只需学"分数低→分数还低"就能拿到虚假的 100% 召回——
    这正是回测中出现多个 100% 召回的根因。修正后模型被迫学习真正的
    前兆模式（PERCLOS 升高 / 视线偏离 / 小动作增加 / 哈欠），指标才可信。
    """
    return r.get("state") == "distracted"


class DistractionPredictor:
    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._training_lock = threading.Lock()
        self.model = None            # {w, b, mean, std, samples, pos_rate, accuracy, source, updated_at}
        self.temporal_model = None   # 时序卷积模型（TemporalCNN 实例）
        self.active_arch = "logistic"
        self.training = False
        self._load()

    # ------------------------------------------------------------------
    def _load(self):
        try:
            with open(MODEL_PATH, encoding="utf-8") as f:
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
            # 原子写（同 manual_labels.py 模板）：直写一半崩溃会产生半截 JSON，
            # 下次启动 _load 失败即静默丢失个性化模型
            fd, tmp_name = tempfile.mkstemp(prefix="predictor-", suffix=".tmp",
                                            dir=str(MODEL_PATH.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(self.model, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_name, MODEL_PATH)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        except Exception:
            logging.warning("模型落盘失败", exc_info=True)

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
        # 用独立训练锁原子抢占；self.training 仅用于 UI 状态，不能承担并发互斥。
        if not self._training_lock.acquire(blocking=False):
            return {"ok": False, "reason": "training_in_progress"}
        with self._lock:
            self.training = True
        result = {"ok": False, "reason": "insufficient_samples", "samples": 0}
        try:
            samples = self._collect_samples(store)
            result["samples"] = len(samples)
            result["human_labels"] = self._manual_label_stats()
            if len(samples) >= self.cfg.predict_min_samples:
                if self._fit(samples):
                    result.update({"ok": True, "reason": "trained"})
                else:
                    result["reason"] = "training_split_has_one_class"
        except Exception:
            result["reason"] = "training_failed"
        finally:
            with self._lock:
                self.training = False
            self._training_lock.release()
        return result

    @staticmethod
    def _manual_label_stats():
        from backend.attention.manual_labels import DistractionLabelStore
        return DistractionLabelStore().stats()

    def _collect_samples(self, store):
        """滑动窗口构造样本。窗口/未来标签长度由配置的 15s horizon 决定。

        样本元素：(x, y, series, order)
            x       10 维聚合特征（逻辑回归用）
            y       配置预警窗口内是否分心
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
        # One-click corrections label the 15-second outcome that follows the
        # stored 30-second feature window. They share the same target contract
        # as the SQLite-derived samples and retain session/time order for purge.
        try:
            from backend.attention.manual_labels import DistractionLabelStore
            manual_rows = DistractionLabelStore().load()
            for row in manual_rows:
                y = 1.0 if row["label"] == "distracted" else 0.0
                series = np.asarray(row["series"], dtype=np.float64)
                if series.shape == (temporal.SERIES_LEN, temporal.SERIES_DIM):
                    samples.append((row["x"], y, series,
                                    (row["started_at"], row["start_index"])))
        except Exception:
            pass
        return samples

    def _temporal_split(self, ordered, cut):
        """Chronological split with a purge covering feature and label overlap."""
        if not ordered:
            return [], []
        boundary = ordered[min(cut, len(ordered) - 1)][3]
        # Purge the boundary session by the full feature + label support.
        support = int((self.cfg.predict_window_s + self.cfg.predict_horizon_s) * 2)
        train = [s for s in ordered[:cut] if s[3][0] < boundary[0] or
                 (s[3][0] == boundary[0] and s[3][1] + support <= boundary[1])]
        test = ordered[cut:]
        return train, test

    def _fit(self, samples):
        # 仅使用时间训练段拟合 logistic 参数；边界 purge 避免相邻重叠窗口泄漏。
        ordered = sorted(samples, key=lambda s: (s[3][0] if s[3] else 0.0,
                                                 s[3][1] if s[3] else 0))
        cut = max(1, int(len(ordered) * 0.7))
        tr, _te = self._temporal_split(ordered, cut)
        # 单类训练段只会拟合先验，不能作为可泛化的预测模型。
        if len(tr) < 2 or len({sample[1] for sample in tr}) < 2:
            return False
        n_feat = len(FEATURES)
        # 标准化参数仅由训练段估计。
        mean = [sum(x[i] for x, _y, _s, _o in tr) / len(tr) for i in range(n_feat)]
        std = [math.sqrt(sum((x[i] - mean[i]) ** 2 for x, _y, _s, _o in tr) / len(tr)) or 1.0
               for i in range(n_feat)]

        xs = [[(x[i] - mean[i]) / std[i] for i in range(n_feat)] for x, _y, _s, _o in tr]
        ys = [y for _x, y, _s, _o in tr]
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
        # 时序卷积模型 + 双模型回测对比（样本足够时；失败保留逻辑回归）
        try:
            self._fit_temporal(samples)
        except Exception:
            # 静默保持逻辑回归，但必须留痕：否则时序训练内部 bug 无任何观测面
            logging.warning("时序模型训练失败，保留逻辑回归", exc_info=True)
        self._save()
        return True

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

    def _head_calib_split(self, tr):
        """训练段 -> (head, calib)：时间序尾部 20% 做阈值标定，边界 purge。

        purge 宽度覆盖 (window+horizon)*2 秒对应的滑动窗数，消除 head 与
        calib 之间的标签/特征重叠泄漏；calib 永不触碰外层测试留出集。
        """
        n = len(tr)
        if n < 100:
            return tr, []
        tail_len = max(40, int(n * 0.2))
        stride = max(1, int(self.cfg.predict_window_s * 2 / 3))   # win/3 步长
        support = int((self.cfg.predict_window_s + self.cfg.predict_horizon_s) * 2)
        purge = int(math.ceil(support / stride))
        tail_start = max(0, n - tail_len)
        head_end = max(0, tail_start - purge)
        return tr[:head_end], tr[tail_start:]

    def _fit_temporal(self, samples):
        """训练时序卷积模型，并在同一份数据上与逻辑回归做时间切分回测对比。

        评估采用按时间顺序的 purged holdout（参考 scikit-learn
        TimeSeriesSplit 与不平衡分类评估范式）：
          * 不以随机切分替代时间测试集；测试类别不足时跳过评估与时序选型；
          * 测试集正负样本各至少 10 条才标记 evaluation_reliable=True；
          * 选型以 F1 与 MCC 联合评分，并限制虚警率相对基线的增幅。
        """
        min_need = int(getattr(self.cfg, "predict_temporal_min_samples", 120) or 120)
        if len(samples) < min_need:
            return
        # 时间切分并清除边界重叠窗口；不以随机切分伪造评估代表性。
        ordered = sorted(samples, key=lambda s: (s[3][0] if s[3] else 0.0,
                                                 s[3][1] if s[3] else 0))
        cut = max(1, int(len(ordered) * 0.7))
        tr, te = self._temporal_split(ordered, cut)
        if len(te) < 5 or len({s[1] for s in tr}) < 2 or len({s[1] for s in te}) < 2:
            # 类别/样本不足时跳过指标与选型；预测器保留 logistic。
            return
        split_kind = "purged_time_70_30"
        Xte = np.asarray([s[2] for s in te], dtype=np.float64)
        yte = np.asarray([s[1] for s in te], dtype=np.float64)

        backend = str(getattr(self.cfg, "predict_temporal_model", "cnn") or "cnn").lower()
        if backend == "lstm":
            model = temporal_lstm.TemporalLSTM(seed=20261020)
        else:
            model = temporal.TemporalCNN(seed=20261020)
        # 阈值标定段：训练段时间尾部（purge 掉与尾部重叠的窗口），零测试泄漏。
        # _fit_temporal_sample_tail 按时间序把训练段切成 head（拟合）/ calib（标定）。
        head, calib = self._head_calib_split(tr)
        Xh = np.asarray([s[2] for s in head], dtype=np.float64)
        yh = np.asarray([s[1] for s in head], dtype=np.float64)
        # 外层留出集只用于最终评估；calib 足够时不在重叠训练窗内随机抽验证集，
        # calib 不足（如样本刚过门槛 len(tr)<100）时回退内部 val_split=0.2 完成 Platt/阈值标定。
        model.fit(Xh, yh, epochs=int(getattr(self.cfg, "predict_temporal_epochs", 160) or 160),
                  val_split=0.0 if len(calib) >= 40 else 0.2,
                  target_far=float(getattr(self.cfg, "predict_temporal_target_far", 0.15) or 0.15))
        # 在尾部标定段上做 Platt 校准 + 阈值标定（FAR 对齐逻辑回归基线口径）。
        Xc = np.asarray([s[2] for s in calib], dtype=np.float64)
        yc = np.asarray([s[1] for s in calib], dtype=np.float64)

        thr = float(self.cfg.predict_risk_warn)
        probs_lr = self._logistic_probs(te)
        if len(Xc) >= 40 and len({int(v > 0.5) for v in yc}) == 2:
            logit_c = model._forward(Xc)[0]
            model.calib_a, model.calib_b = temporal.fit_platt(logit_c, yc)
            # 尾部逻辑回归 FAR 作为时序模型的目标虚警预算（FAR matching：
            # 候选虚警口径对齐基线，避免 target_far 与选型闸门互相矛盾）
            m_lc = temporal.evaluate(yc, self._logistic_probs(calib), thr)
            tail_far = float(m_lc.get("false_alarm_rate") or 0.0)
            tgt = max(0.01, min(tail_far, float(getattr(self.cfg, "predict_temporal_target_far", 0.15) or 0.15)))
            p_c = temporal._sigmoid(model.calib_a * logit_c + model.calib_b)
            model.meta = dict(model.meta or {})
            model.meta["threshold"] = round(float(
                temporal.calibrate_threshold(yc, p_c, tgt)), 4)
            model.meta["calib_a"] = round(float(model.calib_a), 6)
            model.meta["calib_b"] = round(float(model.calib_b), 6)
            model.meta["calib_samples"] = int(len(Xc))
            model.meta["calib_target_far"] = round(tgt, 4)
            model.meta["calib_tail_far_lr"] = round(tail_far, 4)

        probs_te = model.predict_proba(Xte)
        # 时序模型用其标定段出的阈值（与逻辑回归同虚警口径对比）
        thr_t = float((model.meta or {}).get("threshold") or thr)
        m_t = temporal.evaluate(yte, probs_te, thr_t)
        m_l = temporal.evaluate(yte, probs_lr, thr)
        # 集成候选：两个模型校准后概率的平均（降低方差、统一尺度）
        probs_ens = [(a + b) / 2.0 for a, b in zip(probs_lr, probs_te)]
        m_e = temporal.evaluate(yte, probs_ens, thr)

        # 测试集可靠性：正/负类各 ≥8 条才让指标有统计意义
        te_pos = int((yte > 0.5).sum())
        te_neg = int(len(yte) - te_pos)
        reliable = te_pos >= 10 and te_neg >= 10

        f1_t = m_t.get("f1") or 0.0
        f1_l = m_l.get("f1") or 0.0
        f1_e = m_e.get("f1") or 0.0
        far_t = m_t.get("false_alarm_rate")
        far_e = m_e.get("false_alarm_rate")
        far_l = m_l.get("false_alarm_rate")
        # MCC 为类别不平衡下的主选型指标（None 时退回 0）
        mcc_t = m_t.get("mcc") or 0.0
        mcc_l = m_l.get("mcc") or 0.0
        mcc_e = m_e.get("mcc") or 0.0
        # 综合分 = 0.5*F1 + 0.5*MCC：F1 保证查全/查准平衡，MCC 惩罚多数类投机
        score_t = 0.5 * f1_t + 0.5 * mcc_t
        score_l = 0.5 * f1_l + 0.5 * mcc_l
        score_e = 0.5 * f1_e + 0.5 * mcc_e
        # 选型统一应用虚警率上限；基线 FAR 为 0 时，候选也必须为 0。
        active = self._select_arch(
            reliable=reliable,
            score_logistic=score_l,
            score_temporal=score_t,
            score_ensemble=score_e,
            far_logistic=far_l,
            far_temporal=far_t,
            far_ensemble=far_e,
        )
        comparison = {
            "split": split_kind,
            "train_samples": int(len(tr)),
            "test_samples": int(len(te)),
            "test_positives": te_pos,
            "evaluation_reliable": reliable,
            "threshold": thr,
            "temporal_threshold": thr_t,
            "logistic": m_l,
            "temporal": m_t,
            "ensemble": m_e,
            "active": active,
            "rule": "综合分(0.5·F1+0.5·MCC) ≥ 基线-0.02 且候选虚警率 ≤ Logistic 基线×1.5（基线为 0 时要求候选为 0）；MCC 对类别不平衡稳健",
            "compared_at": int(time.time()),
        }
        # 发布 comparison 不得原地写已发布的 self.model：读者在 _model_snapshot
        # 持锁 dict(self.model) 迭代拷贝，而训练线程不持锁——插键与拷贝交错会
        # 触发 RuntimeError: dictionary changed size during iteration。
        # 持锁整体替换引用，读者永远拿到完整快照。
        with self._lock:
            snapshot = dict(self.model) if self.model else {}
            snapshot["comparison"] = comparison
            self.model = snapshot
        self.active_arch = active
        # 落盘时序模型权重
        try:
            TEMPORAL_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(TEMPORAL_PATH, "w", encoding="utf-8") as f:
                json.dump(model.to_json(), f, ensure_ascii=False)
            self.temporal_model = model
        except Exception:
            self.temporal_model = model

    @staticmethod
    def _select_arch(*, reliable, score_logistic, score_temporal,
                     score_ensemble, far_logistic, far_temporal, far_ensemble):
        """从可靠的时间留出结果中选择模型，并对所有候选统一限制虚警率。"""
        if not reliable:
            return "logistic"

        def far_within_baseline(candidate_far):
            if candidate_far is None or far_logistic is None:
                return False
            limit = far_logistic * 1.5 if far_logistic > 0 else 0.0
            return candidate_far <= limit

        best_score = max(score_logistic, score_temporal)
        if (score_ensemble >= best_score - 0.02
                and far_within_baseline(far_ensemble)):
            return "ensemble"
        if (score_temporal >= score_logistic - 0.02
                and far_within_baseline(far_temporal)):
            return "temporal"
        return "logistic"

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
            "human_labels": self._manual_label_stats(),
            "features": feats,
            # ---- 双模型选型（v1.4 新增，不影响上面任何既有字段）----
            "active_arch": comparison.get("active") if comparison else self.active_arch,
            "comparison": comparison,
            "temporal": temporal_meta,
        }

    @staticmethod
    def _event_onsets(records, horizon_s, merge_gap_s=4.0):
        """提取有完整未来观察窗的分心事件起点，并合并短暂状态抖动。"""
        samples = sorted((float(r["t"]), _is_distracted(r)) for r in records
                         if r.get("t") is not None)
        if not samples:
            return []
        session_end = samples[-1][0]
        events = []
        active_start = None
        last_distracted = None
        for timestamp, distracted in samples:
            if distracted:
                if (active_start is not None and last_distracted is not None
                        and timestamp - last_distracted > merge_gap_s):
                    if active_start + horizon_s <= session_end:
                        events.append(active_start)
                    active_start = None
                if active_start is None:
                    active_start = timestamp
                last_distracted = timestamp
            elif active_start is not None and timestamp - last_distracted > merge_gap_s:
                if active_start + horizon_s <= session_end:
                    events.append(active_start)
                active_start = None
                last_distracted = None
        if active_start is not None and active_start + horizon_s <= session_end:
            events.append(active_start)
        return events

    @staticmethod
    def _match_alarm_events(alarm_times, event_times, horizon_s):
        """按未来 horizon 一对一匹配告警和分心事件，防止重叠告警重复命中。"""
        alarms = sorted(float(t) for t in alarm_times)
        events = sorted(float(t) for t in event_times)
        matched = 0
        event_index = 0
        for alarm in alarms:
            while event_index < len(events) and events[event_index] <= alarm:
                event_index += 1
            if event_index < len(events) and events[event_index] <= alarm + horizon_s:
                matched += 1
                event_index += 1
        return matched

    def backtest(self, store, days=7):
        """近 N 天回测：15s 预测告警与分心事件的一对一匹配。

        同一事件只会被一个告警计为命中；返回告警 precision 与事件 recall，
        不把重叠窗口的 hit rate 误称召回率。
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
        preds = hits = used = event_count = 0
        for sess in sessions[:30]:
            try:
                records = store.get_records(sess["id"])
            except Exception:
                continue
            if len(records) < win + 4:
                continue
            used += 1
            timestamps = [float(record["t"]) for record in records if record.get("t") is not None]
            if not timestamps:
                continue
            event_times = self._event_onsets(records, fut)
            event_count += len(event_times)
            alarm_times = []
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
                alarm_times.append(t_end)
            hits += self._match_alarm_events(alarm_times, event_times, fut)
        precision = hits / preds if preds else None
        recall = hits / event_count if event_count else None
        f1 = (2 * precision * recall / (precision + recall)
              if precision and recall and precision + recall else 0.0 if precision is not None or recall is not None else None)
        return {
            "days": int(days),
            "sessions": used,
            "predictions": preds,
            "hits": hits,
            "events": event_count,
            "hit_rate": round(precision, 3) if precision is not None else None,
            "precision": round(precision, 3) if precision is not None else None,
            "recall": round(recall, 3) if recall is not None else None,
            "f1": round(f1, 3) if f1 is not None else None,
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
