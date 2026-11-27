"""分心预测的 LSTM 时序模型：纯 numpy 实现，零深度学习框架依赖。

与 backend/attention/temporal.py 的 1D-CNN 完全同接口（可互换的后端）：

    predict_proba(X)  X:(N,T,F) 或 (T,F) -> 校准后风险概率 (N,)
    fit(X, y, ...)    与 CNN 相同的超参口径（加权 BCE + L2 + Platt + 虚警率标定）
    to_json/from_json 权重 JSON 落盘/载入
    param_count/meta  参数量与训练元信息

结构（输入 (N, T=60, F=8)，gates 顺序 [i, f, o, g]，各占 hidden 维）：

    LSTM(hidden=16)：z_t = Wx·x_t + Wh·h_{t-1} + b
    c_t = σ(f)⊙c_{t-1} + σ(i)⊙tanh(g)；h_t = σ(o)⊙tanh(c_t)
    GlobalMeanPool(T) -> Linear(16 -> 1) -> sigmoid

实现要点：
    * BPTT 手工推导：输出层梯度均摊到每个时间步，反向按时间回传，
      门梯度经Wh回流到 h_{t-1}，细胞梯度经遗忘门 f 回流到 c_{t-1}；
    * 输入门前激活 X@Wxᵀ 与时间无关，一次批量算好供前向/反向复用；
    * Adam + 正样本加权 + L2 + Platt 校准 + 虚警率阈值标定，与 CNN 同口径，
      因此 predictor.py 的"同一时间切分回测选型"逻辑无需任何改动即可对比/切换；
    * 全程 float64、固定随机种子，训练与推理完全可复现。

切换方式：config.py 的 predict_temporal_model = "cnn" | "lstm"（或环境变量
HM_TEMPORAL_MODEL），predictor 在训练与载入时按该开关/权重文件元信息分发。
"""
import json
import time

import numpy as np

from backend.attention.temporal import (
    SERIES_DIM,
    SERIES_FEATURES,
    SERIES_LEN,
    _Adam,
    _log_sigmoid,
    _sigmoid,
    calibrate_threshold,
    fit_platt,
)


class TemporalLSTM:
    """LSTM(hidden) + 时间维均值池化 + 线性层的二分类模型（与 TemporalCNN 同接口）。"""

    def __init__(self, seed=20261020, hidden=16):
        self.seed = int(seed)
        self.H = int(hidden)
        self.F = SERIES_DIM
        self.T = SERIES_LEN
        rng = np.random.default_rng(self.seed)
        # LSTM 参数初始化：输入/循环用 Xavier，遗忘门偏置置 1（训练初期记住历史）
        lim = np.sqrt(1.0 / self.F)
        self.Wx = rng.uniform(-lim, lim, (4 * self.H, self.F))
        lim_h = np.sqrt(1.0 / self.H)
        self.Wh = rng.uniform(-lim_h, lim_h, (4 * self.H, self.H))
        self.b = np.zeros(4 * self.H)
        self.b[self.H:2 * self.H] = 1.0        # forget gate bias = 1
        self.Wy = rng.normal(0.0, np.sqrt(2.0 / self.H), (self.H, 1))
        self.by = np.zeros(1)
        self.calib_a = 1.0
        self.calib_b = 0.0
        self.meta = {}

    # ---------------- 参数 ----------------
    def _params(self):
        return [self.Wx, self.Wh, self.b, self.Wy, self.by]

    def param_count(self):
        return int(sum(p.size for p in self._params()))

    # ---------------- 前向 ----------------
    def _forward(self, X):
        """X: (N,T,F) -> (logit (N,), cache)。gates 顺序 [i, f, o, g]。"""
        N, T, _ = X.shape
        H = self.H
        xw = X @ self.Wx.T                                   # (N,T,4H) 输入门前激活
        h_all = np.zeros((N, T, H))
        c_all = np.zeros((N, T, H))
        gates = np.zeros((N, T, 4 * H))
        h_prev = np.zeros((N, H))
        c_prev = np.zeros((N, H))
        for t in range(T):
            z = xw[:, t, :] + h_prev @ self.Wh.T + self.b
            i = _sigmoid(z[:, 0:H])
            f = _sigmoid(z[:, H:2 * H])
            o = _sigmoid(z[:, 2 * H:3 * H])
            g = np.tanh(z[:, 3 * H:4 * H])
            c_prev = c_all[:, t - 1] if t > 0 else np.zeros((N, H))
            c_t = f * c_prev + i * g
            h_t = o * np.tanh(c_t)
            c_all[:, t, :] = c_t
            h_all[:, t, :] = h_t
            gates[:, t, 0:H] = i
            gates[:, t, H:2 * H] = f
            gates[:, t, 2 * H:3 * H] = o
            gates[:, t, 3 * H:4 * H] = g
            h_prev = h_t
        h_mean = h_all.mean(axis=1)                          # (N,H) 时间维均值池化
        logit = (h_mean @ self.Wy + self.by).reshape(-1)
        cache = (X, xw, h_all, c_all, gates, h_mean)
        return logit, cache

    def predict_proba(self, X):
        """X: (N,T,F) 或 (T,F) -> 校准后的风险概率 (N,)"""
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 2:
            X = X[None, :, :]
        logit, _ = self._forward(X)
        return _sigmoid(self.calib_a * logit + self.calib_b)

    # ---------------- 反向（BPTT） ----------------
    def _backward(self, cache, dlogit):
        X, xw, h_all, c_all, gates, h_mean = cache
        N, T, _ = X.shape
        H = self.H
        dWx = np.zeros_like(self.Wx)
        dWh = np.zeros_like(self.Wh)
        db = np.zeros_like(self.b)
        dWy = h_mean.T @ dlogit.reshape(-1, 1)
        dby = np.array([dlogit.sum()])
        dh_out = np.outer(dlogit, self.Wy.reshape(-1)) / float(T)   # 均值池化反向
        dh_carry = np.zeros((N, H))     # 来自 t+1 门回路的 dh
        dc_next = np.zeros((N, H))      # ∂L/∂c_t 经遗忘门流向 c_{t-1}
        for t in range(T - 1, -1, -1):
            dh_t = dh_out + dh_carry
            h_prev = h_all[:, t - 1] if t > 0 else np.zeros((N, H))
            c_prev = c_all[:, t - 1] if t > 0 else np.zeros((N, H))
            i = gates[:, t, 0:H]
            f = gates[:, t, H:2 * H]
            o = gates[:, t, 2 * H:3 * H]
            g = gates[:, t, 3 * H:4 * H]        # 已是 tanh(z) 的候选值
            tanh_c = np.tanh(c_all[:, t, :])
            # 细胞梯度：输出门路径 + 下一时刻遗忘门回传
            dc = dc_next + dh_t * o * (1.0 - tanh_c * tanh_c)
            do = dh_t * tanh_c
            di = dc * g
            dg = dc * i
            df = dc * c_prev
            dz = np.concatenate([
                di * i * (1.0 - i),
                df * f * (1.0 - f),
                do * o * (1.0 - o),
                dg * (1.0 - g * g),
            ], axis=1)                                   # (N,4H)
            dWx += dz.T @ X[:, t, :]
            dWh += dz.T @ h_prev
            db += dz.sum(axis=0)
            dh_carry = dz @ self.Wh                      # 经循环权重回流到 h_{t-1}
            dc_next = dc * f
        return [dWx, dWh, db, dWy, dby]

    # ---------------- 训练 ----------------
    def fit(self, X, y, epochs=160, lr=0.003, l2=1e-4, pos_weight=3.0,
            val_split=0.2, log_every=40, max_train=3000, seed=None, target_far=0.15):
        """全批量 Adam 训练（与 TemporalCNN.fit 同口径）。X:(N,T,F) y:(N,) 0/1。"""
        t0 = time.perf_counter()
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 3 and X.shape[0] == 0:
            raise ValueError("训练样本为空")
        y = np.asarray(y, dtype=np.float64).reshape(-1)
        n = len(X)
        if seed is not None:
            self.seed = int(seed)
        rng = np.random.default_rng(self.seed)
        # 每次 fit 重新初始化（固定种子，训练确定性可复现）
        fresh = TemporalLSTM(seed=self.seed, hidden=self.H)
        self.Wx, self.Wh, self.b = fresh.Wx, fresh.Wh, fresh.b
        self.Wy, self.by = fresh.Wy, fresh.by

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
            grads = [g + 2.0 * l2 * p_ for g, p_ in zip(grads, self._params())]
            opt.step(grads)
            if log_every and (ep % log_every == 0 or ep == int(epochs) - 1):
                vl = None
                if len(va_idx):
                    vlogit, _ = self._forward(X[va_idx])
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
            vlogit, _ = self._forward(X[va_idx])
            self.calib_a, self.calib_b = fit_platt(vlogit, y[va_idx])
            vp = _sigmoid(self.calib_a * vlogit + self.calib_b)
            pred = (vp >= 0.5).astype(np.float64)
            val_acc = round(float((pred == (y[va_idx] > 0.5)).mean()), 4)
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
            "arch": "lstm(h%d)-meanpool-fc1" % self.H,
        }
        return {"history": history, "train_loss": train_loss, "val_acc": val_acc,
                "threshold": round(float(threshold), 4),
                "calib_a": round(float(self.calib_a), 6),
                "calib_b": round(float(self.calib_b), 6),
                "params": self.param_count(), "train_samples": int(len(tr_idx))}

    # ---------------- 序列化 ----------------
    def to_json(self):
        return {
            "Wx": self.Wx.tolist(), "Wh": self.Wh.tolist(), "b": self.b.tolist(),
            "Wy": self.Wy.tolist(), "by": self.by.tolist(),
            "calib_a": self.calib_a, "calib_b": self.calib_b,
            "meta": self.meta,
            "config": {"hidden": self.H, "seed": self.seed, "F": self.F, "T": self.T},
        }

    @classmethod
    def from_json(cls, d):
        cfg = d.get("config") or {}
        m = cls(seed=int(cfg.get("seed", 20261020)), hidden=int(cfg.get("hidden", 16)))
        m.Wx = np.asarray(d["Wx"], dtype=np.float64)
        m.Wh = np.asarray(d["Wh"], dtype=np.float64)
        m.b = np.asarray(d["b"], dtype=np.float64)
        m.Wy = np.asarray(d["Wy"], dtype=np.float64)
        m.by = np.asarray(d["by"], dtype=np.float64)
        m.calib_a = float(d.get("calib_a", 1.0) or 1.0)
        m.calib_b = float(d.get("calib_b", 0.0) or 0.0)
        m.meta = dict(d.get("meta") or {})
        return m


def load_temporal_any(path):
    """按权重文件的 arch 元信息分发载入：LSTM / CNN 同一落盘协议。

    arch 缺失/被手改时以权重键签名为准（LSTM: Wx/Wh；CNN: W1/W2/W3），
    避免把 LSTM 权重喂给 CNN.from_json 后 predict 期形状错配被静默吞掉。
    """
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        arch = str((d.get("meta") or {}).get("arch") or "")
        is_lstm_weights = "Wx" in d
        is_cnn_weights = "W1" in d
        if is_lstm_weights and is_cnn_weights:
            return None   # 键签名互相矛盾，无法判定，宁缺毋错
        if "lstm" in arch or (not is_cnn_weights and is_lstm_weights):
            if not is_lstm_weights:
                return None   # arch 称 LSTM 但无 LSTM 权重键
            return TemporalLSTM.from_json(d)
        if not is_cnn_weights:
            return None   # 既无 CNN 也无 LSTM 权重键
        from backend.attention.temporal import TemporalCNN
        return TemporalCNN.from_json(d)
    except Exception:
        return None
