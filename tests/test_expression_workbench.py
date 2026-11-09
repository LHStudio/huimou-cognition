"""Expression-label workflow: paired local capture, one-use labels, and guarded training."""
import base64
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.vision import register
from backend.vision import expression_head as head_mod
from backend.vision.expression import ExpressionAnalyzer


class FakePipeline:
    def __init__(self, mode="camera"):
        self.mode = mode
        self.video_available = mode == "camera"
        self.clock = 12.5
        self._capture = {
            "jpeg": b"test-jpeg",
            "seq": 7,
            "frame_seq": 24,
            "features": [0.1] * len(head_mod.FEATURE_KEYS),
            "feature_ts": self.clock - 0.02,
            "captured_at": 0.0,
        }

    def get_expression_capture(self):
        return dict(self._capture)


def make_client(tmp_path, mode="camera"):
    pipeline = FakePipeline(mode)
    analyzer = ExpressionAnalyzer(SimpleNamespace(expression_head_enabled=True))
    analyzer._head_loaded = True
    analyzer.head_store = head_mod.SampleStore(tmp_path / "samples.jsonl")
    analyzer._last_feat = [0.1] * len(head_mod.FEATURE_KEYS)
    analyzer._last_feat_ts = pipeline.clock
    pipeline._capture["captured_at"] = __import__("time").time()
    ctx = SimpleNamespace(
        cfg=SimpleNamespace(expression_head_min_samples=200),
        pipeline=pipeline,
        expr_analyzer=lambda: analyzer,
        expression_head_payload=dict,
    )
    app = FastAPI()
    app.include_router(register(ctx))
    return TestClient(app), pipeline, analyzer


def test_capture_label_uses_the_captured_frame_and_is_one_use(tmp_path):
    client, _pipeline, analyzer = make_client(tmp_path)
    captured = client.post("/api/expression/capture")
    assert captured.status_code == 200
    payload = captured.json()
    assert base64.b64decode(payload["image"].split(",", 1)[1]) == b"test-jpeg"
    assert payload["image_persisted"] is False
    assert payload["frame_seq"] == 24

    # A newer camera frame must not replace the feature bound to the captured image.
    analyzer._last_feat = [0.9] * len(head_mod.FEATURE_KEYS)
    labeled = client.post("/api/expression/label", json={
        "label": "happy", "sample_id": payload["sample_id"],
    })
    assert labeled.status_code == 200
    rows = analyzer.head_store.load()
    assert len(rows) == 1
    assert rows[0]["x"] == [0.1] * len(head_mod.FEATURE_KEYS)
    assert rows[0]["label"] == "happy"
    assert rows[0]["src"] == "human"
    assert rows[0]["w"] == 3.0

    replay = client.post("/api/expression/label", json={
        "label": "happy", "sample_id": payload["sample_id"],
    })
    assert replay.status_code == 409
    assert len(analyzer.head_store.load()) == 1


def test_capture_rejects_demo_mode_and_stale_frames(tmp_path):
    demo_client, _pipeline, _analyzer = make_client(tmp_path / "demo", mode="demo")
    assert demo_client.post("/api/expression/capture").status_code == 409

    stale_client, pipeline, _analyzer = make_client(tmp_path / "stale")
    pipeline._capture["captured_at"] -= 10
    assert stale_client.post("/api/expression/capture").status_code == 409


def test_manual_training_requires_minimum_human_coverage(tmp_path, monkeypatch):
    client, _pipeline, analyzer = make_client(tmp_path)
    for label in ("neutral", "neutral", "neutral", "thinking"):
        analyzer.head_store.append([0.1] * len(head_mod.FEATURE_KEYS), label, 3.0, "human")
    rejected = client.post("/api/expression/train", json={"require_human": True})
    assert rejected.status_code == 409

    analyzer.head_store.append([0.2] * len(head_mod.FEATURE_KEYS), "thinking", 3.0, "human")
    calls = []

    def fake_train(**kwargs):
        calls.append(kwargs)
        return {"human_samples": 5, "real_eval": {"accuracy": 0.8}}

    monkeypatch.setattr(head_mod, "train", fake_train)
    monkeypatch.setattr(analyzer, "reload_head", lambda: True)
    accepted = client.post("/api/expression/train", json={"require_human": True})
    assert accepted.status_code == 200
    assert accepted.json()["meta"]["human_samples"] == 5
    assert calls and calls[0]["store"] is analyzer.head_store
    assert analyzer.head_store.stats()["human_by_label"] == {
        "neutral": 3, "thinking": 2, "confused": 0, "bored": 0, "happy": 0,
    }


def test_manual_samples_are_included_in_real_classifier_training(tmp_path, monkeypatch):
    store = head_mod.SampleStore(tmp_path / "samples.jsonl")
    for label in head_mod.LABELS:
        for n in range(2):
            features = [min(0.95, 0.05 + 0.12 * i + 0.01 * n)
                        for i in range(len(head_mod.FEATURE_KEYS))]
            store.append(features, label, 3.0, "human")

    monkeypatch.setattr(head_mod, "HEAD_PATH", tmp_path / "head.json")
    monkeypatch.setattr(head_mod, "SAMPLES_PATH", tmp_path / "samples.jsonl")
    meta = head_mod.train(store=store, use_distill=True, min_samples=200,
                          epochs=12, seed=31)

    assert meta["source"] == "mixed"
    assert meta["human_samples"] == 10
    assert meta["real_samples"] == 10
    assert meta["distill_eval"] is not None
    assert (tmp_path / "head.json").is_file()
