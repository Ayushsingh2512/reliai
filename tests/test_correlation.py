from uuid import uuid4

import pytest

from app.core.correlation import connected_violations, is_anomalous, score_correlation
from app.models.topology import ServiceDependency


def test_anomaly_requires_ten_samples_and_handles_a_constant_baseline():
    assert not is_anomalous(.5, [0.01] * 9)
    assert not is_anomalous(.01, [0.01] * 10)
    assert is_anomalous(.5, [0.01] * 10)
    assert not is_anomalous(.02, [.01, .03] * 5)


def test_correlation_requires_a_violating_path_and_weights_critical_edges():
    gateway, order, cache, unrelated = [uuid4() for _ in range(4)]
    edges = [
        ServiceDependency(source_service_id=gateway, target_service_id=order, is_critical=True),
        ServiceDependency(source_service_id=order, target_service_id=cache, is_critical=False),
    ]
    cluster, critical = connected_violations(order, {order, gateway, unrelated}, edges)
    assert cluster == {order, gateway}
    assert critical
    assert score_correlation(.75, len(cluster), 5, 1, critical) == pytest.approx(.5866666667)


def test_correlation_guards_zero_services_and_non_finite_readings():
    assert score_correlation(0.75, 1, 0, 1, True) == pytest.approx(0.7666666667)
    assert not is_anomalous(float("nan"), [0.01] * 10)
    assert not is_anomalous(float("inf"), [0.01] * 10)
    # Zero-variance steady zero baseline ignores tiny rounding/1-request blips below 1%
    assert not is_anomalous(0.001, [0.0] * 10)
    assert is_anomalous(0.05, [0.0] * 10)
