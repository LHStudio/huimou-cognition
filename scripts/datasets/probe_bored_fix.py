"""bored 蒸馏原型修正 + 样本权重调优的诚实外部评估（只读实验，不改生产权重）。

对比变体在 human 留出与 public 外部留出上的 accuracy / balanced_acc / macro_f1：
  base         当前生产逻辑
  w4/w6         human 样本权重 3.0 -> 4.0 / 6.0
  bored_real   bored 蒸馏原型改为真实 human bored 均值，且跳过规则打标校验
  bored_drop   完全不生成 bored 蒸馏样本（bored 只靠 human 标注）
  real_w4      bored_real + human 权重 4.0
双 seed 20261020 / 20261123。全部 monkeypatch 仅进程内生效。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np

from backend.vision import expression_head as hm
from backend.vision.expression import ExpressionAnalyzer
from scripts.datasets import grid_experiment as ge

SEEDS = (20261020, 20261123)
N_DIST = 500

# ---- 真实 human 各类 12 维均值（数据驱动，不编造） ----
store = hm.SampleStore(hm.SAMPLES_PATH)
local, _ = hm._capped_local_records(store.load())
by_label = {}
for r in local:
    if r.get("src") == "human":
        by_label.setdefault(r["label"], []).append(np.asarray(r["x"], dtype=float))
print("FEATURE_KEYS:", hm.FEATURE_KEYS)
human_means = {}
for lab in hm.LABELS:
    if lab in by_label:
        m = np.mean(by_label[lab], axis=0)
        human_means[lab] = m
        print("human %-9s n=%3d mean=%s" % (lab, len(by_label[lab]), np.round(m, 3)))
print("proto bored (current):", hm._DISTILL_PROTOS["bored"])
BORED_REAL = human_means.get("bored")
print("proto bored (real)   :", None if BORED_REAL is None else np.round(BORED_REAL, 3))


def distill_variant(n_per_class=500, seed=20261020):
    """可切换 bored 模式的蒸馏；其余类别与原 bootstrap_distill 完全一致。"""
    dist_seed = globals().get("_DISTILL_SEED", 20261020)
    mode = globals().get("_BORED_MODE", "base")
    rng = np.random.default_rng(dist_seed)
    X, y = [], []
    for label in hm.LABELS:
        if label == "bored" and mode == "drop":
            continue
        proto = np.array(hm._DISTILL_PROTOS[label], dtype=float)
        if label == "bored" and mode == "real" and BORED_REAL is not None:
            proto = BORED_REAL.copy()
        got, attempts = 0, 0
        max_attempts = n_per_class * 60
        while got < n_per_class and attempts < max_attempts:
            attempts += 1
            gain = rng.uniform(0.75, 1.25, size=len(hm.FEATURE_KEYS))
            x = np.clip(proto * gain + rng.normal(0, hm._DISTILL_SIGMA,
                        size=len(hm.FEATURE_KEYS)), 0.0, 1.0)
            if label == "bored" and mode == "real":
                X.append([round(float(v), 5) for v in x]); y.append(label); got += 1
                continue
            c, b, s = ExpressionAnalyzer.from_blendshapes(hm._feat_to_bs(x))
            if hm.label_from_scores(c, b, s) != label:
                continue
            if not hm._confident(label, c, b, s):
                continue
            X.append([round(float(v), 5) for v in x]); y.append(label); got += 1
    return X, y


hm.bootstrap_distill = distill_variant
orig_sw = dict(hm._SRC_WEIGHTS)

configs = [
    ("base",       "base", 3.0),
    ("w4",         "base", 4.0),
    ("w6",         "base", 6.0),
    ("bored_real", "real", 3.0),
    ("bored_drop", "drop", 3.0),
    ("real_w4",    "real", 4.0),
]

print("\n%-12s %6s | %7s %7s %7s | %7s %7s %7s" % (
    "variant", "humanW", "h_acc", "h_bal", "h_f1", "p_acc", "p_bal", "p_f1"))
for name, mode, hw in configs:
    res = {"h": [], "p": []}
    for seed in SEEDS:
        globals()["_BORED_MODE"] = mode
        globals()["_DISTILL_SEED"] = seed
        hm._SRC_WEIGHTS["human"] = hw
        X, y, sw, tags, holdout, hh, ph = ge.assemble(
            pub_all=True, n_dist=N_DIST, seed=seed)
        _m, he, pe = ge.train_variant(
            X, y, sw, tags, holdout, hh, ph, cw_pow=1.0, hid=64, seed=seed)
        res["h"].append(he or {})
        res["p"].append(pe or {})

    def avg(key, field):
        v = [(c or {}).get(field) for c in res[key]]
        v = [x for x in v if x is not None]
        return float(np.mean(v)) if v else float("nan")

    print("%-12s %6.1f | %7.4f %7.4f %7.4f | %7.4f %7.4f %7.4f" % (
        name, hw,
        avg("h", "accuracy"), avg("h", "balanced_acc"), avg("h", "macro_f1"),
        avg("p", "accuracy"), avg("p", "balanced_acc"), avg("p", "macro_f1")),
        flush=True)

hm._SRC_WEIGHTS.update(orig_sw)
print("\n(source weights restored in-process)")
