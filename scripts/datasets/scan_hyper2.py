# -*- coding: utf-8 -*-
"""细扫 hid 与 label smoothing / cw_pow，双 seed 取稳健均值。

复用 grid_experiment 装配；train_variant 当前不支持 eps_ls 参数，
这里只在 hid/cw 维度做双 seed 确认，eps 留作下一步候选。
只读实验，不改生产权重。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.datasets.grid_experiment import assemble, train_variant

PUBLIC = Path(__file__).resolve().parents[2] / "data" / "expression_public.jsonl"
X, y, sw, tags, holdout, hh, ph = assemble(pub_all=True, n_dist=260)

def f(v):
    return 0.0 if v is None else float(v)

print("samples=%d holdout=%d human=%d public=%d" % (len(X), len(holdout), len(hh), len(ph)), flush=True)
print("%-18s %8s %8s %8s | %8s %8s %8s" % (
    "combo", "p_acc", "p_bal", "p_f1", "h_acc", "h_bal", "h_f1"), flush=True)

for hid in (56, 64, 72, 80, 96):
    for cw in (1.0, 0.85):
        accs, f1s, hacc, hf1 = [], [], [], []
        for seed in (20261020, 20261123):
            m, he, pe = train_variant(X, y, sw, tags, holdout, hh, ph,
                                      hid=hid, cw_pow=cw, mixup=0.0, seed=seed)
            accs.append(f((pe or {}).get("accuracy")))
            f1s.append(f((pe or {}).get("macro_f1")))
            hacc.append(f((he or {}).get("accuracy")))
            hf1.append(f((he or {}).get("macro_f1")))
        print("hid=%-3d cw=%-4.2f  %8.4f %8s %8.4f | %8.4f %8s %8.4f (p_f1 seeds=%s)" % (
            hid, cw,
            sum(accs)/len(accs), "--", sum(f1s)/len(f1s),
            sum(hacc)/len(hacc), "--", sum(hf1)/len(hf1),
            [round(v,4) for v in f1s],
        ), flush=True)
