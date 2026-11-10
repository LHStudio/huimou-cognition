"""重训表情分类头 + 与旧权重的诚实对比（非商用研究用）。

对比口径（两个模型在同一批「从未训练过」的样本上评估，避免自证）：
  * 公开集 validation/test 帧：旧权重从未见过任何公开数据；新权重只把
    train-split 每 clip 1 帧放进训练池，validation/test 全程隔离。
    因此这一组是干净的跨人/跨场次外部对比。
  * 旧混合留出 real_eval：保留旧口径作为 ablation 参照（含规则伪标签，
    会被 neutral 多数类刷高，不作为结论依据）。
  * 本地纯人工留出 human_eval：新权重训练期隔离；旧权重训练时用过全部
    人工样本，故只作方向性参考，不拿来宣称提升。

产出 scripts/datasets/retrain_report.json 并打印紧凑摘要。
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np

from backend.vision import expression_head as hm

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "data" / "expression_head.baseline.json"
HEAD = ROOT / "data" / "expression_head.json"
PUBLIC = ROOT / "data" / "expression_public.jsonl"
REPORT = ROOT / "scripts" / "datasets" / "retrain_report.json"


def eval_head(head, records):
    """在给定 [{x,label}] 上算 accuracy / balanced_acc / macro_f1。"""
    if not records:
        return None
    X = np.asarray([r["x"] for r in records], dtype=np.float64)
    y = [hm.LABELS.index(r["label"]) for r in records]
    pred = head.predict_proba(X).argmax(axis=1)
    return hm._classification_metrics(pred, y)


def public_holdout_records():
    """只取 validation/test —— 两个模型都没在这批帧上训练过。"""
    out = []
    for r in hm.load_public(PUBLIC):
        if r["split"] != "train":
            out.append(r)
    return out


def train_records(store):
    """新权重训练池里的 train-split 每 clip 1 帧（用于统计，不参与对比评估）。"""
    seen, out = set(), []
    for r in hm.load_public(PUBLIC):
        if r["split"] == "train" and r["clip_id"] not in seen:
            seen.add(r["clip_id"])
            out.append(r)
    return out


def main():
    t0 = time.perf_counter()
    public_ho = public_holdout_records()
    print("public holdout frames=%d by_label=%s" % (
        len(public_ho),
        {k: sum(1 for r in public_ho if r["label"] == k) for k in hm.LABELS}),
        flush=True)
    if len(public_ho) < 30:
        raise SystemExit("公开集外部留出样本不足（<30），先跑 fetch_public_balanced.py")

    # ---- 旧权重 ----
    old = None
    if BASELINE.exists():
        old = hm.ExpressionHead.from_json(json.loads(BASELINE.read_text(encoding="utf-8")))
        old_eval = eval_head(old, public_ho)
    else:
        old_eval = None
    print("baseline public_eval:", json.dumps(old_eval, ensure_ascii=False)[:400], flush=True)

    # ---- 新训练 ----
    store = hm.SampleStore(hm.SAMPLES_PATH)
    meta = hm.train(store=store, use_distill=True, min_samples=200,
                    epochs=200, seed=20261020, use_public=True,
                    public_path=str(PUBLIC))
    if meta is None:
        raise SystemExit("train() returned None（样本不足）")
    new = hm.ExpressionHead.from_json(json.loads(HEAD.read_text(encoding="utf-8")))
    new_eval = eval_head(new, public_ho)
    print("new public_eval:", json.dumps(new_eval, ensure_ascii=False)[:400], flush=True)

    # ---- 旧口径 ablation（来自基线记录）----
    baseline_file = ROOT / "scripts" / "datasets" / "baseline_metrics.json"
    old_real = {}
    if baseline_file.exists():
        old_real = json.loads(baseline_file.read_text(encoding="utf-8")).get("real_eval") or {}

    def delta(key):
        a = (old_eval or {}).get(key)
        b = (new_eval or {}).get(key)
        return None if a is None or b is None else round(b - a, 4)

    report = {
        "generated_at": int(time.time()),
        "public_dataset": meta.get("public_dataset"),
        "public_samples": meta.get("public_samples"),
        "public_train_clips": meta.get("public_train_clips"),
        "public_holdout_frames": len(public_ho),
        "rule_cap_per_class": meta.get("rule_cap_per_class"),
        "rule_dropped": meta.get("rule_dropped"),
        "baseline": {
            "reported_val_acc": 0.6455,
            "real_eval_ablation": {k: old_real.get(k) for k in
                                   ("n", "accuracy", "balanced_acc", "macro_f1",
                                    "majority_baseline")},
            "public_eval_external": old_eval,
        },
        "new": {
            "source": meta.get("source"),
            "samples": meta.get("samples"),
            "real_samples": meta.get("real_samples"),
            "human_samples": meta.get("human_samples"),
            "epochs": meta.get("epochs"),
            "val_acc": meta.get("val_acc"),
            "balanced_acc": meta.get("balanced_acc"),
            "macro_f1": meta.get("macro_f1"),
            "majority_baseline": meta.get("majority_baseline"),
            "human_eval": meta.get("human_eval"),
            "public_eval": meta.get("public_eval"),
            "real_eval_ablation": meta.get("real_eval"),
            "public_eval_external": new_eval,
        },
        "external_delta": {
            "accuracy": delta("accuracy"),
            "balanced_acc": delta("balanced_acc"),
            "macro_f1": delta("macro_f1"),
        },
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n==== SUMMARY ====")
    print("baseline external: acc=%s bal=%s f1=%s" % (
        _p((old_eval or {}).get("accuracy")), _p((old_eval or {}).get("balanced_acc")),
        _p((old_eval or {}).get("macro_f1"))))
    print("new      external: acc=%s bal=%s f1=%s" % (
        _p((new_eval or {}).get("accuracy")), _p((new_eval or {}).get("balanced_acc")),
        _p((new_eval or {}).get("macro_f1"))))
    print("delta              :", report["external_delta"])
    print("human_eval         :", json.dumps(meta.get("human_eval"), ensure_ascii=False)[:300])
    print("report ->", REPORT)


def _p(v):
    return "--" if v is None else "%.4f" % float(v)


if __name__ == "__main__":
    main()
