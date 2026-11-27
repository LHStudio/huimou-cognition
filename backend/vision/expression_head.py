"""表情自训练分类头：规则蒸馏初始化 + 人工标注增量学习。

不引入任何深度学习框架，仅用 numpy 实现一个小型 MLP（12 -> hid tanh -> 5 softmax，
默认隐层 32，旧 16 隐层权重文件向后兼容）：

  - 冷启动（规则蒸馏）：bootstrap_distill() 按 expression.py 手工公式的权重方向
    为 5 个类别构造 blendshape 原型向量，加高斯噪声采样，再用规则口径
    （from_blendshapes 合成系数 -> label_from_scores）自动打标，只保留高置信样本；
  - 增量学习：SampleStore 把在线采样（src="rule"，权重 1）与人工标注
    （src="human"，权重 3）持久化到 data/expression_samples.jsonl，
    train() 汇总蒸馏样本与样本库后重训，写回 data/expression_head.json；
  - 在线推理：ExpressionAnalyzer 在 EMA 平滑之后，把规则结果与 head 结果
    各 50% 融合（见 expression.py），head 缺失或异常时静默回退纯规则。
"""
import json
import logging
import math
import os
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

# ------------------------------------------------------------------
# 特征与标签
# ------------------------------------------------------------------
# 12 维逻辑特征（左右取均值）；每维对应的 MediaPipe blendshape 源 key 见 _FEATURE_SOURCES
FEATURE_KEYS = (
    "browDown", "eyeSquint", "mouthFrown", "mouthPress", "eyeLookDown",
    "mouthSmile", "cheekSquint", "noseSneer", "eyeWide", "browInnerUp",
    "jawOpen", "eyeBlink",
)

_FEATURE_SOURCES = {
    "browDown": ("browDownLeft", "browDownRight"),
    "eyeSquint": ("eyeSquintLeft", "eyeSquintRight"),
    "mouthFrown": ("mouthFrownLeft", "mouthFrownRight"),
    "mouthPress": ("mouthPressLeft", "mouthPressRight"),
    "eyeLookDown": ("eyeLookDownLeft", "eyeLookDownRight"),
    "mouthSmile": ("mouthSmileLeft", "mouthSmileRight"),
    "cheekSquint": ("cheekSquintLeft", "cheekSquintRight"),
    "noseSneer": ("noseSneerLeft", "noseSneerRight"),
    "eyeWide": ("eyeWideLeft", "eyeWideRight"),
    "browInnerUp": ("browInnerUp",),          # MediaPipe 中不分左右
    "jawOpen": ("jawOpen",),
    "eyeBlink": ("eyeBlinkLeft", "eyeBlinkRight"),
}

LABELS = ("neutral", "thinking", "confused", "bored", "happy")


def extract_features(bs):
    """blendshapes dict（category_name -> score）-> 12 维特征 list，缺 key 按 0。"""
    out = []
    for name in FEATURE_KEYS:
        keys = _FEATURE_SOURCES[name]
        out.append(sum(float(bs.get(k, 0.0)) for k in keys) / len(keys))
    return out


def label_from_scores(c, b, s):
    """与 expression.py 中 ExpressionAnalyzer._label 完全一致的阈值口径（蒸馏标注用）。"""
    if c >= 0.45 and c >= b:
        return "confused"
    if b >= 0.45:
        return "bored"
    if s >= 0.40:
        return "happy"
    if c >= 0.22:
        return "thinking"
    return "neutral"


# ------------------------------------------------------------------
# 数据文件路径（模块级变量，测试可 monkeypatch 到临时目录）
# ------------------------------------------------------------------
def _default_data_dir():
    try:
        import config as app_config
        return Path(app_config.DATA_DIR)
    except Exception:
        return Path(__file__).resolve().parents[2] / "data"


HEAD_PATH = _default_data_dir() / "expression_head.json"       # 训练好的分类头权重
SAMPLES_PATH = _default_data_dir() / "expression_samples.jsonl"  # 在线/人工样本库
PUBLIC_PATH = _default_data_dir() / "expression_public.jsonl"   # 公开集（非商用研究用）

# 公开集 7 类基本情绪 -> 本项目 5 类学习状态（弱监督映射，置信度低于人工标注）。
# 数据集：myned-ai/audio2face-mediapipe-arkit-teacher（CC-BY-NC-4.0，非商用）。
# 高唤醒/睁眼 -> thinking；皱眉/皱鼻负性 -> confused。
# 之前把 surprised/angry/fear/disgust 全塞进 confused，导致公开集里 confused 占
# 57.7%、thinking 为 0 类，反而加剧类别失衡；拆成两组后 5 类都有外部样本。
# sad 已剔除（数据验证结论）：公开 sad 与公开 neutral 在 12 维 blendshape 上
# 几乎重合（eyeLookDown .155 vs .287，mouthPress/mouthFrown 等均在噪声内），
# 而本地 bored 的定义域是 eyeLookDown≈1 + mouthFrown 高——把 sad 标成 bored
# 等于注入「neutral 区域的脸 = bored」的标签噪声（此前 neutral precision
# 被压到 0.14 的主因之一）。bored 的正样本只能来自本地人工/规则样本。
# 注意：PUBLIC_EMOTION_IDS 是公开集整数 id 的解码表（0..6，2=sad），必须保持
# 7 元素完整，否则整数标签解码错位；剔除逻辑走 PUBLIC_EMOTION_DROP。
PUBLIC_EMOTION_IDS = ("neutral", "happy", "sad", "surprised", "angry", "fear", "disgust")
PUBLIC_EMOTION_MAP = {
    "neutral": "neutral", "happy": "happy",
    "surprised": "thinking", "fear": "thinking",
    "angry": "confused", "disgust": "confused",
}
# 与本地 5 类定义域冲突、无法自洽映射的公开情绪在此显式剔除。
PUBLIC_EMOTION_DROP = ("sad",)
RULE_CAP_PER_CLASS = 200   # 规则伪标注按类封顶，压制伪标签淹没真实人工/公开数据


# ------------------------------------------------------------------
# 评估指标（单一 accuracy 会被多数类刷高，必须同时看平衡准确率与宏 F1）
# ------------------------------------------------------------------
def _classification_metrics(pred, true, n_cls=None, labels=LABELS):
    """混淆矩阵 + accuracy / balanced_acc / macro_f1 / majority_baseline / per_class。

    balanced_acc 对全部 n_cls 类取召回率均值（无样本的类记 0），因此少数类
    全错会把分数真实拉下来；majority_baseline 是「永远猜最大类」的对照线。
    """
    if n_cls is None:
        n_cls = len(LABELS)
    cm = [[0] * n_cls for _ in range(n_cls)]
    for t, q in zip(np.asarray(true).tolist(), np.asarray(pred).tolist()):
        cm[int(t)][int(q)] += 1
    total = sum(sum(r) for r in cm)
    if not total:
        return None
    row_sums = [sum(r) for r in cm]
    col_sums = [sum(cm[i][j] for i in range(n_cls)) for j in range(n_cls)]
    recalls, f1s, per_class = [], [], {}
    for k in range(n_cls):
        tp = cm[k][k]
        rec = tp / row_sums[k] if row_sums[k] else 0.0
        prec = tp / col_sums[k] if col_sums[k] else 0.0
        f1 = (2.0 * prec * rec / (prec + rec)) if prec + rec > 0 else 0.0
        recalls.append(rec)
        f1s.append(f1)
        if row_sums[k]:
            per_class[labels[k]] = {
                "n": row_sums[k], "acc": round(rec, 4),
                "precision": round(prec, 4), "f1": round(f1, 4),
            }
    acc = sum(cm[k][k] for k in range(n_cls)) / total
    return {
        "n": total,
        "accuracy": round(acc, 4),
        "balanced_acc": round(sum(recalls) / len(recalls), 4),
        "macro_f1": round(sum(f1s) / len(f1s), 4),
        "majority_baseline": round(max(row_sums) / total, 4),
        "per_class": per_class,
        "confusion": cm,
    }


# ------------------------------------------------------------------
# 小型 MLP 分类头（纯 numpy 前向 + 反向，Adam）
# ------------------------------------------------------------------
class _Adam:
    """Adam 优化器（对一组 numpy 参数原地更新）。"""

    def __init__(self, params, lr=0.005, beta1=0.9, beta2=0.999, eps=1e-8):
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


def _smote_oversample(X, y_idx, sw, n_cls, rng, max_per_class=2000):
    """SMOTE 式少数类过采样（不平衡分类的主流公开方案，特征空间线性插值）。

    目标：把每个少数类补到「在场类别计数的中位数」（只增不减）；合成样本
    x = xi + lam*(xj - xi)，lam~U(0.1,0.9)，特征裁剪回 [0,1]（blendshape 尺度）。
    合成样本权重 = 父样本权重均值 × 0.8（弱于真实样本，强于蒸馏）。
    只有 1 条样本的类别跳过（插值需要两个不同父样本），交给类别权重兜底。
    """
    X = np.asarray(X, dtype=np.float64)
    y_idx = np.asarray(y_idx)
    sw = np.asarray(sw, dtype=np.float64)
    counts = np.bincount(y_idx, minlength=n_cls)
    present = counts[counts > 0]
    if len(present) < 2:
        return X, y_idx, sw
    target = int(np.median(present))
    sx, sy, sw2 = [], [], []
    for k in range(n_cls):
        idx = np.where(y_idx == k)[0]
        need = target - len(idx)
        if need <= 0 or len(idx) < 2:
            continue
        need = min(need, int(max_per_class))
        for _ in range(need):
            a = int(idx[rng.integers(0, len(idx))])
            b = a
            for _ in range(10):
                b = int(idx[rng.integers(0, len(idx))])
                if b != a:
                    break
            lam = float(rng.uniform(0.1, 0.9))
            x = np.clip(X[a] + lam * (X[b] - X[a]), 0.0, 1.0)
            sx.append(x)
            sy.append(k)
            sw2.append(0.8 * 0.5 * (sw[a] + sw[b]))
    if not sx:
        return X, y_idx, sw
    return (np.vstack([X, np.asarray(sx)]),
            np.concatenate([y_idx, np.asarray(sy, dtype=y_idx.dtype)]),
            np.concatenate([sw, np.asarray(sw2, dtype=np.float64)]))


def _silu(x):
    """SiLU (Swish) 激活函数与导数：比 tanh 更不易梯度饱和。"""
    s = 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))
    return x * s, s * (1.0 + x * (1.0 - s))


class ExpressionHead:
    """12 -> 128(SiLU) -> 64(SiLU) -> 5(softmax) 纯 numpy 表情分类头（兼容旧单隐层权重）。"""

    IN_DIM = len(FEATURE_KEYS)
    OUT_DIM = len(LABELS)

    def __init__(self, seed=20261020, hid=128, hid2=64):
        # 隐层宽度实例化：from_json 后以实际加载的权重形状为准（兼容旧 16/64 单隐层）
        self.HID = int(hid)
        self.HID2 = int(hid2)
        self._init_params(np.random.default_rng(seed))
        self.meta = {}
        # 输入标准化参数：只从训练池拟合；旧权重文件没有这对字段时保持 None，
        # 预测行为与旧版完全一致（保证重训前后在同一批数据上公平对比）。
        self.mu = None
        self.sigma = None
        self._krr = None  # 距离门控 RBF 核岭回归个性化头（人工样本充足时启用）

    def _init_params(self, rng):
        self.W1 = rng.normal(0.0, np.sqrt(2.0 / self.IN_DIM), (self.IN_DIM, self.HID))
        self.b1 = np.zeros(self.HID)
        self.W2 = rng.normal(0.0, np.sqrt(2.0 / self.HID), (self.HID, self.HID2))
        self.b2 = np.zeros(self.HID2)
        self.W3 = rng.normal(0.0, np.sqrt(2.0 / self.HID2), (self.HID2, self.OUT_DIM))
        self.b3 = np.zeros(self.OUT_DIM)

    def _norm(self, X):
        if self.mu is None or self.sigma is None:
            return X
        return (X - self.mu) / self.sigma

    # ---------------- 前向 ----------------
    def _forward(self, X, drop=0.0, rng=None):
        Xn = self._norm(X)
        if self.W3 is None:
            # 向后兼容旧单隐层 tanh 权重
            z1 = Xn @ self.W1 + self.b1
            h = np.tanh(z1)
            z2 = h @ self.W2 + self.b2
            z2 = z2 - z2.max(axis=1, keepdims=True)
            e = np.exp(z2)
            return h, e / e.sum(axis=1, keepdims=True)
        a1, ds1 = _silu(Xn @ self.W1 + self.b1)
        m1 = ((rng.random(a1.shape) >= drop) / (1.0 - drop)
              if (drop > 0.0 and rng is not None) else None)
        if m1 is not None:
            a1 = a1 * m1
        a2, ds2 = _silu(a1 @ self.W2 + self.b2)
        m2 = ((rng.random(a2.shape) >= drop) / (1.0 - drop)
              if (drop > 0.0 and rng is not None) else None)
        if m2 is not None:
            a2 = a2 * m2
        z3 = a2 @ self.W3 + self.b3
        z3 = z3 - z3.max(axis=1, keepdims=True)
        e = np.exp(z3)
        return (Xn, a1, ds1, m1, a2, ds2, m2), e / e.sum(axis=1, keepdims=True)

    def fit_krr(self, X_human, y_human, gamma=0.15, lam=0.02):
        """在纯人工训练样本上拟合闭式 RBF 核岭回归（样本不足时跳过）。"""
        Xh = np.asarray(X_human, dtype=np.float64)
        if Xh.ndim != 2 or len(Xh) < 25:
            self._krr = None
            return
        yh = np.array([LABELS.index(str(t)) for t in y_human], dtype=np.int64)
        if len(set(yh.tolist())) < 2:
            self._krr = None
            return
        mu = Xh.mean(axis=0)
        sigma = np.maximum(Xh.std(axis=0), 1e-3)
        Xhn = (Xh - mu) / sigma
        D = ((Xhn[:, None, :] - Xhn[None, :, :]) ** 2).sum(axis=-1)
        K = np.exp(-float(gamma) * D)
        alpha = np.linalg.solve(K + float(lam) * np.eye(len(Xh)), np.eye(self.OUT_DIM)[yh])
        self._krr = {
            "X": Xhn,
            "alpha": alpha,
            "mu": mu,
            "sigma": sigma,
            "gamma": float(gamma),
        }

    def _krr_proba(self, x):
        Xan = (x - self._krr["mu"]) / self._krr["sigma"]
        D = ((Xan[:, None, :] - self._krr["X"][None, :, :]) ** 2).sum(axis=-1)
        K = np.exp(-self._krr["gamma"] * D)
        raw = np.clip(K @ self._krr["alpha"], 0.0, None)
        s = raw.sum(axis=1, keepdims=True)
        p = np.where(s > 1e-6, raw / np.maximum(s, 1e-6), 1.0 / self.OUT_DIM)
        k_max = K.max(axis=1, keepdims=True)
        return p, k_max

    def predict_proba(self, x):
        """单条 12 维特征 -> 5 维概率 list（顺序同 LABELS）；批量 (N,12) -> (N,5) 数组。"""
        x = np.asarray(x, dtype=np.float64)
        single = x.ndim == 1
        if single:
            x = x.reshape(1, -1)
        _, p = self._forward(x)
        if self._krr is not None:
            pk, km = self._krr_proba(x)
            p = (1.0 - km) * p + km * pk
            p = np.clip(p, 0.0, None)
            p = p / np.maximum(p.sum(axis=1, keepdims=True), 1e-9)
        if single:
            return [float(v) for v in p[0]]
        return p

    def scores(self, x):
        """映射回规则三系数：(confusion, boredom, smile)
        = (p_confused + 0.6 * p_thinking, p_bored, p_happy)。"""
        p = self.predict_proba(x)
        i_th = LABELS.index("thinking")
        i_cf = LABELS.index("confused")
        i_bd = LABELS.index("bored")
        i_hp = LABELS.index("happy")
        return (float(p[i_cf]) + 0.6 * float(p[i_th]),
                float(p[i_bd]), float(p[i_hp]))

    # ---------------- 训练 ----------------
    def fit(self, X, y, sw=None, epochs=300, lr=0.008, seed=20261020,
            val_split=0.2, holdout_idx=None, early_stop=True, patience=35,
            smote=True, tags=None, batch_size=128, l2=3e-4, dropout=0.15):
        """小批量 Adam + 余弦退火 + L2 + Dropout 训练，返回验证指标 dict。

        X: N x 12 特征；y: LABELS 中的标签字符串；sw: 样本权重（None 则全 1）。
        损失 = 交叉熵 + 标签平滑 0.05 + L2，按 类别权重 x 样本权重 加权。
        holdout_idx: 外部留出集下标（公开集 test / 人工留出），这些样本既不进训练
                     也不进随机验证切分，只用于 train() 里计算纯留出评估。
        early_stop: 优先在非蒸馏验证样本上以 balanced_acc + macro_f1 做早停，
                    并回滚到历史最优权重，避免过拟合合成蒸馏样本。
        """
        t0 = time.perf_counter()
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 1:
            X = X.reshape(1, -1)
        y_idx = np.array([LABELS.index(str(t)) for t in y], dtype=np.int64)
        n = len(X)
        sw = np.ones(n) if sw is None else np.asarray(sw, dtype=np.float64)

        rng = np.random.default_rng(seed)
        self._init_params(rng)

        # 外部留出集（纯人工 / 公开集 test）完全隔离，不参与训练与随机切分
        holdout = np.array(sorted({int(i) for i in (holdout_idx or [])
                                   if 0 <= int(i) < n}), dtype=np.int64)
        holdout_set = set(holdout.tolist())
        pool = np.array([i for i in range(n) if i not in holdout_set], dtype=np.int64)

        # 分层随机切分验证集（每个类别按比例取验证样本，至少留 1 条训练）
        tr, va = [], []
        for k in range(self.OUT_DIM):
            idx = pool[np.where(y_idx[pool] == k)[0]]
            rng.shuffle(idx)
            n_va = int(round(len(idx) * val_split))
            n_va = max(0, min(len(idx) - 1, n_va)) if len(idx) >= 2 else 0
            va.extend(idx[:n_va].tolist())
            tr.extend(idx[n_va:].tolist())
        tr = np.array(sorted(tr), dtype=np.int64)
        va = np.array(sorted(va), dtype=np.int64)
        if len(tr) == 0:
            raise ValueError("训练集为空")

        # 早停验证集：存在足够真实/公开样本时排除蒸馏合成样本，防止过拟合合成分布
        if tags is not None and len(va):
            va_real = np.array([i for i in va if tags[i] != "distill"], dtype=np.int64)
            va_es = va_real if len(va_real) >= 40 else va
        else:
            va_es = va

        # 输入标准化：只用训练池拟合（不碰验证集与外部留出），std 下限防恒 0 维度。
        Xtr = X[tr]
        self.mu = Xtr.mean(axis=0)
        self.sigma = np.maximum(Xtr.std(axis=0), 1e-3)

        # SMOTE 式少数类过采样（只用训练折内样本插值，验证/外部留出零污染）
        if smote:
            Xfit, yfit, swfit = _smote_oversample(
                X[tr], y_idx[tr], sw[tr], self.OUT_DIM, rng)
        else:
            Xfit, yfit, swfit = X[tr], y_idx[tr], sw[tr]

        # 类别权重按过采样后的真实有效分布计算，避免 SMOTE 与逆频率双重叠加放大少数类误报
        counts = np.bincount(yfit, minlength=self.OUT_DIM).astype(np.float64)
        cw = np.where(counts > 0, counts.sum() / (self.OUT_DIM * np.maximum(counts, 1.0)), 0.0)

        # 标签平滑 0.05 的软目标
        eps_ls = 0.05
        n_tr = len(Xfit)
        T = np.full((n_tr, self.OUT_DIM), eps_ls / self.OUT_DIM)
        T[np.arange(n_tr), yfit] = 1.0 - eps_ls + eps_ls / self.OUT_DIM
        w = swfit * cw[yfit]

        params = [self.W1, self.b1, self.W2, self.b2, self.W3, self.b3]
        opt = _Adam(params, lr=lr)
        yv = y_idx[va]
        yv_es = y_idx[va_es]
        lr_min = 0.0005
        bs = max(16, int(batch_size))
        best_snapshot, best_score, bad, used_epochs = None, -1.0, 0, 0
        for ep in range(int(epochs)):
            # 余弦退火学习率调度
            opt.lr = lr_min + 0.5 * (lr - lr_min) * (1.0 + np.cos(np.pi * ep / max(1, int(epochs))))
            perm = rng.permutation(n_tr)
            for start in range(0, n_tr, bs):
                bi = perm[start:start + bs]
                Xb, Tb, wb = Xfit[bi], T[bi], w[bi]
                w_sum = float(wb.sum()) or 1.0
                (Xn, a1, ds1, m1, a2, ds2, m2), p = self._forward(Xb, drop=dropout, rng=rng)
                dz3 = (p - Tb) * (wb / w_sum)[:, None]
                dW3 = a2.T @ dz3 + l2 * self.W3
                db3 = dz3.sum(axis=0)
                da2 = dz3 @ self.W3.T
                if m2 is not None:
                    da2 = da2 * m2
                dz2 = da2 * ds2
                dW2 = a1.T @ dz2 + l2 * self.W2
                db2 = dz2.sum(axis=0)
                da1 = dz2 @ self.W2.T
                if m1 is not None:
                    da1 = da1 * m1
                dz1 = da1 * ds1
                dW1 = Xn.T @ dz1 + l2 * self.W1
                db1 = dz1.sum(axis=0)
                opt.step([dW1, db1, dW2, db2, dW3, db3])
            used_epochs = ep + 1
            if early_stop and len(va_es):
                _, pv = self._forward(X[va_es])
                m = _classification_metrics(pv.argmax(axis=1), yv_es)
                score = (m or {}).get("balanced_acc", 0.0) + (m or {}).get("macro_f1", 0.0)
                if score > best_score + 1e-4:
                    best_score, bad = score, 0
                    best_snapshot = [q.copy() for q in params]
                else:
                    bad += 1
                    if bad >= int(patience) and ep >= 49:
                        break
        if best_snapshot is not None:
            for q, snap in zip(params, best_snapshot):
                q[...] = snap   # 原地回滚（_Adam 仍持有同一批数组引用）

        # 验证集评估：accuracy 之外补齐平衡准确率 / 宏 F1 / 多数类基线
        val_metrics = _classification_metrics(
            self._forward(X[va])[1].argmax(axis=1), yv) if len(va) else None
        confusion = (val_metrics or {}).get("confusion") or [
            [0] * self.OUT_DIM for _ in range(self.OUT_DIM)]
        metrics = {
            "val_acc": (val_metrics or {}).get("accuracy"),
            "balanced_acc": (val_metrics or {}).get("balanced_acc"),
            "macro_f1": (val_metrics or {}).get("macro_f1"),
            "majority_baseline": (val_metrics or {}).get("majority_baseline"),
            "confusion": confusion,
            "train_samples": int(n_tr),
            "synthetic_samples": int(len(Xfit) - len(tr)) if smote else 0,
            "per_class": (val_metrics or {}).get("per_class") or {},
            "epochs": int(used_epochs),
            "trained_s": round(time.perf_counter() - t0, 3),
            "val_idx": va.tolist(),
            "holdout_idx": holdout.tolist(),
        }
        self.meta = dict(metrics)
        return metrics

    # ---------------- 序列化 ----------------
    def to_json(self):
        """导出为可 JSON 序列化的 dict（权重 + 标准化参数 + meta）。"""
        out = {
            "w1": self.W1.tolist(),
            "b1": self.b1.tolist(),
            "w2": self.W2.tolist(),
            "b2": self.b2.tolist(),
            "meta": self.meta,
        }
        if self.W3 is not None and self.b3 is not None:
            out["w3"] = self.W3.tolist()
            out["b3"] = self.b3.tolist()
            out["act"] = "silu"
        if self.mu is not None and self.sigma is not None:
            out["mu"] = np.asarray(self.mu).tolist()
            out["sigma"] = np.asarray(self.sigma).tolist()
        if self._krr is not None:
            out["krr"] = {
                "X": self._krr["X"].tolist(),
                "alpha": self._krr["alpha"].tolist(),
                "mu": self._krr["mu"].tolist(),
                "sigma": self._krr["sigma"].tolist(),
                "gamma": self._krr["gamma"],
            }
        return out

    @classmethod
    def from_json(cls, d):
        """从 to_json() 的 dict 还原（兼容旧单隐层 tanh 权重与新双隐层 SiLU 权重）。"""
        head = cls()
        head.W1 = np.asarray(d["w1"], dtype=np.float64)
        head.b1 = np.asarray(d["b1"], dtype=np.float64)
        head.W2 = np.asarray(d["w2"], dtype=np.float64)
        head.b2 = np.asarray(d["b2"], dtype=np.float64)
        if d.get("w3") is not None and d.get("b3") is not None:
            head.W3 = np.asarray(d["w3"], dtype=np.float64)
            head.b3 = np.asarray(d["b3"], dtype=np.float64)
            head.HID = int(head.W1.shape[1]) if head.W1.ndim == 2 else head.HID
            head.HID2 = int(head.W2.shape[1]) if head.W2.ndim == 2 else head.HID2
        else:
            head.W3 = None
            head.b3 = None
            if head.W2.ndim == 2 and head.W2.shape[0] != head.HID:
                head.HID = int(head.W2.shape[0])
        if d.get("mu") is not None and d.get("sigma") is not None:
            head.mu = np.asarray(d["mu"], dtype=np.float64)
            head.sigma = np.asarray(d["sigma"], dtype=np.float64)
        krr = d.get("krr")
        if isinstance(krr, dict) and krr.get("X") is not None and krr.get("alpha") is not None:
            head._krr = {
                "X": np.asarray(krr["X"], dtype=np.float64),
                "alpha": np.asarray(krr["alpha"], dtype=np.float64),
                "mu": np.asarray(krr["mu"], dtype=np.float64),
                "sigma": np.asarray(krr["sigma"], dtype=np.float64),
                "gamma": float(krr.get("gamma", 0.15)),
            }
        head.meta = dict(d.get("meta") or {})
        return head


# ------------------------------------------------------------------
# 样本库：data/expression_samples.jsonl（每行一条样本）
# ------------------------------------------------------------------
class SampleStore:
    """表情样本持久化（JSONL）。append 线程安全；容量超限后从头截断重写。"""

    def __init__(self, path=None, capacity=30000):
        self.path = Path(path) if path is not None else Path(SAMPLES_PATH)
        self.capacity = int(capacity)
        self._lock = threading.Lock()
        self._lines = None   # 行数缓存（首次 append 时统计一次）

    def append(self, x, label, w, src, ts=None):
        """追加一条样本 {"x":[12], "label", "w", "src", "ts"}；超容量时保留最新 90% 重写。"""
        if label not in LABELS:
            raise ValueError("非法表情标签: %r（可选: %s）" % (label, "/".join(LABELS)))
        # 维度与有限性闸门：上游特征维度漂移或 NaN 入库后，脏样本要到训练期才炸
        # 或污染归一化统计（调用方 expression.py 均有 try/except 兜底）
        xs = [float(v) for v in x]
        if len(xs) != len(FEATURE_KEYS) or not all(math.isfinite(v) for v in xs):
            raise ValueError(
                "非法表情特征: 维度 %d != %d 或含非有限值" % (len(xs), len(FEATURE_KEYS)))
        rec = {
            "x": [round(v, 5) for v in xs],
            "label": str(label),
            "w": float(w),
            "src": str(src),
            "ts": int(ts if ts is not None else time.time()),
        }
        line = json.dumps(rec, ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self._lines is None:
                self._lines = self._count_lines()
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self._lines += 1
            if self._lines > self.capacity:
                self._truncate_locked()

    def _count_lines(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return sum(1 for _ in f)
        except Exception:
            return 0

    def _truncate_locked(self):
        """从头部截断：保留最新 90% 重写整个文件（摊销重写成本）。"""
        try:
            with open(self.path, encoding="utf-8") as f:
                lines = f.readlines()
            keep = max(1, self.capacity - self.capacity // 10)
            lines = lines[-keep:]
            with open(self.path, "w", encoding="utf-8") as f:
                f.writelines(lines)
            self._lines = len(lines)
        except Exception:
            pass

    def load(self):
        """读出全部有效样本；坏行（JSON 损坏 / 维度不符 / 标签非法）容错跳过。"""
        out = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        x = [float(v) for v in rec["x"]]
                        if len(x) != len(FEATURE_KEYS):
                            continue
                        label = str(rec["label"])
                        if label not in LABELS:
                            continue
                        out.append({
                            "x": x,
                            "label": label,
                            "w": float(rec.get("w", 1.0)),
                            "src": str(rec.get("src", "rule")),
                            "ts": int(rec.get("ts", 0)),
                        })
                    except Exception:
                        continue
        except Exception:
            pass
        return out

    def stats(self):
        """返回 {"total": 总数, "by_label": 各类别计数, "human": 人工标注数}。"""
        by_label = dict.fromkeys(LABELS, 0)
        human_by_label = dict.fromkeys(LABELS, 0)
        total = 0
        human = 0
        for rec in self.load():
            total += 1
            by_label[rec["label"]] += 1
            if rec["src"] == "human":
                human += 1
                human_by_label[rec["label"]] += 1
        return {"total": total, "by_label": by_label, "human": human,
                "human_by_label": human_by_label}


# ------------------------------------------------------------------
# 规则蒸馏自举
# ------------------------------------------------------------------
# 各类别的 12 维 blendshape 原型（依据 expression.py 公式里的权重方向设计）：
#   confusion = 0.50*browDown + 0.30*eyeSquint + 0.20*mouthPress
#   boredom   = 0.45*mouthFrown + 0.25*mouthPress + 0.18*eyeLookDown + 0.12*browDown
#   smile     = mouthSmile
_DISTILL_PROTOS = {
    #            brow  squint frown press look  smile cheek sneer wide  innerUp jaw   blink
    "neutral":  [0.08, 0.08, 0.06, 0.08, 0.08, 0.06, 0.06, 0.05, 0.08, 0.08, 0.08, 0.06],
    "thinking": [0.32, 0.22, 0.08, 0.18, 0.10, 0.05, 0.06, 0.05, 0.08, 0.15, 0.08, 0.06],
    "confused": [0.60, 0.45, 0.10, 0.42, 0.10, 0.04, 0.10, 0.12, 0.06, 0.10, 0.10, 0.05],
    # 旧的 bored 原型 [...,0.70(frown),0.30,0.60(look),...] 是照抄规则公式
    # boredom=0.45*frown+... 造出来的，但真实人工 bored(n=43) 的 mouthFrown≈0.004、
    # look_down≈0.286 —— 与原型的 frown=0.70 完全相反。用旧原型蒸馏等价于把
    # 「皱眉的脸=bored」注入训练集，导致 human bored 全部被判成 confused/neutral。
    # 下面是 43 条真实人工 bored 样本的逐维均值（scripts/datasets/probe_bored_fix.py
    # 实测，round 3 位；换数据集可复算），作为 bored 的蒸馏原型。
    "bored":    [0.012, 0.325, 0.004, 0.002, 0.286, 0.000, 0.000, 0.000, 0.007, 0.058, 0.006, 0.128],
    "happy":    [0.05, 0.05, 0.03, 0.05, 0.05, 0.72, 0.30, 0.04, 0.08, 0.10, 0.10, 0.06],
}

# 规则打标器 expression.py 的 boredom=0.45*frown+... 与真实人工标注脱节：
# 真实 bored 的 frown≈0.004 使该系数恒 <0.45，若仍用规则校验，蒸馏原型会被
# 全部过滤、生成不出 bored 样本。真实 bored 的来源是人工标注而非规则系数，
# 故蒸馏时对 bored 跳过规则打标校验（其余四类仍走原规则口径）。
_DISTILL_SKIP_RULE_CHECK = frozenset({"bored"})

_DISTILL_SIGMA = 0.06   # 高斯噪声强度


def _feat_to_bs(x):
    """12 维特征向量 -> blendshapes dict（左/右 key 填同一均值，供规则公式打标）。"""
    bs = {}
    for i, name in enumerate(FEATURE_KEYS):
        for k in _FEATURE_SOURCES[name]:
            bs[k] = float(x[i])
    return bs


def _confident(label, c, b, s):
    """蒸馏样本的置信过滤：只保留规则口径下"确定无疑"的样本。

    confused/bored/happy 要求对应系数 >= 0.5；neutral 要求三系数均 < 0.18；
    thinking 由"困惑系数中等"定义，其系数按构造必然 < 0.45（否则判 confused），
    因此改用 0.24 <= c < 0.45 且明显压过 boredom 的口径。
    """
    if label == "neutral":
        return max(c, b, s) < 0.18
    if label == "thinking":
        return 0.24 <= c < 0.45 and c >= b + 0.05 and s < 0.40
    if label == "confused":
        return c >= 0.5 and c >= b
    if label == "bored":
        return b >= 0.5
    if label == "happy":
        return s >= 0.5
    return False


def bootstrap_distill(n_per_class=260, seed=20261020):
    """规则蒸馏自举：为每个类别生成 n_per_class 条带噪原型样本并自动打标。

    打标口径 = ExpressionAnalyzer.from_blendshapes 合成系数 -> label_from_scores，
    只保留高置信样本（见 _confident）。返回 (X, y)：X 为 12 维特征 list，y 为标签 list。
    """
    from backend.vision.expression import ExpressionAnalyzer  # 延迟导入，避免循环依赖

    rng = np.random.default_rng(seed)
    X, y = [], []
    for label in LABELS:
        proto = np.array(_DISTILL_PROTOS[label], dtype=np.float64)
        got, attempts = 0, 0
        max_attempts = n_per_class * 60
        while got < n_per_class and attempts < max_attempts:
            attempts += 1
            # 加性高斯噪声 + 逐维随机增益（0.75~1.25）：同时引入幅度与形状扰动，
            # 避免蒸馏分布过窄导致真实人脸特征落在分布外（被 neutral 吸收）。
            gain = rng.uniform(0.75, 1.25, size=len(FEATURE_KEYS))
            x = np.clip(proto * gain + rng.normal(0.0, _DISTILL_SIGMA,
                                                  size=len(FEATURE_KEYS)), 0.0, 1.0)
            if label not in _DISTILL_SKIP_RULE_CHECK:
                c, b, s = ExpressionAnalyzer.from_blendshapes(_feat_to_bs(x))
                if label_from_scores(c, b, s) != label:
                    continue
                if not _confident(label, c, b, s):
                    continue
            X.append([round(float(v), 5) for v in x])
            y.append(label)
            got += 1
    return X, y


# ------------------------------------------------------------------
# 汇总训练入口
# ------------------------------------------------------------------
# 样本权重口径：人工标注 8.0，公开弱监督 2.5，在线规则采样 1.0，蒸馏合成 0.25
_SRC_WEIGHTS = {"human": 8.0, "rule": 1.0, "distill": 0.25}


def _confusion_subset(head, X, y, idxs, labels=LABELS):
    """在给定样本子集上计算混淆矩阵与 accuracy / balanced_acc / macro_f1。"""
    if not len(idxs):
        return None
    Xa = np.asarray([X[i] for i in idxs], dtype=np.float64)
    y_idx = [labels.index(str(y[i])) for i in idxs]
    pred = head.predict_proba(Xa).argmax(axis=1)
    m = _classification_metrics(pred, y_idx, n_cls=len(labels), labels=labels)
    if m is None:
        return None
    m["labels"] = list(labels)
    return m


def load_public(path=None):
    """读取公开集 JSONL（弱监督情绪标签 -> 本项目 5 类），坏行容错跳过。

    每行含 x[12]、emotion、split、clip_id。emotion 既接受字符串（HF rows API
    返回的 emotion_label），也接受 0..6 的整数 id。映射见 PUBLIC_EMOTION_MAP。
    """
    p = Path(path) if path is not None else Path(PUBLIC_PATH)
    out = []
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    x = [float(v) for v in rec["x"]]
                    if len(x) != len(FEATURE_KEYS):
                        continue
                    emo = rec.get("emotion", rec.get("emotion_label"))
                    if isinstance(emo, bool):
                        continue
                    if isinstance(emo, int):
                        emo = PUBLIC_EMOTION_IDS[emo] if 0 <= emo < len(PUBLIC_EMOTION_IDS) else str(emo)
                    elif isinstance(emo, str) and emo.strip().isdigit():
                        j = int(emo.strip())
                        emo = PUBLIC_EMOTION_IDS[j] if 0 <= j < len(PUBLIC_EMOTION_IDS) else emo
                    label = PUBLIC_EMOTION_MAP.get(str(emo).strip().lower())
                    if label not in LABELS:
                        continue
                    if str(emo).strip().lower() in PUBLIC_EMOTION_DROP:
                        continue
                    out.append({
                        "x": x,
                        "label": label,
                        "emotion": str(emo),
                        "split": str(rec.get("split") or ""),
                        "clip_id": str(rec.get("clip_id") or rec.get("source") or len(out)),
                    })
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _capped_local_records(records, cap=RULE_CAP_PER_CLASS):
    """规则伪标注按类封顶（保留每类最新的 cap 条），人工标注全部保留。

    旧版 27655 条 neutral 规则样本由同一套规则自生成，会把少数类淹没；
    封顶后既减少循环自证，也让类别逆频率权重真正起作用。
    """
    humans, rules = [], []
    for rec in records:
        (humans if rec.get("src") == "human" else rules).append(rec)
    kept, per_class = [], {}
    for rec in reversed(rules):
        lab = rec["label"]
        if per_class.get(lab, 0) >= int(cap):
            continue
        per_class[lab] = per_class.get(lab, 0) + 1
        kept.append(rec)
    kept.reverse()
    return humans + kept, len(rules) - len(kept)


def train(store=None, use_distill=True, min_samples=200, epochs=300, seed=20261020,
          use_public=True, public_path=None):
    """汇总蒸馏 + 本地样本 + 公开集（非商用研究用）训练分类头，写回 HEAD_PATH。

    三组评估口径（都给出 accuracy / balanced_acc / macro_f1 / 多数类基线）：
        distill_eval  蒸馏样本随机留出 —— 只说明能复现规则口径
        real_eval     本地样本随机留出（含规则伪标签，旧口径，用于前后 ablation）
        human_eval    纯人工标注分层留出，训练期完全隔离 —— 最可信的本地信号
        public_eval   公开集 validation/test 全部留出 —— 跨人跨场次的外部信号

    store=None 时不加载任何外部样本（单测用来验证纯蒸馏冷启动）。
    """
    X, y, sw, tags = [], [], [], []
    real_pos, human_pos, public_pos = [], [], []
    used_distill = used_store = used_public = False
    rule_dropped = 0

    if use_distill:
        dx, dy = bootstrap_distill(n_per_class=100)
        if dy:
            X.extend(dx)
            y.extend(dy)
            sw.extend([_SRC_WEIGHTS["distill"]] * len(dy))
            tags.extend(["distill"] * len(dy))
            used_distill = True

    if store is not None:
        local, rule_dropped = _capped_local_records(store.load())
        for rec in local:
            pos = len(X)
            real_pos.append(pos)
            if rec.get("src") == "human":
                human_pos.append(pos)
            X.append(rec["x"])
            y.append(rec["label"])
            sw.append(_SRC_WEIGHTS.get(rec["src"], 1.0))
            tags.append(rec["src"])
            used_store = True

    # 公开集：train split 全帧进训练池（同 clip 帧间仍有差异、同 clip 帧重复
    # 不跨训练/验证泄漏——validation/test 全程留出）；网格实验结论：全帧进池
    # 比「每 clip 1 帧」在 public/human 双留出上均更优。
    public_holdout = []
    human_holdout = []
    public_clip_seen = set()
    if use_public and store is not None:
        for rec in load_public(public_path):
            is_holdout = rec["split"] != "train"
            if not is_holdout:
                public_clip_seen.add(rec["clip_id"])
            pos = len(X)
            X.append(rec["x"])
            y.append(rec["label"])
            sw.append(2.5)          # 弱监督代理标签，权重高于蒸馏/规则但低于人工
            tags.append("public")
            public_pos.append(pos)
            if is_holdout:
                public_holdout.append(pos)
            used_public = True

    if len(X) < int(min_samples):
        return None

    # 纯人工标注分层留出（每类最多 20%，至少 1 条；样本数少时全部保留作评估）
    rng = np.random.default_rng(seed)
    by_label = {}
    for pos in human_pos:
        by_label.setdefault(y[pos], []).append(pos)
    for idxs in by_label.values():
        idxs = sorted(idxs)
        rng.shuffle(idxs)
        n_keep = min(len(idxs), max(1, int(round(len(idxs) * 0.2))))
        human_holdout.extend(idxs[:n_keep])
    holdout_idx = sorted(set(public_holdout) | set(human_holdout))

    head = ExpressionHead(seed=seed)
    metrics = head.fit(X, y, sw, epochs=epochs, seed=seed, holdout_idx=holdout_idx, tags=tags)
    holdout_set = set(holdout_idx)
    human_train_idx = [i for i in human_pos if i not in holdout_set]
    if len(human_train_idx) >= 25:
        try:
            head.fit_krr([X[i] for i in human_train_idx], [y[i] for i in human_train_idx])
        except np.linalg.LinAlgError:
            # 人工样本高度重复会使核矩阵奇异：KRR 可整体缺席（_krr_proba 已兼容
            # None 降级），不应让整场训练白跑且个性化头不落盘
            logging.warning("KRR 核矩阵奇异（人工样本近重复），本次跳过个性化头", exc_info=True)
            head._krr = None
    val_idx = list(metrics.get("val_idx") or [])
    distill_eval = _confusion_subset(
        head, X, y, [i for i in val_idx if tags[i] == "distill"])
    real_eval = _confusion_subset(
        head, X, y, [i for i in val_idx if tags[i] in ("rule", "human")])
    human_eval = _confusion_subset(head, X, y, human_holdout)
    public_eval = _confusion_subset(head, X, y, public_holdout)

    if used_distill and (used_store or used_public):
        source = "mixed"
    elif used_distill:
        source = "distill"
    elif used_public:
        source = "public"
    else:
        source = "samples"
    meta = {
        "source": source,
        "samples": len(X),
        "real_samples": len(real_pos),
        "human_samples": len(human_pos),
        "public_samples": len(public_pos),
        "public_train_clips": len(public_clip_seen),
        "rule_dropped": rule_dropped,
        "rule_cap_per_class": RULE_CAP_PER_CLASS,
        "hid": int(head.HID),
        "synthetic_samples": int(metrics.get("synthetic_samples") or 0),
        "public_dataset": "myned-ai/audio2face-mediapipe-arkit-teacher (CC-BY-NC-4.0)",
        "per_class": metrics["per_class"],
        "val_acc": metrics["val_acc"],
        "balanced_acc": metrics["balanced_acc"],
        "macro_f1": metrics["macro_f1"],
        "majority_baseline": metrics["majority_baseline"],
        "confusion": metrics["confusion"],
        "epochs": metrics["epochs"],
        "distill_eval": distill_eval,
        "real_eval": real_eval,
        # 纯人工标注留出：训练期完全隔离，n>=10 时前端单列展示
        "human_eval": human_eval,
        # 公开集外部留出：跨人跨场次，含弱监督代理标签
        "public_eval": public_eval,
        "trained_at": int(time.time()),
        "feature_keys": list(FEATURE_KEYS),
        "labels": list(LABELS),
    }
    head.meta = meta
    # 原子写（同 manual_labels.py 模板）：直写一半被懒加载读到或进程崩溃，
    # 会留下半截 JSON 使个性化头静默回退纯规则且不再重试
    path = Path(HEAD_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="expression-head-", suffix=".tmp",
                                    dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(head.to_json(), ensure_ascii=False))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return meta
