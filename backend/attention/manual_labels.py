"""Local human corrections for the distraction predictor.

Only numeric session features and the user's binary judgment are persisted;
frames, screenshots, and raw camera images are never written by this store.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path

import config as app_config

LABELS = ("not_distracted", "distracted")
SAMPLE_PATH = Path(app_config.DATA_DIR) / "distraction_labels.jsonl"
_LOCK = threading.Lock()


class DistractionLabelStore:
    """A small JSONL store with one replaceable label per 15-second target window."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path(SAMPLE_PATH)

    def load(self) -> list[dict]:
        out = []
        try:
            with self.path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        x = [float(v) for v in row["x"]]
                        series = [[float(v) for v in step] for step in row["series"]]
                        label = str(row["label"])
                        if (len(x) != 10 or len(series) != 60 or any(len(step) != 8 for step in series)
                                or label not in LABELS
                                or not all(math.isfinite(v) for v in x)
                                or not all(math.isfinite(v) for step in series for v in step)):
                            continue
                        out.append({
                            "session_id": str(row["session_id"]),
                            "started_at": float(row["started_at"]),
                            "start_index": int(row["start_index"]),
                            "label": label,
                            "x": x,
                            "series": series,
                            "created_at": int(row.get("created_at", 0)),
                        })
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
        except OSError:
            pass
        return out

    def append(self, row: dict) -> dict:
        label = str(row.get("label") or "")
        if label not in LABELS:
            raise ValueError("label must be 'not_distracted' or 'distracted'")
        sample = {
            "session_id": str(row.get("session_id") or ""),
            "started_at": float(row.get("started_at") or 0.0),
            "start_index": int(row.get("start_index") or 0),
            "label": label,
            "x": [float(v) for v in row["x"]],
            "series": [[float(v) for v in step] for step in row["series"]],
            "created_at": int(time.time()),
        }
        if (not sample["session_id"] or len(sample["x"]) != 10 or len(sample["series"]) != 60
                or any(len(step) != 8 for step in sample["series"])
                or not all(math.isfinite(v) for v in sample["x"])
                or not all(math.isfinite(v) for step in sample["series"] for v in step)):
            raise ValueError("invalid feature sample")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            rows = self.load()
            key = (sample["session_id"], sample["start_index"])
            replaced = False
            for index, old in enumerate(rows):
                if (old["session_id"], old["start_index"]) == key:
                    rows[index] = sample
                    replaced = True
                    break
            if not replaced:
                rows.append(sample)
            fd, tmp_name = tempfile.mkstemp(prefix="distraction-labels-", suffix=".tmp",
                                            dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    for item in rows:
                        stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp_name, self.path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        return {"replaced": replaced, "stats": self.stats()}

    def stats(self) -> dict:
        rows = self.load()
        by_label = dict.fromkeys(LABELS, 0)
        for row in rows:
            by_label[row["label"]] += 1
        return {"total": len(rows), "by_label": by_label,
                "sessions": len({row["session_id"] for row in rows})}
