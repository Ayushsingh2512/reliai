from experiments.analysis.results_analysis import summarize
from experiments.runner import (
    DETECTION_MODES,
    resume_records,
    smoke_observations,
    trial_order,
)
from experiments.s1_smoke import observed_fault_signal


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


def test_resume_keeps_terminal_outcomes_and_leaves_failures_for_retry(tmp_path):
    import json

    path = tmp_path / "results.jsonl"
    plan = {"type": "plan", "formal_study": True, "seed": 20261204}
    records = [
        plan,
        {"type": "attempt", "repetition": 1, "scenario": "S1", "mode": "HYBRID_CORRELATION"},
        {"type": "detection", "repetition": 1, "scenario": "S1", "mode": "THRESHOLD_ONLY", "status": "completed"},
        {"type": "detection", "repetition": 1, "scenario": "S1", "mode": "HYBRID_CORRELATION", "status": "failed"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in records), encoding="utf-8")
    assert resume_records(path, plan) == {("detection", 1, "S1", "THRESHOLD_ONLY")}


def test_timed_out_workload_retains_complete_progress_lines():
    progress = b'notice\nSMOKE_EVENT {"event": "fault_injected"}\nSMOKE_EVENT {"event":'
    assert smoke_observations(progress) == [{"event": "fault_injected"}]


def test_fault_attribution_requires_the_affected_service_and_signal_direction():
    expected = {"order-service": {"http_request_p99_ms", "db_connection_pool_available"}}
    signal = {"service": "order-service", "metric_name": "http_request_p99_ms", "value": 3000}
    assert observed_fault_signal(signal, expected)
    assert not observed_fault_signal({**signal, "value": 20}, expected)
    assert not observed_fault_signal({**signal, "service": "user-service"}, expected)
    assert observed_fault_signal({**signal, "metric_name": "db_connection_pool_available", "value": 0}, expected)


def test_formal_joint_window_counts_each_alert_once_and_uses_both_branches():
    alert = {"id": "correlated", "attributable": True}
    branches = [
        {"detection_ms": 1200, "alerts": [alert], "baseline_alert_ids": ["baseline"]},
        {"detection_ms": 1300, "alerts": [alert], "baseline_alert_ids": ["baseline"]},
    ]
    result, = summarize([{
        "type": "detection", "scenario": "S4", "mode": "HYBRID_CORRELATION", "repetition": 1,
        "status": "completed", "formal_study": True, "measurement": {"branches": branches},
    }])
    assert result["median_detection_ms"] == 1300
    assert result["false_alarm_ratio"] == 0.5
    assert result["alert_consolidation_ratio"] == 0.5
