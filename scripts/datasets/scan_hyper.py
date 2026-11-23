# -*- coding: utf-8 -*-
"""扫描 hid 宽度与 cw_pow，找出对公开外部留出 macro_f1 最有效的旋钮。

复用 grid_experiment.assemble / train_variant 的诚实口径（public_holdout 全程隔离）。
只读实验，不改生产权重。结果打印到 stdout。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np
from backend.vision import expression_head as hm
from scripts.datasets.grid_experiment import assemble, train_variant

PUBLIC = Path(__file__).resolve().parents[2] / "data" / "expression_public.jsonl"
X, y, sw, tags, holdout, hh, ph = assemble(pub_all=True, n_dist=260)

print("samples=%d holdout=%d human=%d public=%d" % (len(X), len(holdout), len(hh), len(ph)), flush=True)
print("%-22s %8s %8s %8s | %8s %8s %8s" % (
    "combo(hid,cw_pow)", "h_acc", "h_bal", "h_f1", "p_acc", "p_bal", "p_f1"), flush=True)

def f(v):
    return "--" if v is None else "%.4f" % float(v)

for hid in (16, 24, 32, 48, 64):
    for cw_pow in (1.0, 0.75):
        m, he, pe = train_variant(X, y, sw, tags, holdout, hh, ph,
                                  hid=hid, cw_pow=cw_pow, mixup=0.0)
        print("hid=%-3d cw=%-4.2f        %8s %8s %8s | %8s %8s %8s" % (
            hid, cw_pow,
            f((he or {}).get("accuracy")), f((he or {}).get("balanced_acc")), f((he or {}).get("macro_f1")),
            f((pe or {}).get("accuracy")), f((pe or {}).get("balanced_acc")), f((pe or {}).get("macro_f1")),
        ), flush=True)
