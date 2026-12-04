from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.config import settings
from app.core.detection import (
    LAST_SLOW_REQUEST,
    LATENCY_EVIDENCE,
    LATENCY_RULE,
    detect_latency,
    latency_severity,
)
from app.core.ingestion.collector import METRIC_NAME
from app.models.incident import Incident, IncidentEvent, IncidentStatus, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType
from sqlalchemy import select


@pytest.mark.parametrize(("p99", "severity"), [
    (None, None), (float("inf"), None), (500, None), (501, Severity.MEDIUM),
    (2000, Severity.MEDIUM), (2001, Severity.HIGH),
])
def test_latency_thresholds(p99, severity):
    poll = MetricSnapshot(p99_ms=p99, collection_status="ok", request_count=1)
    assert latency_severity(poll) is severity
    poll.request_count = 0
    assert latency_severity(poll) is None


@pytest.mark.asyncio
async def test_same_slow_request_in_overlapping_polls_does_not_open_incident(db_session):
    service = Service(name=f"overlap-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    for index, slow_timestamp in enumerate((100.0, 100.0, 120.0)):
        poll = MetricSnapshot(
            service_id=service.id, metric_name=METRIC_NAME, timestamp=now + timedelta(seconds=10 * index),
            collection_status="ok", request_count=1 + index, p99_ms=1050,
            metric_labels={LAST_SLOW_REQUEST: slow_timestamp},
        )
        db_session.add(poll)
        await db_session.flush()
        incident_id = await detect_latency(db_session, poll, 10, 300)
        assert (incident_id is not None) == (index == 2)
    await db_session.rollback()


@pytest.mark.asyncio
async def test_two_latency_polls_create_one_incident_with_independent_evidence(
    db_session, client, viewer_headers, monkeypatch,
):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    service = Service(name=f"latency-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    service_id = service.id
    now = datetime.now(UTC).replace(tzinfo=None)

    async def add_poll(index, p99):
        snapshot = MetricSnapshot(
            service_id=service_id, metric_name=METRIC_NAME, timestamp=now + timedelta(seconds=10 * index),
            collection_status="ok", request_count=10, error_rate=0, window_seconds=60, p99_ms=p99,
        )
        db_session.add(snapshot)
        await db_session.flush()
        return snapshot, await detect_latency(db_session, snapshot, 10, 300)

    first, incident_id = await add_poll(0, 650)
    assert incident_id is None
    second, incident_id = await add_poll(1, 2200)
    assert incident_id is not None
    incident = await db_session.get(Incident, incident_id)
    assert incident.created_by_rule == LATENCY_RULE
    assert incident.severity == "MEDIUM"
    third, updated_id = await add_poll(2, 2300)
    assert updated_id == incident_id
    assert incident.severity == "HIGH"
    assert await detect_latency(db_session, third, 10, 300) == incident_id
    assert all(row.incident_id is None for row in (first, second, third))

    evidence = (await db_session.scalars(
        select(MetricSnapshot).where(MetricSnapshot.incident_id == incident_id).order_by(MetricSnapshot.timestamp)
    )).all()
    assert [row.metric_name for row in evidence] == [LATENCY_EVIDENCE] * 3
    assert [row.metric_labels["source_snapshot_id"] for row in evidence] == [
        str(first.id), str(second.id), str(third.id),
    ]
    assert await db_session.scalar(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id))
    incident.status = IncidentStatus.RESOLVED.value
    incident.resolved_at = third.timestamp
    await db_session.flush()
    _, stale = await add_poll(3, 2400)
    assert stale is None
    log_time = now + timedelta(seconds=35)
    db_session.add(LogSnapshot(
        service_id=service_id, window_start=log_time, window_end=log_time,
        entries=[{"slow": True}], entry_count=1, level="INFO",
    ))
    fourth, recurrence = await add_poll(4, 2400)
    assert recurrence is not None and recurrence != incident_id
    recurrence_incident = await db_session.get(Incident, recurrence)
    assert recurrence_incident is not None
    await db_session.commit()
    try:
        prefix = "/api/v1"
        response = await client.get(f"{prefix}/services/{service_id}/metrics", headers=viewer_headers)
        assert response.status_code == 200
        assert [row["p99_ms"] for row in response.json()["items"]] == [fourth.p99_ms, 2400, 2300, 2200, 650]
        response = await client.get(f"{prefix}/incidents/{incident_id}/signals", headers=viewer_headers)
        assert response.status_code == 200
        assert [row["p99_ms"] for row in response.json()["metrics"]] == [650, 2200, 2300]
        path = f"{prefix}/demo/incidents/{recurrence}"
        response = await client.post(f"{path}/analysis", headers=viewer_headers, json={"mode": "offline"})
        assert response.status_code == 200
        diagnosis = response.json()
        assert diagnosis["failure_type"] == "UNKNOWN"
        saved = (await client.get(f"{path}/investigation", headers=viewer_headers)).json()
        assert saved["diagnosis"] == diagnosis
        assert saved["evidence"] == diagnosis["evidence_used"]
    finally:
        await db_session.delete(incident)
        await db_session.delete(recurrence_incident)
        await db_session.delete(service)
        await db_session.commit()
