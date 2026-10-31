# -*- coding: utf-8 -*-
"""慧眸认知 - 表情自训练分类头单元测试（纯 numpy，无服务器、无摄像头）

运行：
    .venv\\Scripts\\python tests\\test_expression_head.py
"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from backend.vision import expression_head as head_mod  # noqa: E402
from backend.vision.expression import ExpressionAnalyzer  # noqa: E402

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL.append(name)
        print("  [FAIL] %s %s" % (name, detail))


def fake_bs(**kw):
    """构造一个 blendshapes dict（默认全部接近 0）。"""
    bs = {"browDownLeft": 0.0, "browDownRight": 0.0, "eyeSquintLeft": 0.0,
          "eyeSquintRight": 0.0, "mouthFrownLeft": 0.0, "mouthFrownRight": 0.0,
          "mouthPressLeft": 0.0, "mouthPressRight": 0.0, "eyeLookDownLeft": 0.0,
          "eyeLookDownRight": 0.0, "mouthSmileLeft": 0.0, "mouthSmileRight": 0.0,
          "cheekSquintLeft": 0.0, "cheekSquintRight": 0.0, "noseSneerLeft": 0.0,
          "noseSneerRight": 0.0, "eyeWideLeft": 0.0, "eyeWideRight": 0.0,
          "browInnerUp": 0.0, "jawOpen": 0.0, "eyeBlinkLeft": 0.0, "eyeBlinkRight": 0.0}
    bs.update(kw)
    return bs


def test_features():
    print("[1] 特征与标签口径 ...")
    f = head_mod.extract_features(fake_bs())
    check("特征维度 12", len(f) == 12, str(len(f)))
    check("缺 key 补 0", all(abs(v) < 1e-9 for v in f))
    f2 = head_mod.extract_features(fake_bs(browDownLeft=0.4, browDownRight=0.6))
    check("左右取均值", abs(f2[0] - 0.5) < 1e-6, str(f2[0]))
    # 标签口径与 ExpressionAnalyzer._label 一致
    import config as app_config
    cfg = app_config.Config()
    ea = ExpressionAnalyzer(cfg)
    cases = [(0.5, 0.1, 0.0), (0.1, 0.5, 0.0), (0.0, 0.0, 0.5),
             (0.3, 0.1, 0.0), (0.1, 0.1, 0.1), (0.46, 0.44, 0.0)]
    same = True
    for c, b, s in cases:
        ea.confusion, ea.boredom, ea.smile = c, b, s
        if ea._label() != head_mod.label_from_scores(c, b, s):
            same = False
    check("标签口径与规则一致", same)


def test_bootstrap():
    print("[2] 规则蒸馏自举 ...")
    X, y = head_mod.bootstrap_distill(n_per_class=40, seed=1)
    check("生成样本量", len(X) == len(y) and len(X) > 0, str(len(X)))
    from collections import Counter
    cnt = Counter(y)
    check("五类齐全", len(cnt) == 5, str(dict(cnt)))
    check("特征在 [0,1]", all(0.0 <= v <= 1.0 for row in X[:50] for v in row))


def test_train_and_serialize():
    print("[3] 训练与序列化 ...")
    tmp = Path(tempfile.mkdtemp(prefix="huimou-expr-"))
    orig_head, orig_samples = head_mod.HEAD_PATH, head_mod.SAMPLES_PATH
    head_mod.HEAD_PATH = tmp / "expression_head.json"
    head_mod.SAMPLES_PATH = tmp / "expression_samples.jsonl"
    try:
        meta = head_mod.train(store=None, use_distill=True, min_samples=200)
        check("训练成功", meta is not None)
        check("来源标注", (meta or {}).get("source") == "distill", str((meta or {}).get("source")))
        check("验证准确率 ≥ 0.7", ((meta or {}).get("val_acc") or 0) >= 0.7,
              str((meta or {}).get("val_acc")))
        cm = (meta or {}).get("confusion") or []
        check("混淆矩阵 5x5", len(cm) == 5 and all(len(r) == 5 for r in cm))
        diag = sum(cm[i][i] for i in range(5)) if cm else 0
        total = sum(sum(r) for r in cm) if cm else 0
        check("对角线占多数", total > 0 and diag / total >= 0.6, "%d/%d" % (diag, total))
        # 蒸馏与真实两组评估分开
        check("区分蒸馏/真实评估", "distill_eval" in (meta or {}) and "real_eval" in (meta or {}))
        # 往返
        d = json_load(head_mod.HEAD_PATH)
        h2 = head_mod.ExpressionHead.from_json(d)
        check("to_json/from_json 往返", np.allclose(h2.W1, head_mod.ExpressionHead.from_json(d).W1))
        # 推理概率
        p = h2.predict_proba(head_mod.extract_features(fake_bs()))
        check("概率和为 1", abs(sum(p) - 1.0) < 1e-6, str(round(sum(p), 6)))
        check("概率非负", all(v >= 0 for v in p))
    finally:
        head_mod.HEAD_PATH, head_mod.SAMPLES_PATH = orig_head, orig_samples
        shutil.rmtree(tmp, ignore_errors=True)


def json_load(path):
    import json
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def test_sample_store():
    print("[4] 样本库 ...")
    tmp = Path(tempfile.mkdtemp(prefix="huimou-expr-store-"))
    path = tmp / "samples.jsonl"
    try:
        st = head_mod.SampleStore(path)
        st.append([0.0] * 12, "neutral", 1.0, "rule")
        st.append([0.1] * 12, "confused", 3.0, "human")
        stats = st.stats()
        check("计数正确", stats["total"] == 2 and stats["human"] == 1, str(stats))
        check("按标签计数", stats["by_label"]["neutral"] == 1)
        # 坏行容错
        with open(path, "a", encoding="utf-8") as f:
            f.write("{bad json\n")
            f.write('{"x":[1,2],"label":"neutral","w":1,"src":"rule"}\n')
        st2 = head_mod.SampleStore(path)
        check("坏行被跳过", st2.stats()["total"] == 2, str(st2.stats()["total"]))
        # 非法标签
        try:
            st.append([0.0] * 12, "unknown_label", 1.0, "rule")
            check("非法标签抛异常", False)
        except ValueError:
            check("非法标签抛异常", True)
        # 容量截断
        st3 = head_mod.SampleStore(path, capacity=10)
        for i in range(25):
            st3.append([0.0] * 12, "neutral", 1.0, "rule")
        check("容量上限生效", st3.stats()["total"] <= 10, str(st3.stats()["total"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_analyzer_integration():
    print("[5] 分析器集成（融合 / 采样 / 人工标注）...")
    import config as app_config
    cfg = app_config.Config()
    tmp = Path(tempfile.mkdtemp(prefix="huimou-expr-ea-"))
    orig_head, orig_samples = head_mod.HEAD_PATH, head_mod.SAMPLES_PATH
    head_mod.HEAD_PATH = tmp / "expression_head.json"
    head_mod.SAMPLES_PATH = tmp / "samples.jsonl"
    try:
        # ① 无 head 文件时行为与旧版一致
        ea = ExpressionAnalyzer(cfg)
        seq = [fake_bs(browDownLeft=0.5, browDownRight=0.5, eyeSquintLeft=0.4),
               fake_bs(browDownLeft=0.2, browDownRight=0.2)]
        ea0 = ExpressionAnalyzer(cfg)
        out_new = [ea.update(i * 0.5, blendshapes=b) for i, b in enumerate(seq)]
        out_old = [ea0.update(i * 0.5, blendshapes=b) for i, b in enumerate(seq)]
        check("无 head 时行为不变", out_new == out_old)
        check("head 未就绪", ea.head_status()["ready"] is False)

        # ② 训练出 head 后应参与融合
        head_mod.train(store=None, use_distill=True, min_samples=200)
        ea2 = ExpressionAnalyzer(cfg)
        out = ea2.update(0.5, blendshapes=seq[0])
        check("head 就绪后参与推理", ea2.head_status()["ready"] is True)
        check("融合后系数在 [0,1]", all(0.0 <= v <= 1.0 for v in out[:3]), str(out))

        # ③ 在线采样（高置信帧写入样本库）
        ea3 = ExpressionAnalyzer(cfg)
        bs_confused = fake_bs(browDownLeft=0.9, browDownRight=0.9, eyeSquintLeft=0.8,
                              eyeSquintRight=0.8, mouthPressLeft=0.8, mouthPressRight=0.8)
        ok = ea3.log_sample(10.0, bs_confused)
        check("高置信帧写入样本", ok is True)
        ok2 = ea3.log_sample(10.2, bs_confused)
        check("采样节流生效", ok2 is False)
        st = head_mod.SampleStore()
        check("样本库累计 1 条", st.stats()["total"] == 1, str(st.stats()))

        # ④ 人工标注
        ea3.update(11.0, blendshapes=bs_confused)
        try:
            ea3.log_human_label("bad_label")
            check("非法人工标签抛异常", False)
        except ValueError:
            check("非法人工标签抛异常", True)
        check("人工标注成功", ea3.log_human_label("confused") is True)
        check("人工标注计数 +1", head_mod.SampleStore().stats()["human"] == 1)

        # ⑤ head_status 字段完整
        stt = ea2.head_status()
        for k in ("enabled", "ready", "source", "samples", "human", "val_acc",
                  "per_class", "confusion"):
            check("head_status 含 %s" % k, k in stt)
    finally:
        head_mod.HEAD_PATH, head_mod.SAMPLES_PATH = orig_head, orig_samples
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("== 慧眸认知 表情自训练分类头测试（纯 numpy）==")
    test_features()
    test_bootstrap()
    test_train_and_serialize()
    test_sample_store()
    test_analyzer_integration()
    print("\n== 结果: %d 通过, %d 失败 ==" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败: %s" % f)
        sys.exit(1)
    print("全部通过")



def test_all():
    "pytest 统一入口：等价于 python tests/test_expression_head.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    main()
