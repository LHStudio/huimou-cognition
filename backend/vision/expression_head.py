"""表情自训练分类头：规则蒸馏初始化 + 人工标注增量学习。

不引入任何深度学习框架，仅用 numpy 实现一个小型 MLP（12 -> 16 tanh -> 5 softmax）：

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


class ExpressionHead:
    """12 -> 16(tanh) -> 5(softmax) 纯 numpy 表情分类头。"""

    IN_DIM = len(FEATURE_KEYS)
    HID = 16
    OUT_DIM = len(LABELS)

    def __init__(self, seed=20261020):
        self._init_params(np.random.default_rng(seed))
        self.meta = {}

    def _init_params(self, rng):
        self.W1 = rng.normal(0.0, np.sqrt(2.0 / self.IN_DIM), (self.IN_DIM, self.HID))
        self.b1 = np.zeros(self.HID)
        self.W2 = rng.normal(0.0, np.sqrt(2.0 / self.HID), (self.HID, self.OUT_DIM))
        self.b2 = np.zeros(self.OUT_DIM)

    # ---------------- 前向 ----------------
    def _forward(self, X):
        z1 = X @ self.W1 + self.b1
        h = np.tanh(z1)
        z2 = h @ self.W2 + self.b2
        z2 = z2 - z2.max(axis=1, keepdims=True)
        e = np.exp(z2)
        return h, e / e.sum(axis=1, keepdims=True)

    def predict_proba(self, x):
        """单条 12 维特征 -> 5 维概率 list（顺序同 LABELS）；批量 (N,12) -> (N,5) 数组。"""
        x = np.asarray(x, dtype=np.float64)
        single = x.ndim == 1
        if single:
            x = x.reshape(1, -1)
        _, p = self._forward(x)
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
    def fit(self, X, y, sw=None, epochs=200, lr=0.005, seed=20261020, val_split=0.25):
        """全批量 Adam 训练，返回验证指标 dict。

        X: N x 12 特征；y: LABELS 中的标签字符串；sw: 样本权重（None 则全 1）。
        损失 = 交叉熵 + 标签平滑 0.05，按 类别权重 x 样本权重 加权。
        验证集按类别分层随机切分（val_split 比例），用于 val_acc / 混淆矩阵。
        返回 {val_acc, confusion(5x5, 行=真实/列=预测), train_samples,
              per_class, epochs, trained_s}。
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

        # 分层随机切分验证集（每个类别按比例取验证样本，至少留 1 条训练）
        tr, va = [], []
        for k in range(self.OUT_DIM):
            idx = np.where(y_idx == k)[0]
            rng.shuffle(idx)
            n_va = int(round(len(idx) * val_split))
            n_va = max(0, min(len(idx) - 1, n_va)) if len(idx) >= 2 else 0
            va.extend(idx[:n_va].tolist())
            tr.extend(idx[n_va:].tolist())
        tr = np.array(sorted(tr), dtype=np.int64)
        va = np.array(sorted(va), dtype=np.int64)

        # 类别权重：逆频率归一化（缺失类别权重置 0，不会参与目标）
        counts = np.bincount(y_idx[tr], minlength=self.OUT_DIM).astype(np.float64)
        cw = np.where(counts > 0, counts.sum() / (self.OUT_DIM * np.maximum(counts, 1.0)), 0.0)

        # 标签平滑 0.05 的软目标
        eps_ls = 0.05
        n_tr = len(tr)
        T = np.full((n_tr, self.OUT_DIM), eps_ls / self.OUT_DIM)
        T[np.arange(n_tr), y_idx[tr]] = 1.0 - eps_ls + eps_ls / self.OUT_DIM
        w = sw[tr] * cw[y_idx[tr]]
        w_sum = float(w.sum()) or 1.0

        params = [self.W1, self.b1, self.W2, self.b2]
        opt = _Adam(params, lr=lr)
        Xt = X[tr]
        for _ in range(int(epochs)):
            h, p = self._forward(Xt)
            dz2 = (p - T) * (w / w_sum)[:, None]           # 加权交叉熵梯度
            dW2 = h.T @ dz2
            db2 = dz2.sum(axis=0)
            dh = dz2 @ self.W2.T
            dz1 = dh * (1.0 - h * h)                       # tanh 导数
            dW1 = Xt.T @ dz1
            db1 = dz1.sum(axis=0)
            opt.step([dW1, db1, dW2, db2])

        # 验证集评估
        confusion = [[0] * self.OUT_DIM for _ in range(self.OUT_DIM)]
        val_acc = None
        if len(va):
            _, pv = self._forward(X[va])
            pred = pv.argmax(axis=1)
            true = y_idx[va]
            for t, q in zip(true.tolist(), pred.tolist()):
                confusion[int(t)][int(q)] += 1
            val_acc = round(float((pred == true).mean()), 4)
        per_class = {}
        for k, name in enumerate(LABELS):
            row = confusion[k]
            tot = sum(row)
            if tot:
                per_class[name] = {"n": tot, "acc": round(row[k] / tot, 4)}

        metrics = {
            "val_acc": val_acc,
            "confusion": confusion,
            "train_samples": int(n_tr),
            "per_class": per_class,
            "epochs": int(epochs),
            "trained_s": round(time.perf_counter() - t0, 3),
            "val_idx": va.tolist(),
        }
        self.meta = dict(metrics)
        return metrics

    # ---------------- 序列化 ----------------
    def to_json(self):
        """导出为可 JSON 序列化的 dict（权重 + meta）。"""
        return {
            "w1": self.W1.tolist(),
            "b1": self.b1.tolist(),
            "w2": self.W2.tolist(),
            "b2": self.b2.tolist(),
            "meta": self.meta,
        }

    @classmethod
    def from_json(cls, d):
        """从 to_json() 的 dict 还原（权重形状以数据为准）。"""
        head = cls()
        head.W1 = np.asarray(d["w1"], dtype=np.float64)
        head.b1 = np.asarray(d["b1"], dtype=np.float64)
        head.W2 = np.asarray(d["w2"], dtype=np.float64)
        head.b2 = np.asarray(d["b2"], dtype=np.float64)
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
        rec = {
            "x": [round(float(v), 5) for v in x],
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
    "bored":    [0.15, 0.15, 0.70, 0.30, 0.60, 0.03, 0.06, 0.05, 0.06, 0.08, 0.12, 0.10],
    "happy":    [0.05, 0.05, 0.03, 0.05, 0.05, 0.72, 0.30, 0.04, 0.08, 0.10, 0.10, 0.06],
}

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
            x = np.clip(proto + rng.normal(0.0, _DISTILL_SIGMA, size=len(FEATURE_KEYS)),
                        0.0, 1.0)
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
# 样本权重口径：人工标注 3，在线规则采样 1，蒸馏样本 0.6
_SRC_WEIGHTS = {"human": 3.0, "rule": 1.0, "distill": 0.6}


def _confusion_subset(head, X, y, idxs, labels=LABELS):
    """在给定样本子集上计算混淆矩阵（行=真实，列=预测）与准确率。"""
    if not len(idxs):
        return None
    Xa = np.asarray([X[i] for i in idxs], dtype=np.float64)
    ya = [y[i] for i in idxs]
    pred = head.predict_proba(Xa).argmax(axis=1)
    cm = [[0] * len(labels) for _ in labels]
    correct = 0
    for t, p in zip(ya, pred.tolist()):
        cm[labels.index(str(t))][int(p)] += 1
        if labels.index(str(t)) == int(p):
            correct += 1
    return {"n": len(idxs), "accuracy": round(correct / len(idxs), 4), "confusion": cm}


def train(store=None, use_distill=True, min_samples=200, epochs=200, seed=20261020):
    """汇总蒸馏样本与样本库（rule/human）训练分类头，写回 HEAD_PATH。

    总样本量 >= min_samples 才训练；成功返回 meta dict，样本不足返回 None。

    meta 中同时给出两组验证结果，便于区分"规则自洽性"与"真实泛化能力"：
        distill  蒸馏样本上的留出集结果（验证网络能复现规则口径）
        real     真实采集样本（规则采样 + 人工标注）上的留出集结果
    """
    X, y, sw = [], [], []
    real_pos = []
    human_pos = []
    used_distill = False
    used_store = False
    if use_distill:
        dx, dy = bootstrap_distill()
        if dy:
            X.extend(dx)
            y.extend(dy)
            sw.extend([_SRC_WEIGHTS["distill"]] * len(dy))
            used_distill = True
    if store is not None:
        for rec in store.load():
            pos = len(X)
            real_pos.append(pos)
            if rec.get("src") == "human":
                human_pos.append(pos)
            X.append(rec["x"])
            y.append(rec["label"])
            sw.append(_SRC_WEIGHTS.get(rec["src"], 1.0))
            used_store = True
    if len(X) < int(min_samples):
        return None

    head = ExpressionHead(seed=seed)
    metrics = head.fit(X, y, sw, epochs=epochs, seed=seed)
    val_idx = list(metrics.get("val_idx") or [])
    real_set = set(real_pos)
    distill_eval = _confusion_subset(head, X, y, [i for i in val_idx if i not in real_set])
    real_eval = _confusion_subset(head, X, y, [i for i in val_idx if i in real_set])
    human_set = set(human_pos)
    human_eval = _confusion_subset(head, X, y, [i for i in val_idx if i in human_set])
    if used_distill and used_store:
        source = "mixed"
    elif used_distill:
        source = "distill"
    else:
        source = "samples"
    meta = {
        "source": source,
        "samples": len(X),
        "real_samples": len(real_pos),
        "human_samples": sum(1 for r in (store.load() if store is not None else [])
                             if r.get("src") == "human"),
        "per_class": metrics["per_class"],
        "val_acc": metrics["val_acc"],
        "confusion": metrics["confusion"],
        "distill_eval": distill_eval,
        "real_eval": real_eval,
        # Actual holdout labels are separated from the much larger rule-labeled
        # local stream; otherwise a mixed accuracy can hide human-label regressions.
        "human_eval": human_eval,
        "trained_at": int(time.time()),
        "feature_keys": list(FEATURE_KEYS),
        "labels": list(LABELS),
    }
    head.meta = meta
    path = Path(HEAD_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(head.to_json(), ensure_ascii=False), encoding="utf-8")
    return meta
