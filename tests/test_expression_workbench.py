"""Expression-label workflow: paired local capture, one-use labels, and guarded training."""
import base64
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.vision import register
from backend.attention import manual_labels
from backend.attention.predictor import DistractionPredictor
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
    records = [{
        "t": i * 0.5, "score": 78.0 if i < 70 else 42.0,
        "state": "distracted" if i >= 75 else "focused",
        "perclos": 0.1, "blink_rate": 14.0, "fidget": 0.2,
        "combined_h": 8.0, "present": True, "phase": "focus", "yawning": False,
    } for i in range(90)]
    manager = SimpleNamespace(
        _lock=threading.Lock(), active=mode == "camera", session_id="test-session",
        start_wall=time.time() - 45.0, records=records, mode=mode,
        predictor=SimpleNamespace(train_from_store=lambda _store: {
            "ok": True, "samples": 90, "human_labels": {"total": 5},
        }),
    )
    ctx = SimpleNamespace(
        cfg=SimpleNamespace(expression_head_min_samples=200, predict_window_s=30.0,
                             predict_horizon_s=15.0, predict_min_samples=2),
        pipeline=pipeline,
        manager=manager,
        store=object(),
        expr_analyzer=lambda: analyzer,
        expression_head_payload=dict,
    )
    app = FastAPI()
    app.include_router(register(ctx))
    return TestClient(app), pipeline, analyzer, ctx


def test_capture_label_uses_the_captured_frame_and_is_one_use(tmp_path):
    client, _pipeline, analyzer, _ctx = make_client(tmp_path)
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
    demo_client, _pipeline, _analyzer, _ctx = make_client(tmp_path / "demo", mode="demo")
    assert demo_client.post("/api/expression/capture").status_code == 409

    stale_client, pipeline, _analyzer, _ctx = make_client(tmp_path / "stale")
    pipeline._capture["captured_at"] -= 10
    assert stale_client.post("/api/expression/capture").status_code == 409


def test_manual_training_requires_minimum_human_coverage(tmp_path, monkeypatch):
    client, _pipeline, analyzer, _ctx = make_client(tmp_path)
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
    assert "human_eval" in meta
    assert meta["human_eval"] is None or meta["human_eval"]["n"] <= meta["human_samples"]
    assert (tmp_path / "head.json").is_file()


def test_single_click_expression_label_captures_and_saves_in_one_request(tmp_path):
    client, _pipeline, analyzer, _ctx = make_client(tmp_path)
    response = client.post("/api/expression/label-current", json={"label": "happy"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert base64.b64decode(body["image"].split(",", 1)[1]) == b"test-jpeg"
    assert body["image_persisted"] is False
    rows = analyzer.head_store.load()
    assert len(rows) == 1
    assert rows[0]["x"] == [0.1] * len(head_mod.FEATURE_KEYS)
    assert rows[0]["label"] == "happy"
    assert rows[0]["src"] == "human"


def test_distraction_one_click_saves_aligned_window_and_allows_correction(tmp_path, monkeypatch):
    monkeypatch.setattr(manual_labels, "SAMPLE_PATH", tmp_path / "distraction.jsonl")
    client, _pipeline, _analyzer, _ctx = make_client(tmp_path)
    first = client.post("/api/distraction/label-current", json={"label": "distracted"})
    assert first.status_code == 200
    assert first.json()["image_persisted"] is False
    assert first.json()["target_start_s"] == 30.0
    rows = manual_labels.DistractionLabelStore().load()
    assert len(rows) == 1
    assert rows[0]["label"] == "distracted"
    assert len(rows[0]["x"]) == 10 and len(rows[0]["series"]) == 60

    corrected = client.post("/api/distraction/label-current", json={"label": "not_distracted"})
    assert corrected.status_code == 200
    assert corrected.json()["replaced"] is True
    rows = manual_labels.DistractionLabelStore().load()
    assert len(rows) == 1
    assert rows[0]["label"] == "not_distracted"


def test_distraction_manual_training_requires_both_labels_and_uses_current_model(tmp_path, monkeypatch):
    monkeypatch.setattr(manual_labels, "SAMPLE_PATH", tmp_path / "distraction.jsonl")
    client, _pipeline, _analyzer, ctx = make_client(tmp_path)
    # Distinct real-session windows are used; exact-window relabels replace rather than duplicate.
    for index, label in enumerate(("distracted", "distracted", "not_distracted",
                                   "not_distracted", "distracted")):
        ctx.manager.session_id = f"session-{index}"
        response = client.post("/api/distraction/label-current", json={"label": label})
        assert response.status_code == 200
    trained = client.post("/api/distraction/train")
    assert trained.status_code == 200
    assert trained.json()["meta"]["ok"] is True


def test_distraction_label_rejects_demo_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(manual_labels, "SAMPLE_PATH", tmp_path / "distraction.jsonl")
    client, _pipeline, _analyzer, _ctx = make_client(tmp_path, mode="demo")
    response = client.post("/api/distraction/label-current", json={"label": "distracted"})
    assert response.status_code == 409
    assert manual_labels.DistractionLabelStore().stats()["total"] == 0


def test_distraction_corrections_are_included_in_predictor_training_samples(tmp_path, monkeypatch):
    monkeypatch.setattr(manual_labels, "SAMPLE_PATH", tmp_path / "distraction.jsonl")
    store = manual_labels.DistractionLabelStore()
    for index, label in enumerate(("distracted", "not_distracted")):
        store.append({
            "session_id": f"human-session-{index}", "started_at": 100.0 + index,
            "start_index": 0, "label": label, "x": [0.1] * 10,
            "series": [[0.1] * 8 for _ in range(60)],
        })

    class EmptySessionStore:
        @staticmethod
        def list_sessions_with_summary(_limit):
            return []

    predictor = object.__new__(DistractionPredictor)
    predictor.cfg = SimpleNamespace(predict_window_s=30.0, predict_horizon_s=15.0)
    samples = predictor._collect_samples(EmptySessionStore())

    assert len(samples) == 2
    assert [sample[1] for sample in samples] == [1.0, 0.0]
    assert all(sample[2].shape == (60, 8) for sample in samples)
