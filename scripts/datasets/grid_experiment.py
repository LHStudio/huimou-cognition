"""表情头超参网格实验（非商用研究用）。

复用 expression_head 的数据装配逻辑，网格搜索：
  cw_pow   类别权重指数（1.0=全额逆频率，0.5=开方阻尼）
  mixup    mixup 增强（domain bridging 的公开主流方案，lam~Beta(a,a)）
  pub_all  公开集 train split 是否全帧进训练池（默认每 clip 1 帧）
  n_dist   蒸馏样本每类数量

评估（同 retrain_and_compare 的诚实口径）：
  human_eval  本地纯人工留出（最可信本地信号）
  public_eval 公开集 validation/test 外部留出（弱标签，跨域）
  real_eval   规则伪标签留出（仅参考）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np

from backend.vision import expression_head as hm

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "data" / "expression_public.jsonl"


def assemble(pub_all=False, n_dist=260, seed=20261020):
    """复刻 train() 的样本装配，返回 X, y, sw, tags, holdout_idx。"""
    X, y, sw, tags = [], [], [], []
    human_holdout, public_holdout, public_pos = [], [], []
    dx, dy = hm.bootstrap_distill(n_per_class=n_dist)
    X.extend(dx)
    y.extend(dy)
    sw.extend([hm._SRC_WEIGHTS["distill"]] * len(dy))
    tags.extend(["distill"] * len(dy))
    store = hm.SampleStore(hm.SAMPLES_PATH)
    local, _dropped = hm._capped_local_records(store.load())
    human_pos = []
    for rec in local:
        if rec.get("src") == "human":
            human_pos.append(len(X))
        X.append(rec["x"])
        y.append(rec["label"])
        sw.append(hm._SRC_WEIGHTS.get(rec["src"], 1.0))
        tags.append(rec["src"])
    clip_seen = set()
    for rec in hm.load_public(PUBLIC):
        is_holdout = rec["split"] != "train"
        if not is_holdout and not pub_all:
            if rec["clip_id"] in clip_seen:
                continue
            clip_seen.add(rec["clip_id"])
        pos = len(X)
        X.append(rec["x"])
        y.append(rec["label"])
        sw.append(1.2)
        tags.append("public")
        public_pos.append(pos)
        if is_holdout:
            public_holdout.append(pos)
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
    return X, y, sw, tags, holdout_idx, human_holdout, public_holdout


def train_variant(X, y, sw, tags, holdout_idx, hh_idx, ph_idx, cw_pow=1.0, mixup=0.0,
                   hid=32, epochs=200, seed=20261020):
    """带 cw 指数与 mixup 的训练变体；评估口径与 train() 一致。"""
    head = hm.ExpressionHead(seed=seed, hid=hid)
    # monkeypatch fit 的类别权重阻尼与 mixup：直接改 ExpressionHead.fit 太侵入，
    # 这里临时替换模块级函数最小侵入。
    orig_fit = hm.ExpressionHead.fit

    def fit(self, X_, y_, sw_=None, epochs=200, lr=0.005, seed=20261020,
            val_split=0.25, holdout_idx=None, early_stop=True, patience=25,
            smote=True, cw_pow=cw_pow, mixup=mixup):
        # ---- 与原版 fit 相同，仅 cw 指数与 mixup 两处不同 ----
        X_ = np.asarray(X_, dtype=np.float64)
        if X_.ndim == 1:
            X_ = X_.reshape(1, -1)
        y_idx = np.array([hm.LABELS.index(str(t)) for t in y_], dtype=np.int64)
        n = len(X_)
        sw_ = np.ones(n) if sw_ is None else np.asarray(sw_, dtype=np.float64)
        rng = np.random.default_rng(seed)
        self._init_params(rng)
        holdout = np.array(sorted({int(i) for i in (holdout_idx or []) if 0 <= int(i) < n}), dtype=np.int64)
        holdout_set = set(holdout.tolist())
        pool = np.array([i for i in range(n) if i not in holdout_set], dtype=np.int64)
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
        Xtr = X_[tr]
        self.mu = Xtr.mean(axis=0)
        self.sigma = np.maximum(Xtr.std(axis=0), 1e-3)
        if smote:
            Xfit, yfit, swfit = hm._smote_oversample(Xtr, y_idx[tr], sw_[tr], self.OUT_DIM, rng)
        else:
            Xfit, yfit, swfit = Xtr, y_idx[tr], sw_[tr]
        # mixup（只在训练折内，合成样本权重沿用父样本权重插值）
        if mixup > 0:
            m = len(Xfit)
            lam1 = rng.beta(mixup, mixup, size=m)
            perm = rng.permutation(m)
            lam_b = np.maximum(lam1, 1.0 - lam1)
            Xm = lam_b[:, None] * Xfit + (1.0 - lam_b)[:, None] * Xfit[perm]
            ym = np.where(lam_b >= 0.5, yfit, yfit[perm])
            swm = lam_b * swfit + (1.0 - lam_b) * swfit[perm]
            # 软目标也按插值系数混合（只对主导类给平滑质量）
            Tmix = lam_b[:, None] * hm.np.eye(self.OUT_DIM)[yfit] + \
                   (1.0 - lam_b)[:, None] * hm.np.eye(self.OUT_DIM)[yfit[perm]]
            Xfit, yfit, swfit = Xm, ym, swm
        else:
            Tmix = None
        counts = np.bincount(y_idx[tr], minlength=self.OUT_DIM).astype(np.float64)
        cw = np.where(counts > 0, counts.sum() / (self.OUT_DIM * np.maximum(counts, 1.0)), 0.0)
        cw = cw ** cw_pow
        eps_ls = 0.05
        n_tr = len(Xfit)
        T = np.full((n_tr, self.OUT_DIM), eps_ls / self.OUT_DIM)
        if Tmix is not None:
            T = Tmix * (1.0 - eps_ls) + eps_ls / self.OUT_DIM
        else:
            T[np.arange(n_tr), yfit] = 1.0 - eps_ls + eps_ls / self.OUT_DIM
        w = swfit * cw[yfit]
        w_sum = float(w.sum()) or 1.0
        params = [self.W1, self.b1, self.W2, self.b2]
        opt = hm._Adam(params, lr=lr)
        Xt = Xfit
        Xtn = self._norm(Xt)
        yv = y_idx[va]
        best_snapshot, best_score, bad, used_epochs = None, -1.0, 0, 0
        for ep in range(int(epochs)):
            h, p = self._forward(Xt)
            dz2 = (p - T) * (w / w_sum)[:, None]
            dW2 = h.T @ dz2
            db2 = dz2.sum(axis=0)
            dh = dz2 @ self.W2.T
            dz1 = dh * (1.0 - h * h)
            dW1 = Xtn.T @ dz1
            db1 = dz1.sum(axis=0)
            opt.step([dW1, db1, dW2, db2])
            used_epochs = ep + 1
            if early_stop and len(va):
                _, pv = self._forward(X_[va])
                mtr = hm._classification_metrics(pv.argmax(axis=1), yv)
                score = (mtr or {}).get("balanced_acc", 0.0) + (mtr or {}).get("macro_f1", 0.0)
                if score > best_score + 1e-4:
                    best_score, bad = score, 0
                    best_snapshot = [q.copy() for q in params]
                else:
                    bad += 1
                    if bad >= int(patience) and ep >= 39:
                        break
        if best_snapshot is not None:
            for q, snap in zip(params, best_snapshot):
                q[...] = snap
        val_metrics = hm._classification_metrics(
            self._forward(X_[va])[1].argmax(axis=1), yv) if len(va) else None
        metrics = {
            "val_acc": (val_metrics or {}).get("accuracy"),
            "balanced_acc": (val_metrics or {}).get("balanced_acc"),
            "macro_f1": (val_metrics or {}).get("macro_f1"),
            "train_samples": int(n_tr),
            "epochs": int(used_epochs),
        }
        self.meta = dict(metrics)
        return metrics

    hm.ExpressionHead.fit = fit
    try:
        metrics = head.fit(X, y, sw, epochs=epochs, seed=seed,
                           holdout_idx=holdout_idx)
    finally:
        hm.ExpressionHead.fit = orig_fit
    he = hm._confusion_subset(head, X, y, hh_idx)
    pe = hm._confusion_subset(head, X, y, ph_idx)
    return metrics, he, pe


def main():
    combos = [
        # (cw_pow, mixup, pub_all, n_dist)
        (1.0, 0.0, False, 260),
        (1.0, 0.0, True,  260),
        (1.0, 0.2, True,  260),
        (1.0, 0.2, True,  500),
        (1.0, 0.0, True,  500),
        (0.75, 0.2, True, 260),
        (1.0, 0.4, True,  260),
    ]
    data_cache = {}
    for pub_all in (False, True):
        for n_dist in (260, 500):
            data_cache[(pub_all, n_dist)] = assemble(pub_all=pub_all, n_dist=n_dist)
    print("%-28s %8s %8s %8s | %8s %8s %8s" % (
        "combo(cw_pow,mixup,pub_all,n_dist)", "h_acc", "h_bal", "h_f1",
        "p_acc", "p_bal", "p_f1"), flush=True)
    for cw_pow, mixup, pub_all, n_dist in combos:
        X, y, sw, tags, holdout_idx, hh, ph = data_cache[(pub_all, n_dist)]
        m, he, pe = train_variant(X, y, sw, tags, holdout_idx, hh, ph,
                                  cw_pow=cw_pow, mixup=mixup)
        ha, hb, hf = ((he or {}).get("accuracy"), (he or {}).get("balanced_acc"),
                      (he or {}).get("macro_f1"))
        pa, pb, pf = ((pe or {}).get("accuracy"), (pe or {}).get("balanced_acc"),
                      (pe or {}).get("macro_f1"))
        print("cw=%.2f mixup=%.1f pub_all=%-5s n_dist=%-3d %8s %8s %8s | %8s %8s %8s" % (
            cw_pow, mixup, pub_all, n_dist,
            _f(ha), _f(hb), _f(hf), _f(pa), _f(pb), _f(pf)), flush=True)


def _f(v):
    return "--" if v is None else "%.4f" % float(v)


if __name__ == "__main__":
    main()
