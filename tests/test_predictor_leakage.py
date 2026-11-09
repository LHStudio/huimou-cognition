import numpy as np

from backend.attention import predictor, temporal


def _sample(started, offset, value=0.0, label=0.0):
    return ([value] * len(predictor.FEATURES), label, np.zeros((60, 8)), (started, offset))


def test_alarm_event_matching_is_one_to_one_and_respects_horizon():
    match = predictor.DistractionPredictor._match_alarm_events
    assert match([0, 5, 10], [12], 15) == 1
    assert match([0, 20], [12, 32], 15) == 2
    assert match([0], [16], 15) == 0


def test_event_onsets_merge_short_state_gaps_and_exclude_censored_events():
    onset = predictor.DistractionPredictor._event_onsets
    records = [
        {"t": 0, "state": "focused"},
        {"t": 2, "state": "distracted"},
        {"t": 4, "state": "focused"},
        {"t": 6, "state": "distracted"},
        {"t": 8, "state": "focused"},
        {"t": 14, "state": "distracted"},
        {"t": 22, "state": "focused"},
        {"t": 24, "state": "focused"},
        {"t": 26, "state": "focused"},
        {"t": 30, "state": "focused"},
        {"t": 36, "state": "focused"},
    ]
    assert onset(records, horizon_s=5, merge_gap_s=4) == [2.0, 14.0]
    assert onset(records[:6], horizon_s=5, merge_gap_s=4) == [2.0]


def test_temporal_split_purges_overlapping_input_and_future_support():
    instance = predictor.DistractionPredictor.__new__(predictor.DistractionPredictor)
    instance.cfg = type("Config", (), {"predict_window_s": 30, "predict_horizon_s": 15})()
    samples = [_sample(1.0, offset) for offset in range(0, 400, 20)]
    train, test = instance._temporal_split(samples, 14)

    assert test[0][3][1] == 280
    assert train[-1][3][1] + 90 <= test[0][3][1]
    assert train[-1][3][1] == 180


def test_temporal_split_keeps_prior_sessions_and_orders_by_time():
    instance = predictor.DistractionPredictor.__new__(predictor.DistractionPredictor)
    instance.cfg = type("Config", (), {"predict_window_s": 30, "predict_horizon_s": 15})()
    samples = [_sample(2.0, offset) for offset in range(0, 200, 20)]
    samples += [_sample(1.0, offset) for offset in range(0, 200, 20)]
    ordered = sorted(samples, key=lambda sample: sample[3])
    train, test = instance._temporal_split(ordered, 14)

    assert all(sample[3][0] == 1.0 for sample in train)
    assert test[0][3][0] == 2.0


def test_evaluate_suppresses_small_or_single_class_metrics():
    for labels in ([0.0] * 9, [0.0, 1.0] * 4, [0.0] * 9 + [1.0] * 9,
                   [0.0] * 8 + [1.0] * 8):
        result = temporal.evaluate(labels, [0.9] * len(labels))
        assert result["evaluation_reliable"] is False
        assert result["accuracy"] is None
        assert result["recall"] is None
        assert result["mcc"] is None


def test_evaluate_reports_metrics_with_minimum_balanced_sample():
    labels = [0.0] * 10 + [1.0] * 10
    result = temporal.evaluate(labels, [0.1] * 10 + [0.9] * 10)
    assert result["evaluation_reliable"] is True
    assert result["accuracy"] == 1.0
    assert result["recall"] == 1.0
