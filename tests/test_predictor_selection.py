from backend.attention.predictor import DistractionPredictor


def _select(**overrides):
    inputs = {
        "reliable": True,
        "score_logistic": 0.80,
        "score_temporal": 0.90,
        "score_ensemble": 0.89,
        "far_logistic": 0.10,
        "far_temporal": 0.12,
        "far_ensemble": 0.10,
    }
    inputs.update(overrides)
    return DistractionPredictor._select_arch(**inputs)


def test_ensemble_must_obey_false_alarm_limit():
    assert _select(far_ensemble=0.20) == "temporal"


def test_temporal_must_obey_false_alarm_limit_too():
    assert _select(far_temporal=0.20, far_ensemble=0.20) == "logistic"


def test_zero_baseline_far_does_not_disable_candidate_gate():
    assert _select(far_logistic=0.0, far_temporal=0.01, far_ensemble=0.0) == "ensemble"
    assert _select(far_logistic=0.0, far_temporal=0.01, far_ensemble=0.01) == "logistic"


def test_unreliable_evaluation_keeps_logistic_baseline():
    assert _select(reliable=False) == "logistic"
