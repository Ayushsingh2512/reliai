from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.config import settings
from app.core.detection import (
    CASCADE_EVIDENCE,
    HEALTH_EVIDENCE,
    MEMORY_EVIDENCE,
    RSS_THRESHOLD,
    USER_DEPENDENCY_RATE,
    detect_cascade,
    detect_memory_pressure,
    detect_user_unavailable,
)
from app.core.ingestion.collector import METRIC_NAME
from app.core.topology.graph_builder import build_demo_topology
from app.models.incident import Incident
from app.models.signal import MetricSnapshot
from app.models.topology import Service, ServiceType
from sqlalchemy import delete, select


def reading(service, timestamp, *, labels=None, error_rate=0, p99=20, status="ok"):
    return MetricSnapshot(
        service_id=service.id, metric_name=METRIC_NAME, timestamp=timestamp,
        collection_status=status, request_count=5, error_rate=error_rate,
        p99_ms=p99, metric_labels=labels or {},
    )


@pytest.fixture
def timestamp(monkeypatch):
    monkeypatch.setattr(settings, "demo_enabled", True)
    monkeypatch.setattr(settings, "environment", "development")
    return datetime.now(UTC).replace(tzinfo=None)


async def assert_diagnosis(client, headers, incident_id, component, failure, metric, count, severity):
    path = f"/api/v1/incidents/{incident_id}"
    response = await client.get(path, headers=headers)
    assert response.json()["severity"] == severity
    evidence = (await client.get(f"{path}/signals", headers=headers)).json()["metrics"]
    assert len(evidence) == count
    assert all(item["metric_name"] == metric for item in evidence)
    path = f"/api/v1/demo/incidents/{incident_id}/analysis"
    response = await client.post(path, headers=headers, json={"mode": "offline"})
    assert response.status_code == 200, response.text
    diagnosis = response.json()
    assert diagnosis["affected_component"] == component
    assert diagnosis["failure_type"] == failure
    assert {item["id"] for item in diagnosis["evidence_used"]} <= {item["id"] for item in evidence}
    return diagnosis


@pytest.mark.asyncio
async def test_user_outage_retains_first_health_reading(db_session, client, viewer_headers, timestamp):
    service = Service(name=f"health-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    results = []
    for index in range(3):
        observed_at = timestamp + timedelta(seconds=10 * index)
        sample = reading(service, observed_at, labels={HEALTH_EVIDENCE: 0, "collector": "signal"}, status="error")
        db_session.add(reading(service, observed_at - timedelta(seconds=1), labels={"collector": "prometheus"}))
        db_session.add(sample)
        await db_session.flush()
        results.append(await detect_user_unavailable(db_session, sample, 10, 300))
    assert results[0] is None
    incident_id = results[1]
    assert incident_id is not None and results[2] == incident_id
    await db_session.commit()

    try:
        await assert_diagnosis(client, viewer_headers, incident_id, "user-service", "SERVICE_UNAVAILABLE",
                               HEALTH_EVIDENCE, 3, "CRITICAL")
    finally:
        await db_session.execute(delete(Incident).where(Incident.id == incident_id))
        await db_session.delete(service)
        await db_session.commit()


@pytest.mark.asyncio
async def test_memory_pressure_requires_rss_and_degradation(db_session, client, viewer_headers, timestamp):
    service = Service(name=f"rss-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    results = []
    for index, (rss, p99) in enumerate([
        (RSS_THRESHOLD, 900), (RSS_THRESHOLD + 1, 20), (570_000_000, 900), (575_000_000, 950),
    ]):
        sample = reading(service, timestamp + timedelta(seconds=10 * index), labels={MEMORY_EVIDENCE: rss}, p99=p99)
        db_session.add(sample)
        await db_session.flush()
        results.append(await detect_memory_pressure(db_session, sample, 300))
    assert results[:2] == [None, None]
    incident_id = results[2]
    assert incident_id is not None and results[3] == incident_id
    await db_session.commit()

    try:
        await assert_diagnosis(client, viewer_headers, incident_id, "order-service", "RESOURCE_EXHAUSTION",
                               MEMORY_EVIDENCE, 2, "MEDIUM")
    finally:
        await db_session.execute(delete(Incident).where(Incident.id == incident_id))
        await db_session.delete(service)
        await db_session.commit()


@pytest.mark.asyncio
async def test_cascade_requires_graph_and_cites_each_service(db_session, client, viewer_headers, timestamp):
    await build_demo_topology(db_session)
    names = ("user-service", "order-service", "api-gateway")
    services = {service.name: service for service in await db_session.scalars(
        select(Service).where(Service.name.in_(names))
    )}
    user, order, gateway = (services[name] for name in names)
    order_reading = reading(order, timestamp, labels={USER_DEPENDENCY_RATE: 0.9}, error_rate=0.8)
    db_session.add_all([
        order_reading,
        reading(user, timestamp, labels={"collector": "prometheus"}, error_rate=0.8),
    ])
    await db_session.flush()
    assert await detect_cascade(db_session, order_reading, 300) is None
    db_session.add(reading(gateway, timestamp, labels={"collector": "prometheus"}, error_rate=0.7))
    await db_session.flush()
    incident_id = await detect_cascade(db_session, order_reading, 300)
    assert incident_id is not None and await detect_cascade(db_session, order_reading, 300) == incident_id
    await db_session.commit()

    try:
        diagnosis = await assert_diagnosis(client, viewer_headers, incident_id, "user-service", "CASCADING",
                                           CASCADE_EVIDENCE, 3, "HIGH")
        assert {item["service"] for item in diagnosis["evidence_used"]} == set(names)
    finally:
        await db_session.execute(delete(Incident).where(Incident.id == incident_id))
        await db_session.execute(delete(MetricSnapshot).where(
            MetricSnapshot.timestamp == timestamp, MetricSnapshot.service_id.in_(service.id for service in services.values()),
        ))
        await db_session.commit()
