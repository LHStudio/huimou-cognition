"""分心预测的时序卷积模型（1D-CNN）：纯 numpy 实现，零深度学习框架依赖。

与既有逻辑回归（backend/attention/predictor.py）并列，构成"模型选型对照"：

    逻辑回归   30s 窗口的 10 维聚合统计 -> 线性判别
    时序卷积   30s 窗口的逐帧 8 维信号   -> Conv1d 捕捉时序形态

结构（输入 (N, T=60, F=8)）：

    Conv1d(F=8  -> 12, k=5, same) + ReLU
    Conv1d(12   -> 12, k=3, same) + ReLU
    GlobalAvgPool(T) -> (N, 12)
    Linear(12 -> 1) -> sigmoid

实现要点：
    * 卷积用 sliding_window_view 构造 patch（im2col 等价实现），前向为一次矩阵乘；
    * 反向手工推导，卷积核梯度用 einsum 累加，patch 梯度按 kernel 偏移折叠回输入；
    * Adam 优化器 + BCE(with logits) + 正样本加权 + L2；
    * 全程 float64、固定随机种子，训练与推理完全可复现；
    * 权重以 JSON 落盘（data/predictor_temporal.json），部署时不依赖任何训练框架。

为什么自己写而不引 PyTorch：答辩现场需要"断网、零依赖、秒级启动"，
同时保留可解释的模型选型叙事（同一份数据上与逻辑回归做时间切分回测对比）。
"""
import json
import math
import time

import numpy as np

# 逐时间步特征（8 维）——与逻辑回归的聚合特征同源，但保留时间形态
SERIES_FEATURES = (
    "score",        # 注意力分数 /100
    "perclos",      # 闭眼占比
    "blink",        # 眨眼频率 /30
    "fidget",       # 小动作指数
    "gaze_dev",     # |综合水平偏移| /45
    "absent",       # 离开画面 0/1
    "yawning",      # 哈欠 0/1
    "break_phase",  # 休息阶段 0/1
)

SERIES_LEN = 60          # 30s @ 2Hz
SERIES_DIM = len(SERIES_FEATURES)


# ----------------------------------------------------------------------
# 特征构造
# ----------------------------------------------------------------------
def record_features(records):
    """records（2Hz 升序）-> (n, 8) 的逐帧特征矩阵；空则 None。"""
    if not records:
        return None
    rows = []
    for r in records:
        rows.append([
            float(r.get("score") or 0.0) / 100.0,
            float(r.get("perclos") or 0.0),
            float(r.get("blink_rate") or 0.0) / 30.0,
            float(r.get("fidget") or 0.0),
            abs(float(r.get("combined_h") or 0.0)) / 45.0,
            0.0 if r.get("present", True) else 1.0,
            1.0 if r.get("yawning") else 0.0,
            1.0 if r.get("phase") == "break" else 0.0,
        ])
    return np.asarray(rows, dtype=np.float64)


def records_to_series(records, T=SERIES_LEN):
    """records -> (T, 8) 序列；按时间线性重采样到固定长度 T（不足 8 条返回 None）。"""
    mat = record_features(records)
    if mat is None or len(mat) < 8:
        return None
    n = len(mat)
    if n == T:
        return mat
    # 以记录序号等距重采样（记录本身等间隔 2Hz，序号重采样等价时间重采样）
    src = np.linspace(0.0, 1.0, n)
    dst = np.linspace(0.0, 1.0, T)
    out = np.empty((T, mat.shape[1]), dtype=np.float64)
    for f in range(mat.shape[1]):
        out[:, f] = np.interp(dst, src, mat[:, f])
    return out


# ----------------------------------------------------------------------
# 数值工具
# ----------------------------------------------------------------------
def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30.0, 30.0)))


def _log_sigmoid(z):
    return -np.logaddexp(0.0, -z)


def fit_platt(logits, labels, iters=400, lr=0.1):
    """Platt 概率校准：拟合 p = sigmoid(a*z + b)，使输出概率与真实频率一致。

    时序模型按 pos_weight 加权训练，原始 logit 相对基线模型"偏热"，
    直接用于阈值规则（如自适应番茄钟的风险 ≥0.8）会大量误触发；
    校准后两个模型的概率处于同一尺度，下游阈值规则才可互换使用。
    """
    z = np.asarray(logits, dtype=np.float64).reshape(-1)
    y = np.asarray(labels, dtype=np.float64).reshape(-1)
    if len(z) == 0:
        return 1.0, 0.0
    a, b = 1.0, 0.0
    for _ in range(int(iters)):
        p = _sigmoid(a * z + b)
        a -= lr * float(np.mean((p - y) * z))
        b -= lr * float(np.mean(p - y))
    return float(a), float(b)


class _Adam:
    """Adam 优化器（对一组 numpy 参数原地更新）。"""

    def __init__(self, params, lr=0.003, beta1=0.9, beta2=0.999, eps=1e-8):
        self.params = params
        self.m = [np.zeros_like(p) for p in params]
        self.v = [np.zeros_like(p) for p in params]
        self.lr, self.b1, self.b2, self.eps = lr, beta1, beta2, eps
        self.t = 0

    def step(self, grads):
        self.t += 1
        for i, (p, g) in enumerate(zip(self.params, grads)):
            self.m[i] = self.b1 * self.m[i] + (1.0 - self.b1) * g
            self.v[i] = self.b2 * self.v[i] + (1.0 - self.b2) * g * g
            mh = self.m[i] / (1.0 - self.b1 ** self.t)
            vh = self.v[i] / (1.0 - self.b2 ** self.t)
            p -= self.lr * mh / (np.sqrt(vh) + self.eps)


# ----------------------------------------------------------------------
# 卷积层（same padding，前向/反向）
# ----------------------------------------------------------------------
def _patches(x, k):
    """(N, T, C) -> (N, T, K, C)：滑窗取 patch（im2col 等价）。"""
    pad = k // 2
    xp = np.pad(x, ((0, 0), (pad, pad), (0, 0)), mode="edge")
    sw = np.lib.stride_tricks.sliding_window_view(xp, k, axis=1)   # (N, T, C, K)
    return np.transpose(sw, (0, 1, 3, 2))                        # (N, T, K, C)


def _fold_back(dpatches, T, C, k):
    """patch 梯度 (N,T,K,C) -> 卷积输入梯度 (N,T,C)（按 kernel 偏移折叠）。"""
    pad = k // 2
    Tp = T + 2 * pad
    dpad = np.zeros((dpatches.shape[0], Tp, C), dtype=np.float64)
    for kk in range(k):
        dpad[:, kk:kk + T, :] += dpatches[:, :, kk, :]
    if pad:
        # 前向是 edge padding（边界样本被复制到 pad 区），pad 区的梯度
        # 必须累加回被复制的源位置，否则序列首尾的梯度被系统性丢弃
        dpad[:, pad, :] += dpad[:, :pad, :].sum(axis=1)
        dpad[:, Tp - pad - 1, :] += dpad[:, Tp - pad:, :].sum(axis=1)
    return dpad[:, pad:pad + T, :]


# ----------------------------------------------------------------------
# 时序卷积模型
# ----------------------------------------------------------------------
class TemporalCNN:
    """Conv1d(8->12,k5) + Conv1d(12->12,k3) + GAP + Linear 的二分类模型。"""

    def __init__(self, seed=20261020, c1=12, c2=12, k1=5, k2=3):
        self.seed = int(seed)
        self.c1, self.c2, self.k1, self.k2 = int(c1), int(c2), int(k1), int(k2)
        self.F = SERIES_DIM
        self.T = SERIES_LEN
        rng = np.random.default_rng(self.seed)
        self.W1 = rng.normal(0.0, np.sqrt(2.0 / (self.F * self.k1)),
                             (self.c1, self.F, self.k1))
        self.b1 = np.zeros(self.c1)
        self.W2 = rng.normal(0.0, np.sqrt(2.0 / (self.c1 * self.k2)),
                             (self.c2, self.c1, self.k2))
        self.b2 = np.zeros(self.c2)
        self.W3 = rng.normal(0.0, np.sqrt(2.0 / self.c2), (self.c2, 1))
        self.b3 = np.zeros(1)
        self.calib_a = 1.0      # Platt 校准系数（与基线模型概率对齐）
        self.calib_b = 0.0
        self.meta = {}

    # ---------------- 参数 ----------------
    def _params(self):
        return [self.W1, self.b1, self.W2, self.b2, self.W3, self.b3]

    def param_count(self):
        return int(sum(p.size for p in self._params()))

    # ---------------- 前向 ----------------
    def _forward(self, X):
        """X: (N,T,F) -> (logit (N,), 缓存)

        下标约定：a=输出通道, b=输入通道, k=卷积核位, f=输入特征
        """
        p1 = _patches(X, self.k1)                                  # (N,T,K1,F)
        z1 = np.einsum("ntkf,afk->nta", p1, self.W1) + self.b1
        a1 = np.maximum(z1, 0.0)
        p2 = _patches(a1, self.k2)                                 # (N,T,K2,C1)
        z2 = np.einsum("ntkb,abk->nta", p2, self.W2) + self.b2
        a2 = np.maximum(z2, 0.0)
        g = a2.mean(axis=1)                                       # (N,C2) 全局平均池化
        logit = (g @ self.W3 + self.b3).reshape(-1)
        cache = (X, p1, z1, a1, p2, z2, a2, g)
        return logit, cache

    def predict_proba(self, X):
        """X: (N,T,F) 或 (T,F) -> 校准后的风险概率 (N,)"""
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 2:
            X = X[None, :, :]
        logit, _ = self._forward(X)
        return _sigmoid(self.calib_a * logit + self.calib_b)

    # ---------------- 反向 ----------------
    def _backward(self, cache, dlogit):
        X, p1, z1, a1, p2, z2, a2, g = cache
        N, T, _ = X.shape
        # 输出层
        dW3 = g.T @ dlogit.reshape(-1, 1)
        db3 = np.array([dlogit.sum()])
        dg = np.outer(dlogit, self.W3.reshape(-1))                # (N,C2)
        da2 = np.repeat((dg / T)[:, None, :], T, axis=1)          # GAP 反向
        dz2 = da2 * (z2 > 0)
        dW2 = np.einsum("nta,ntkb->abk", dz2, p2)
        db2 = dz2.sum(axis=(0, 1))
        dp2 = np.einsum("nta,abk->ntkb", dz2, self.W2)
        da1 = _fold_back(dp2, T, self.c1, self.k2)
        dz1 = da1 * (z1 > 0)
        dW1 = np.einsum("nta,ntkf->afk", dz1, p1)
        db1 = dz1.sum(axis=(0, 1))
        return [dW1, db1, dW2, db2, dW3, db3]

    # ---------------- 训练 ----------------
    def fit(self, X, y, epochs=160, lr=0.003, l2=1e-4, pos_weight=3.0,
            val_split=0.2, log_every=40, max_train=3000, seed=None, target_far=0.15):
        """全批量 Adam 训练。X:(N,T,F)  y:(N,) 0/1。返回训练历史 dict。"""
        t0 = time.perf_counter()
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 3 and X.shape[0] == 0:
            raise ValueError("训练样本为空")
        y = np.asarray(y, dtype=np.float64).reshape(-1)
        n = len(X)
        if seed is not None:
            self.seed = int(seed)
        rng = np.random.default_rng(self.seed)
        # 初始化权重（每次 fit 重新初始化，保证确定性）
        fresh = TemporalCNN(seed=self.seed, c1=self.c1, c2=self.c2,
                            k1=self.k1, k2=self.k2)
        self.W1, self.b1 = fresh.W1, fresh.b1
        self.W2, self.b2 = fresh.W2, fresh.b2
        self.W3, self.b3 = fresh.W3, fresh.b3

        # 训练/验证切分（按索引确定性打散）
        idx = np.arange(n)
        rng.shuffle(idx)
        if n >= 20 and val_split > 0:
            n_val = max(1, int(round(n * val_split)))
            va_idx, tr_idx = idx[:n_val], idx[n_val:]
        else:
            va_idx, tr_idx = np.array([], dtype=np.int64), idx
        if len(tr_idx) > max_train:
            tr_idx = tr_idx[:max_train]
        Xt, yt = X[tr_idx], y[tr_idx]
        if len(Xt) == 0:
            raise ValueError("训练集为空")

        opt = _Adam(self._params(), lr=lr)
        pw = float(pos_weight)
        history = []
        for ep in range(int(epochs)):
            logit, cache = self._forward(Xt)
            p = _sigmoid(logit)
            w = np.where(yt > 0.5, pw, 1.0)
            w = w / (w.mean() + 1e-12)
            loss = float(-(w * (yt * _log_sigmoid(logit) +
                               (1 - yt) * _log_sigmoid(-logit))).mean()
                         + l2 * sum(float((p_ * p_).sum()) for p_ in self._params()))
            grad = (p - yt) * w / len(yt)
            grads = self._backward(cache, grad)
            # d(l2·||p||²)/dp = 2·l2·p，与损失项 l2·sum(p²) 严格对应
            grads = [g + 2.0 * l2 * p_ for g, p_ in zip(grads, self._params())]
            opt.step(grads)
            if log_every and (ep % log_every == 0 or ep == int(epochs) - 1):
                vl = None
                if len(va_idx):
                    vlogit, _ = self._forward(X[va_idx])
                    vp = _sigmoid(vlogit)
                    vw = np.where(y[va_idx] > 0.5, pw, 1.0)
                    vl = float(-(vw * (y[va_idx] * _log_sigmoid(vlogit) +
                                       (1 - y[va_idx]) * _log_sigmoid(-vlogit))).mean())
                history.append({"epoch": ep, "loss": round(loss, 5),
                                "val_loss": round(vl, 5) if vl is not None else None})
        train_loss = history[-1]["loss"] if history else None
        val_acc = None
        threshold = 0.5
        self.calib_a, self.calib_b = 1.0, 0.0
        if len(va_idx):
            # ① Platt 概率校准：把加权训练带来的"偏热"概率拉回与基线一致的尺度
            vlogit, _ = self._forward(X[va_idx])
            self.calib_a, self.calib_b = fit_platt(vlogit, y[va_idx])
            vp = _sigmoid(self.calib_a * vlogit + self.calib_b)
            pred = (vp >= 0.5).astype(np.float64)
            val_acc = round(float((pred == (y[va_idx] > 0.5)).mean()), 4)
            # ② 阈值标定：在验证集上取"虚警率不超过 target_far"的最小阈值，
            #    使时序模型的概率输出与逻辑回归的 0.65 阈值处于可比口径
            threshold = calibrate_threshold(y[va_idx], vp, target_far)
        self.meta = {
            "params": self.param_count(),
            "train_samples": int(len(tr_idx)),
            "val_samples": int(len(va_idx)),
            "epochs": int(epochs),
            "train_loss": train_loss,
            "val_acc": val_acc,
            "threshold": round(float(threshold), 4),
            "calib_a": round(float(self.calib_a), 6),
            "calib_b": round(float(self.calib_b), 6),
            "trained_s": round(time.perf_counter() - t0, 2),
            "trained_at": int(time.time()),
            "features": list(SERIES_FEATURES),
            "seq_len": self.T,
            "arch": "conv1d(8->12,k5)-conv1d(12->12,k3)-gap-fc1",
        }
        return {"history": history, "train_loss": train_loss, "val_acc": val_acc,
                "threshold": round(float(threshold), 4),
                "calib_a": round(float(self.calib_a), 6),
                "calib_b": round(float(self.calib_b), 6),
                "params": self.param_count(), "train_samples": int(len(tr_idx))}

    # ---------------- 序列化 ----------------
    def to_json(self):
        return {
            "W1": self.W1.tolist(), "b1": self.b1.tolist(),
            "W2": self.W2.tolist(), "b2": self.b2.tolist(),
            "W3": self.W3.tolist(), "b3": self.b3.tolist(),
            "calib_a": self.calib_a, "calib_b": self.calib_b,
            "meta": self.meta,
            "config": {"c1": self.c1, "c2": self.c2, "k1": self.k1, "k2": self.k2,
                       "seed": self.seed, "F": self.F, "T": self.T},
        }

    @classmethod
    def from_json(cls, d):
        cfg = d.get("config") or {}
        m = cls(seed=int(cfg.get("seed", 20261020)),
                c1=int(cfg.get("c1", 12)), c2=int(cfg.get("c2", 12)),
                k1=int(cfg.get("k1", 5)), k2=int(cfg.get("k2", 3)))
        m.W1 = np.asarray(d["W1"], dtype=np.float64)
        m.b1 = np.asarray(d["b1"], dtype=np.float64)
        m.W2 = np.asarray(d["W2"], dtype=np.float64)
        m.b2 = np.asarray(d["b2"], dtype=np.float64)
        m.W3 = np.asarray(d["W3"], dtype=np.float64)
        m.b3 = np.asarray(d["b3"], dtype=np.float64)
        m.calib_a = float(d.get("calib_a", 1.0) or 1.0)
        m.calib_b = float(d.get("calib_b", 0.0) or 0.0)
        m.meta = dict(d.get("meta") or {})
        return m


# ----------------------------------------------------------------------
# 评估
# ----------------------------------------------------------------------
def calibrate_threshold(y_true, probs, target_far=0.15):
    """阈值标定：返回"虚警率不超过 target_far"前提下的最大阈值。

    做法：按概率降序取正样本前缀，找到第一个使 (FP/(FP+TN)) <= target_far 的位置，
    取该位置的概率作为阈值；若无法满足（负样本太少）则返回 1.0（永不预警）。
    """
    y_true = np.asarray(y_true, dtype=np.float64).reshape(-1)
    probs = np.asarray(probs, dtype=np.float64).reshape(-1)
    if len(y_true) == 0:
        return 0.5
    order = np.argsort(-probs, kind="stable")
    y = (y_true[order] > 0.5).astype(np.int64)
    n_neg = int((1 - y).sum())
    if n_neg == 0:
        return 0.5
    tp = 0
    fp = 0
    for i in range(len(y)):
        if y[i] == 1:
            tp += 1
        else:
            fp += 1
        far = fp / float(n_neg)
        if far > target_far:
            # 超过目标虚警率：回退到严格高于当前概率的上一位置，
            # 避免相同概率平局样本在 probs >= thr 时一并入选导致 FAR 越界
            p_cur = float(probs[order[i]])
            j = i - 1
            while j >= 0 and float(probs[order[j]]) <= p_cur:
                j -= 1
            return float(probs[order[j]]) if j >= 0 else 1.0
    return float(probs[order[-1]])


def evaluate(y_true, probs, threshold=0.65):
    """分类评估：accuracy / precision / recall / f1 / false_alarm_rate / mcc / pr_auc /
    majority_baseline / perfect_score_warning。

    成熟实践（参考 scikit-learn / imbalanced-learn 的评估范式）：
      * 类别不平衡时 accuracy/recall 会严重高估真实性能，必须同时给出
        MCC（Matthews 相关系数，对不平衡稳健）与 PR-AUC；
      * 必须给出多数类基线（什么都不学、全猜多数类的 accuracy/recall），
        模型指标只有显著超过基线才可采信；
      * 当某项指标达到 1.0（100%）时打 perfect_score_warning——
        真实噪声数据几乎不可能 100%，通常意味着类别单一、标签泄漏或切分失真。
    """
    y_true = np.asarray(y_true, dtype=np.float64).reshape(-1)
    probs = np.asarray(probs, dtype=np.float64).reshape(-1)
    n = len(y_true)
    n_pos = int((y_true > 0.5).sum())
    n_neg = n - n_pos
    if n == 0 or n < 10 or n_pos == 0 or n_neg == 0 or min(n_pos, n_neg) < 10:
        reason = ("测试样本不足 10 条" if 0 < n < 10 else
                  "测试集仅含单一类别，分类指标无定义" if n and (n_pos == 0 or n_neg == 0) else None)
        return {"n": n, "accuracy": None, "precision": None, "recall": None,
                "f1": None, "false_alarm_rate": None, "mcc": None, "pr_auc": None,
                "positives": n_pos, "majority_baseline": None,
                "evaluation_reliable": False, "evaluation_warning": reason,
                "perfect_score_warning": None}
    pred = (probs >= float(threshold)).astype(np.float64)
    pos = y_true > 0.5
    tp = float(((pred == 1) & pos).sum())
    fp = float(((pred == 1) & ~pos).sum())
    fn = float(((pred == 0) & pos).sum())
    tn = float(((pred == 0) & ~pos).sum())
    prec = tp / (tp + fp) if (tp + fp) > 0 else None
    rec = tp / (tp + fn) if (tp + fn) > 0 else None
    # tp=0（零命中）时 f1 数学上就是 0.0：rec 因 n_pos>0 恒有值，prec 为 None
    # （预测全负），下游选型不必再对 None 兜底猜测语义
    f1 = 0.0 if (prec is None or rec is None) else (2 * prec * rec / (prec + rec))
    far = fp / (fp + tn) if (fp + tn) > 0 else None
    acc = float(((pred == 1) == pos).mean())

    # MCC：类别不平衡下比 F1/accuracy 更稳健的单一标量（[-1,1]，0=随机水平）
    mcc_den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    mcc = ((tp * tn - fp * fn) / mcc_den) if mcc_den > 0 else None

    # PR-AUC（梯形法，按概率降序扫 precision-recall 曲线下的面积）
    pr_auc = _pr_auc(y_true, probs)

    # 多数类基线：全猜多数类时的 accuracy/recall，是任何模型的下界参照
    n_pos = float(pos.sum())
    n = float(len(y_true))
    maj_acc = max(n_pos, n - n_pos) / n
    majority_baseline = {
        "accuracy": round(maj_acc, 4),
        "recall": 1.0 if n_pos >= n - n_pos else 0.0,
        "positives": int(n_pos),
    }

    # 100% 指标置信警告：真实噪声数据几乎不可能 100%，命中即提示不可直接采信
    warnings = []
    min_class = min(n_pos, n - n_pos)
    if min_class < 10:
        warnings.append(f"测试集少数类仅 {int(min_class)} 条，指标方差极大")
    if rec is not None and rec >= 0.999:
        warnings.append("召回率 100%：通常意味着类别单一/标签与特征同源/切分失真，请结合 MCC 与基线判断")
    if acc is not None and acc >= 0.999:
        warnings.append("准确率 100%：同上，不可直接采信")
    if acc is not None and acc <= maj_acc + 0.01:
        warnings.append(f"准确率未显著超过多数类基线({maj_acc:.2f})，模型可能没学到有效模式")

    return {
        "n": int(len(y_true)),
        "accuracy": round(acc, 4),
        "precision": round(prec, 4) if prec is not None else None,
        "recall": round(rec, 4) if rec is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "false_alarm_rate": round(far, 4) if far is not None else None,
        "mcc": round(mcc, 4) if mcc is not None else None,
        "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
        "tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn),
        "positives": int(pos.sum()),
        "majority_baseline": majority_baseline,
        "evaluation_reliable": min_class >= 10,
        "evaluation_warning": (f"测试集少数类仅 {int(min_class)} 条，指标方差极大"
                                 if min_class < 10 else None),
        "perfect_score_warning": warnings or None,
    }


def _pr_auc(y_true, probs):
    """PR 曲线下面积（按概率降序的梯形法）；类别不平衡下比 ROC-AUC 更有区分度。"""
    y = np.asarray(y_true, dtype=np.float64).reshape(-1)
    p = np.asarray(probs, dtype=np.float64).reshape(-1)
    n_pos = float((y > 0.5).sum())
    if n_pos <= 0 or n_pos >= len(y):
        return None
    order = np.argsort(-p, kind="stable")
    ys = (y[order] > 0.5).astype(np.float64)
    tp = np.cumsum(ys)
    fp = np.cumsum(1.0 - ys)
    rec = tp / n_pos
    prec = tp / np.maximum(tp + fp, 1e-12)
    # 起点 (recall=0, precision=1)
    rec = np.concatenate([[0.0], rec])
    prec = np.concatenate([[1.0], prec])
    return float(np.trapezoid(prec, rec))


def load_model(path):
    """从 JSON 载入时序模型；文件缺失/损坏返回 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return TemporalCNN.from_json(d)
    except Exception:
        return None
