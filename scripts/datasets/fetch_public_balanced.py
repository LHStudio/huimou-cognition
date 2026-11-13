"""按情绪分块 + 均匀撒点抓取公开集 blendshape 序列（非商用研究用）。

数据集 myned-ai/audio2face-mediapipe-arkit-teacher（CC-BY-NC-4.0）在 HF
datasets-server /rows API 里按 emotion_label 分块排序；顺序扫 offset 只会拿到
第一块（angry）。本脚本改用两路取样：

  1) 锚点取样：按已探测的各情绪块起始 offset 各取一页，保证 7 类都覆盖；
  2) 均匀撒点：在每个 split 全范围等距补若干页，覆盖 RAVDESS/SAVEE 等
     不同 source、不同演员，避免单一片段近重复。

每行取 5 帧，过滤 face_conf < 0.5 与眨眼帧，52 维 ARKit blendshape 经项目
extract_features 转成 12 维特征，输出 data/expression_public.jsonl：
{x[12], emotion, split, clip_id, source, actor_id}。情绪 -> 5 类学习状态的
映射留到训练期由 expression_head.PUBLIC_EMOTION_MAP 完成，便于审计。
"""
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx
import numpy as np

from backend.vision import expression_head as head_mod

DATASET = "myned-ai/audio2face-mediapipe-arkit-teacher"
ROWS_API = "https://datasets-server.huggingface.co/rows"
# sad 不再抓取：公开 sad 与 neutral 在 12 维 blendshape 上几乎重合，且与本地
# bored 定义域（eyeLookDown≈1 + mouthFrown 高）方向相反，映射进训练只会注入
# 标签噪声（见 backend/vision/expression_head.py PUBLIC_EMOTION_DROP 注释）。
EMOTIONS = ("neutral", "happy", "surprised", "angry", "fear", "disgust")

# 各 split 的 num_rows_total 与情绪块锚点（由 /rows 探测得到，见基线记录）。
# 锚点只是取样位置；每行仍以返回的 emotion_label 实际归类，边界漂移不会误标。
SPLIT_META = {
    "train": {
        "total": 13233,
        "anchors": (0, 1890, 2835, 3780, 4725, 5670, 6615, 7560,
                    8505, 9450, 10395, 11340, 12285, 13200),
        "scatter": 18,
        "cap": 14,       # 每个情绪最多保留的 clip 数
    },
    "validation": {
        "total": 740,
        "anchors": (0, 104, 156, 208, 260, 312, 364, 416, 468,
                    520, 572, 624, 676, 716),
        "scatter": 12,
        "cap": 10,
    },
    "test": {
        "total": 730,
        "anchors": (0, 104, 156, 208, 260, 312, 364, 416, 468,
                    520, 572, 624, 676, 710),
        "scatter": 12,
        "cap": 10,
    },
}
PAGE = 12               # 实测 /rows length=12 不截断 mp_bs
FRAMES_PER_CLIP = 5
FACE_CONF_MIN = 0.5
EYEBLINK_MAX = 0.35     # README 指出 eyeSquint 在眨眼时误触发，丢掉闭眼帧

# canonical MediaPipe FaceLandmarker ARKit-52 顺序（mouthSmileLeft/Right = 43/44）
ARKIT52 = (
    "browDownLeft", "browDownRight", "browInnerUp",
    "browOuterUpLeft", "browOuterUpRight", "cheekPuff",
    "cheekSquintLeft", "cheekSquintRight", "eyeBlinkLeft", "eyeBlinkRight",
    "eyeLookDownLeft", "eyeLookDownRight", "eyeLookInLeft", "eyeLookInRight",
    "eyeLookOutLeft", "eyeLookOutRight", "eyeLookUpLeft", "eyeLookUpRight",
    "eyeSquintLeft", "eyeSquintRight", "eyeWideLeft", "eyeWideRight",
    "jawForward", "jawLeft", "jawOpen", "jawRight", "mouthClose",
    "mouthDimpleLeft", "mouthDimpleRight", "mouthFrownLeft", "mouthFrownRight",
    "mouthFunnel", "mouthLeft", "mouthLowerDownLeft", "mouthLowerDownRight",
    "mouthPressLeft", "mouthPressRight", "mouthPucker", "mouthRight",
    "mouthRollLower", "mouthRollUpper", "mouthShrugLower", "mouthShrugUpper",
    "mouthSmileLeft", "mouthSmileRight", "mouthStretchLeft", "mouthStretchRight",
    "mouthUpperUpLeft", "mouthUpperUpRight", "noseSneerLeft", "noseSneerRight",
    "tongueOut",
)
assert len(ARKIT52) == 52


def safe_get(client, params, attempts=14):
    last = None
    for i in range(attempts):
        try:
            r = client.get(ROWS_API, params=params)
            if r.status_code == 200:
                return r.json()
            last = "HTTP %d %s" % (r.status_code, r.text[:100])
        except Exception as exc:
            last = "%s %s" % (type(exc).__name__, str(exc)[:90])
        # 429 是限流，短重试只会加深惩罚；指数退避到 60s 上限
        delay = min(60.0, 2.5 * (1.7 ** i)) if "HTTP 429" in str(last) else 1.0 + i
        print("  retry %d (sleep %.0fs): %s" % (i + 1, delay, last), flush=True)
        time.sleep(delay)
    print("  SKIP offset=%s after %d tries" % (params.get("offset"), attempts), flush=True)
    return None


def main(out_path):
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    emotions, by_split, clips, skipped = Counter(), Counter(), 0, Counter()
    started = time.time()
    with httpx.Client(timeout=httpx.Timeout(15, read=150), follow_redirects=True,
                      verify=False) as client, out.open("w", encoding="utf-8") as fh:
        for split, meta in SPLIT_META.items():
            total, cap = meta["total"], meta["cap"]
            seen_clips = set()
            per_emo = Counter()
            offsets = list(meta["anchors"])
            offsets += [int(v) for v in np.linspace(0, max(0, total - PAGE),
                                                    int(meta["scatter"]))]
            # 去重且保序，锚点优先
            offsets = sorted(dict.fromkeys(max(0, min(total - 1, o)) for o in offsets),
                             key=lambda o: (o not in meta["anchors"], o))
            print("split %s: total=%d offsets=%d cap/emotion=%d" % (
                split, total, len(offsets), cap), flush=True)
            for oi, off in enumerate(offsets):
                d = safe_get(client, {"dataset": DATASET, "config": "default",
                                      "split": split, "offset": off, "length": PAGE})
                if not d:
                    skipped["fetch_failed"] += 1
                    continue
                rows = d.get("rows") or []
                for item in rows:
                    if item.get("truncated_cells"):
                        skipped["truncated"] += 1
                        continue
                    row = item.get("row") or {}
                    emo = str(row.get("emotion_label") or "").strip().lower()
                    if emo not in EMOTIONS:
                        skipped["unknown_emo"] += 1
                        continue
                    cid = str(row.get("clip_id") or "")
                    if cid in seen_clips or per_emo[emo] >= cap:
                        skipped["dup_or_cap"] += 1
                        continue
                    frames = row.get("mp_bs") or []
                    conf = row.get("face_conf") or []
                    if not frames or any(len(f) != 52 for f in frames):
                        skipped["bad_shape"] += 1
                        continue
                    idxs = [i for i in np.linspace(
                        0, len(frames) - 1,
                        min(FRAMES_PER_CLIP, len(frames)), dtype=int)
                        if (not conf or i >= len(conf)
                            or float(conf[i]) >= FACE_CONF_MIN)]
                    kept = 0
                    for i in idxs:
                        x = head_mod.extract_features(dict(zip(ARKIT52, frames[i])))
                        if float(x[11]) > EYEBLINK_MAX:      # eyeBlink 维度
                            skipped["blink"] += 1
                            continue
                        rec = {"x": [round(float(v), 5) for v in x],
                               "emotion": emo, "split": split,
                               "clip_id": cid, "source": row.get("source"),
                               "actor_id": row.get("actor_id")}
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        emotions[emo] += 1
                        by_split[split] += 1
                        kept += 1
                    if kept:
                        seen_clips.add(cid)
                        per_emo[emo] += 1
                        clips += 1
                if oi % 5 == 0 or oi == len(offsets) - 1:
                    print("  %s offsets=%d/%d clips=%d frames=%d emo=%s elapsed=%.0fs" % (
                        split, oi + 1, len(offsets), clips, sum(emotions.values()),
                        dict(per_emo), time.time() - started), flush=True)
                time.sleep(1.2)     # 主动限速，避免 datasets-server 429
                # 7 类都到 cap 就提前收工
                if all(per_emo[e] >= cap for e in EMOTIONS):
                    print("  %s all emotions reached cap, stop early" % split, flush=True)
                    break
    print("DONE clips=%d frames=%d emotions=%s by_split=%s skipped=%s elapsed=%.0fs" % (
        clips, sum(emotions.values()), dict(emotions), dict(by_split),
        dict(skipped), time.time() - started), flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/expression_public.jsonl")
