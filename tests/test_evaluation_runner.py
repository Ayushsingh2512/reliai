from experiments.analysis.results_analysis import summarize
from experiments.runner import DETECTION_MODES, trial_order


def test_detection_schedule_has_five_deterministic_paired_repetitions():
    planned = list(trial_order(seed=20261204, repetitions=5))
    assert planned == list(trial_order(seed=20261204, repetitions=5))
    assert len(planned) == len(set(planned)) == 80
    for first, second in zip(planned[::2], planned[1::2], strict=True):
        assert first[:2] == second[:2]
        assert {first[2], second[2]} == set(DETECTION_MODES)


def test_detection_summary_excludes_failures_before_observation():
    condition = {"type": "detection", "scenario": "S1", "mode": "THRESHOLD_ONLY"}
    summary, = summarize([
        {**condition, "status": "completed", "measurement": {"detection_ms": 12000}},
        {**condition, "status": "not_detected"},
        {**condition, "status": "failed"},
        {**condition, "status": "blocked"},
    ])
    assert summary["detection_rate"] == summary["miss_rate"] == 0.5
    assert summary["timing_samples"] == 1
    assert summary["median_detection_ms"] == 12000
