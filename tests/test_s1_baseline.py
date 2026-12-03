from time import perf_counter
from uuid import uuid4

import pytest
from app.api.routers.demo import Evidence, run_s1_baseline
from app.models.signal import LogSnapshot, MetricSnapshot


@pytest.mark.parametrize(
    ("error_rate", "status_code", "matches"),
    [(0.40, 500, True), (0.05, 500, False), (0.40, 200, False), (None, 500, False)],
)
def test_s1_baseline_rule(
    error_rate: float | None, status_code: int, matches: bool,
) -> None:
    metric = MetricSnapshot(id=uuid4(), error_rate=error_rate)
    log = LogSnapshot(id=uuid4(), entries=[{"status_code": status_code}])
    evidence = [
        Evidence(id=metric.id, kind="Metric", service="order-service", observation=str(error_rate)),
        Evidence(id=log.id, kind="Log", service="order-service", observation=str(status_code)),
    ]
    result = run_s1_baseline(metric, log, evidence, perf_counter())
    if matches:
        assert result is not None
        assert result.affected_component == "order-service"
        assert result.failure_type == "CODE_ERROR"
        assert result.evidence_used == evidence
    else:
        assert result is None


@pytest.mark.parametrize(("error", "matches"), [("injected crash", True), ("database error", False)])
def test_collected_s1_baseline_requires_application_fault_evidence(
    error: str, matches: bool,
) -> None:
    metric = MetricSnapshot(error_rate=0.4)
    log = LogSnapshot(entries=[{"status": 500, "error": error}])
    result = run_s1_baseline(metric, log, [], perf_counter(), detected=True)
    assert (result is not None) is matches
