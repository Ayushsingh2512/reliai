from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.core.detection import (
    DB_LATENCY_EVIDENCE,
    HEALTH_EVIDENCE,
    MEMORY_EVIDENCE,
    POOL_EVIDENCE,
    REDIS_EVIDENCE,
    RSS_THRESHOLD,
    USER_DEPENDENCY_RATE,
)
from app.core.study_detection import (
    HYBRID_RULE,
    correlate_study_alerts,
    hybrid_signals,
    persist_threshold_alerts,
    threshold_violations,
)
from app.models.incident import Incident, Severity
from app.models.signal import MetricSnapshot
from app.models.topology import DependencyType, Service, ServiceDependency, ServiceType
from sqlalchemy import select


def reading(**overrides):
    return MetricSnapshot(**{
        "collection_status": "ok", "request_count": 10, "error_rate": 0.12, "p99_ms": 2200,
        **overrides,
    })


def test_study_threshold_applies_independent_rules_and_exact_boundaries():
    labels = {POOL_EVIDENCE: 2, MEMORY_EVIDENCE: RSS_THRESHOLD + 1}
    current = reading(metric_labels=labels)
    assert {item.metric for item in threshold_violations(current, None)} == set(labels)
    alerts = {item.metric: item.severity for item in threshold_violations(current, reading(p99_ms=2000))}
    assert alerts == {
        POOL_EVIDENCE: Severity.HIGH, MEMORY_EVIDENCE: Severity.MEDIUM,
        "http_error_rate": Severity.HIGH, "http_request_p99_ms": Severity.MEDIUM,
    }
    assert threshold_violations(
        reading(error_rate=0.05, p99_ms=500, metric_labels={POOL_EVIDENCE: 3, MEMORY_EVIDENCE: RSS_THRESHOLD}),
        reading(),
    ) == []
    assert [item.severity for item in threshold_violations(reading(
        collection_status="error", metric_labels={HEALTH_EVIDENCE: 0},
    ), None)] == [Severity.CRITICAL]
    assert [item.severity for item in threshold_violations(reading(), reading())
            if item.metric == "http_request_p99_ms"] == [Severity.MEDIUM, Severity.HIGH]


def test_formal_hybrid_sees_an_anomaly_below_the_threshold():
    baseline = [reading(error_rate=0, p99_ms=50) for _ in range(10)]
    signals = hybrid_signals(reading(error_rate=0, p99_ms=300), baseline[0], baseline)
    assert [(item.metric, item.severity, anomalous) for item, anomalous in signals] == [
        ("http_request_p99_ms", Severity.LOW, True),
    ]


@pytest.mark.parametrize(
    ("overrides", "threshold_metrics", "additional_hybrid_metrics"),
    [
        pytest.param({"error_rate": 0.7}, {"http_error_rate"}, set(), id="S1-http-errors"),
        pytest.param({"p99_ms": 2400}, {"http_request_p99_ms"}, set(), id="S2-request-latency"),
        pytest.param({"metric_labels": {POOL_EVIDENCE: 0}}, {POOL_EVIDENCE}, set(), id="S3-pool"),
        pytest.param({"p99_ms": 2200, "metric_labels": {DB_LATENCY_EVIDENCE: 2100}},
                     {"http_request_p99_ms"}, {DB_LATENCY_EVIDENCE}, id="S4-query-latency"),
        pytest.param({"error_rate": 0.5, "metric_labels": {REDIS_EVIDENCE: 0.5}},
                     {"http_error_rate"}, {REDIS_EVIDENCE}, id="S5-redis"),
        pytest.param({"collection_status": "error", "request_count": 0, "metric_labels": {HEALTH_EVIDENCE: 0}},
                     {HEALTH_EVIDENCE}, set(), id="S6-health"),
        pytest.param({"error_rate": 0.7, "metric_labels": {USER_DEPENDENCY_RATE: 0.7}},
                     {"http_error_rate"}, {USER_DEPENDENCY_RATE}, id="S7-cascade"),
        pytest.param({"p99_ms": 950, "metric_labels": {MEMORY_EVIDENCE: RSS_THRESHOLD + 1}},
                     {"http_request_p99_ms", MEMORY_EVIDENCE}, set(), id="S8-memory"),
    ],
)
def test_study_modes_receive_equivalent_scenario_samples(overrides, threshold_metrics, additional_hybrid_metrics):
    healthy = reading(error_rate=0, p99_ms=50, metric_labels={
        POOL_EVIDENCE: 15, DB_LATENCY_EVIDENCE: 30, REDIS_EVIDENCE: 0,
        USER_DEPENDENCY_RATE: 0, MEMORY_EVIDENCE: 100_000_000, HEALTH_EVIDENCE: 1,
    })
    fault = reading(**{"error_rate": 0, "p99_ms": 50, **overrides})
    assert {item.metric for item in threshold_violations(fault, fault)} == threshold_metrics
    signals = hybrid_signals(fault, fault, [healthy] * 10)
    assert {item.metric for item, anomalous in signals if anomalous} == threshold_metrics | additional_hybrid_metrics


@pytest.mark.asyncio
async def test_study_does_not_merge_distinct_polls_but_a_retry_is_idempotent(db_session):
    service = Service(name=f"study-threshold-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    snapshots = [
        reading(service_id=service.id, metric_name="http_metrics_window", timestamp=now + timedelta(seconds=i * 10))
        for i in range(3)
    ]
    db_session.add_all(snapshots)
    await db_session.flush()
    first = await persist_threshold_alerts(db_session, snapshots[1], snapshots[0])
    second = await persist_threshold_alerts(db_session, snapshots[2], snapshots[1])
    assert len(first) == len(second) == 3
    assert set(first).isdisjoint(second)
    assert await persist_threshold_alerts(db_session, snapshots[2], snapshots[1]) == second
    await db_session.rollback()


@pytest.mark.asyncio
async def test_formal_hybrid_correlates_latency_across_connected_services(db_session, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "correlation_threshold", 0.3)
    order = Service(name=f"orders-{uuid4()}", service_type=ServiceType.API.value, prometheus_job="order-test")
    gateway = Service(name=f"gateway-{uuid4()}", service_type=ServiceType.GATEWAY.value, prometheus_job="gateway-test")
    db_session.add_all([order, gateway])
    await db_session.flush()
    db_session.add(ServiceDependency(source_service_id=gateway.id, target_service_id=order.id,
                                     dependency_type=DependencyType.HTTP))
    now = datetime.now(UTC).replace(tzinfo=None)
    for service in (order, gateway):
        db_session.add_all([
            reading(service_id=service.id, metric_name="http_metrics_window", metric_labels={"collector": "signal"},
                    timestamp=now - timedelta(seconds=10 * offset), error_rate=0, p99_ms=2300 if offset < 2 else 10)
            for offset in range(11)
        ])
    await db_session.flush()
    await correlate_study_alerts(db_session, now, "http_metrics_window", 10)
    await db_session.flush()
    await correlate_study_alerts(db_session, now + timedelta(seconds=10), "http_metrics_window", 10)
    await db_session.flush()
    alerts = list(await db_session.scalars(select(Incident).where(
        Incident.created_by_rule == HYBRID_RULE, Incident.detected_at >= now,
    )))
    assert len(alerts) == 1
    assert alerts[0].blast_radius == 2
    assert alerts[0].correlation_score > 0.3
    await db_session.rollback()
