"""Train a research-only expression-head candidate on DevEmo+.

The dataset is CC BY-NC 4.0. This script intentionally writes model/evaluation
artifacts outside the repository by default and never copies source video frames
into the project. Use only for non-commercial research; do not redistribute the
dataset or assume the resulting weights are production/commercially cleared.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.vision import expression_head
from backend.vision.face_mesh import FaceMeshProcessor

DATASET_URL = "https://zenodo.org/api/records/21293919/files/devemo%2B.zip/content"
DATASET_MD5 = "c0c1f173805db03932a0bafaad6bbd85"
DATASET_DOI = "10.5281/zenodo.21293919"
LABEL_MAP = {"Neutral": "neutral", "Confusion": "confused", "Happiness": "happy"}
SAMPLE_FRACTIONS = (0.2, 0.5, 0.8)


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_dataset(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    request = urllib.request.Request(DATASET_URL, headers={"User-Agent": "huimou-cognition-research/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        actual = _md5(temporary)
        if actual != DATASET_MD5:
            raise ValueError(f"DevEmo+ MD5 mismatch: expected {DATASET_MD5}, got {actual}")
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return path


def _safe_extract_video(archive: zipfile.ZipFile, member: str, root: Path) -> Path:
    relative = PurePosixPath(member)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".mp4":
        raise ValueError(f"Unsafe dataset member: {member!r}")
    destination = root.joinpath(*relative.parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(member) as source, destination.open("wb") as target:
        shutil.copyfileobj(source, target, length=1024 * 1024)
    return destination


def _clip_features(video: Path, processor: FaceMeshProcessor) -> list[float] | None:
    capture = cv2.VideoCapture(str(video))
    try:
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if frame_count < 1:
            return None
        features = []
        for fraction in SAMPLE_FRACTIONS:
            capture.set(cv2.CAP_PROP_POS_FRAMES, min(frame_count - 1, int((frame_count - 1) * fraction)))
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            _faces, blendshapes = processor.process_full(frame)
            if blendshapes and blendshapes[0]:
                features.append(expression_head.extract_features(blendshapes[0]))
        if not features:
            return None
        return np.median(np.asarray(features, dtype=np.float64), axis=0).tolist()
    finally:
        capture.release()


def _group_split(rows: list[dict], seed: int) -> tuple[list[dict], list[dict]]:
    groups = sorted({row["participant"] for row in rows})
    all_labels = {row["label"] for row in rows}
    target_size = max(1, round(len(groups) * 0.25))
    best = None
    rng = random.Random(seed)
    for _ in range(5000):
        test_groups = set(rng.sample(groups, target_size))
        test = [row for row in rows if row["participant"] in test_groups]
        train = [row for row in rows if row["participant"] not in test_groups]
        c_test, c_train = Counter(row["label"] for row in test), Counter(row["label"] for row in train)
        if any(c_test[label] == 0 or c_train[label] < 2 for label in all_labels):
            continue
        score = abs(len(test) / len(rows) - 0.25)
        score += sum(abs(c_test[label] / len(test) - Counter(r["label"] for r in rows)[label] / len(rows))
                     for label in all_labels)
        if best is None or score < best[0]:
            best = (score, train, test)
    if best is None:
        raise RuntimeError("Could not form a participant-disjoint split with all mapped classes")
    return best[1], best[2]


def _metrics(y_true: list[str], y_pred: list[str]) -> dict:
    labels = ("neutral", "confused", "happy")
    cm = [[0] * len(labels) for _ in labels]
    for truth, pred in zip(y_true, y_pred):
        cm[labels.index(truth)][labels.index(pred)] += 1
    per_class = {}
    f1s = []
    recalls = []
    for i, label in enumerate(labels):
        tp = cm[i][i]
        support = sum(cm[i])
        predicted = sum(row[i] for row in cm)
        precision = tp / predicted if predicted else 0.0
        recall = tp / support if support else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0
        per_class[label] = {"support": support, "precision": round(precision, 4),
                            "recall": round(recall, 4), "f1": round(f1, 4)}
        if support:
            recalls.append(recall)
            f1s.append(f1)
    accuracy = sum(cm[i][i] for i in range(len(labels))) / max(1, len(y_true))
    majority = Counter(y_true).most_common(1)[0][1] / max(1, len(y_true))
    return {"n": len(y_true), "labels": list(labels), "confusion": cm,
            "accuracy": round(accuracy, 4), "balanced_accuracy": round(sum(recalls) / max(1, len(recalls)), 4),
            "macro_f1": round(sum(f1s) / max(1, len(f1s)), 4),
            "majority_baseline_accuracy": round(majority, 4), "per_class": per_class}


def train(zip_path: Path, output_dir: Path, seed: int = 20261109) -> dict:
    expected_md5 = DATASET_MD5
    actual_md5 = _md5(zip_path)
    if actual_md5 != expected_md5:
        raise ValueError(f"DevEmo+ MD5 mismatch: expected {expected_md5}, got {actual_md5}")

    output_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        metadata_name = next((name for name in archive.namelist()
                              if name.endswith("/devemo+.json")), None)
        if metadata_name is None:
            raise ValueError("Archive is missing devemo+.json")
        metadata = json.loads(archive.read(metadata_name).decode("utf-8"))
        rows = [item for item in metadata if item.get("label") in LABEL_MAP]
        rows.sort(key=lambda item: item.get("filename", ""))
        extracted = []
        with tempfile.TemporaryDirectory(prefix="huimou-devemo-plus-") as temp:
            root = Path(temp)
            for item in rows:
                member = str(PurePosixPath(metadata_name).parent / item["filename"])
                extracted.append((item, _safe_extract_video(archive, member, root)))

            processor = FaceMeshProcessor()
            usable = []
            no_face = 0
            try:
                for index, (item, video) in enumerate(extracted, 1):
                    features = _clip_features(video, processor)
                    if features is None:
                        no_face += 1
                        continue
                    usable.append({"participant": str(item["participant"]),
                                   "label": LABEL_MAP[item["label"]], "x": features})
                    if index % 25 == 0 or index == len(extracted):
                        print(f"processed={index}/{len(extracted)} usable={len(usable)} no_face={no_face}", flush=True)
            finally:
                processor.close()

    if len(usable) < 30:
        raise RuntimeError(f"Too few face-detected clips for evaluation: {len(usable)}")
    train_rows, test_rows = _group_split(usable, seed)
    x_train = [row["x"] for row in train_rows]
    y_train = [row["label"] for row in train_rows]
    model = expression_head.ExpressionHead(seed=seed)
    fit_meta = model.fit(x_train, y_train, epochs=240, seed=seed, val_split=0.2)
    y_test = [row["label"] for row in test_rows]
    y_pred = [expression_head.LABELS[int(np.argmax(model.predict_proba(row["x"]))) ] for row in test_rows]
    metrics = _metrics(y_test, y_pred)
    metrics.update({
        "dataset": "DevEmo+",
        "doi": DATASET_DOI,
        "license": "CC BY-NC 4.0",
        "source_md5": actual_md5,
        "mapped_labels": LABEL_MAP,
        "mapped_clips_in_metadata": len(rows),
        "clips_with_faces": len(usable),
        "clips_without_detected_face": no_face,
        "train_participants": len({row["participant"] for row in train_rows}),
        "test_participants": len({row["participant"] for row in test_rows}),
        "train_samples": len(train_rows),
        "train_label_counts": dict(Counter(row["label"] for row in train_rows)),
        "test_label_counts": dict(Counter(row["label"] for row in test_rows)),
        "training_internal_val_accuracy": fit_meta.get("val_acc"),
        "test_protocol": "participant-disjoint 25% holdout; one median 12-D FaceMesh blendshape vector per clip",
        "not_evaluated_labels": ["thinking", "bored"],
        "noncommercial_research_only": True,
    })
    model.meta = {"source": "devemo_plus_research_only", "dataset_doi": DATASET_DOI,
                  "license": "CC BY-NC 4.0", "labels_seen": ["neutral", "confused", "happy"],
                  "note": "Research-only candidate. Not a production deployment artifact.",
                  "feature_keys": list(expression_head.FEATURE_KEYS)}
    (output_dir / "expression_head.json").write_text(
        json.dumps(model.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "evaluation.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, help="Official DevEmo+ zip; downloaded outside the repo if omitted")
    parser.add_argument("--download", action="store_true", help="Download the official CC BY-NC dataset to --zip/default path")
    parser.add_argument("--output", type=Path, help="Output folder (default: local research cache outside the repo)")
    parser.add_argument("--seed", type=int, default=20261109)
    args = parser.parse_args()
    cache_root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "huimou-cognition" / "research" / "devemo-plus"
    zip_path = args.zip or cache_root / "devemo+.zip"
    output_dir = args.output or cache_root
    if args.download:
        download_dataset(zip_path)
    if not zip_path.is_file():
        parser.error(f"dataset zip does not exist: {zip_path}; pass --download or --zip PATH")
    metrics = train(zip_path, output_dir, seed=args.seed)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"research artifacts: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
