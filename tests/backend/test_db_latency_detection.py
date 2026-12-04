from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.config import settings
from app.core.detection import (
    DB_LATENCY_EVIDENCE,
    DB_LATENCY_RULE,
    REDIS_EVIDENCE,
    REDIS_RULE,
    USER_DB_LATENCY_RULE,
    detect_db_latency,
    detect_redis_failure,
)
from app.core.ingestion.collector import METRIC_NAME
from app.models.incident import Incident
from app.models.signal import MetricSnapshot
from app.models.topology import Service, ServiceType
from sqlalchemy import delete


@pytest.mark.asyncio
@pytest.mark.parametrize(("service_name", "rule"), [
    ("order-service", DB_LATENCY_RULE),
    ("user-service", USER_DB_LATENCY_RULE),
])
async def test_db_latency_evidence_reaches_offline_diagnosis(
    db_session, client, viewer_headers, monkeypatch, service_name, rule,
):
    monkeypatch.setattr(settings, "demo_enabled", True)
    monkeypatch.setattr(settings, "environment", "development")
    service = Service(name=f"db-latency-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    for index in range(2):
        snapshot = MetricSnapshot(
            service_id=service.id, metric_name=METRIC_NAME, timestamp=now + timedelta(seconds=10 * index),
            collection_status="ok", request_count=5, p99_ms=3100,
            metric_labels={DB_LATENCY_EVIDENCE: 3000},
        )
        db_session.add(snapshot)
        await db_session.flush()
        result = await detect_db_latency(db_session, snapshot, 300, service_name=service_name)
        if index == 0:
            incident_id = result
        assert result is not None and result == incident_id
    await db_session.commit()

    try:
        response = await client.get(f"/api/v1/incidents/{incident_id}", headers=viewer_headers)
        assert response.json()["created_by_rule"] == rule
        response = await client.post(f"/api/v1/demo/incidents/{incident_id}/analysis", headers=viewer_headers)
        assert response.status_code == 200, response.text
        diagnosis = response.json()
        assert diagnosis["affected_component"] == "postgresql"
        assert diagnosis["failure_type"] == "RESOURCE_EXHAUSTION"
        assert len(diagnosis["evidence_used"]) == 2
        assert all("3000.0 ms" in row["observation"] for row in diagnosis["evidence_used"])
        assert all(service_name in row["observation"] for row in diagnosis["evidence_used"])
    finally:
        await db_session.execute(delete(Incident).where(Incident.id == incident_id))
        await db_session.delete(service)
        await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["offline", "mock"])
async def test_redis_evidence_reaches_diagnosis(db_session, client, viewer_headers, monkeypatch, mode):
    monkeypatch.setattr(settings, "demo_enabled", True)
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "ai_mock_mode", True)
    service = Service(name=f"redis-order-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    incident_id = None
    for index, rate in enumerate([0, 0.5, 0.9]):
        snapshot = MetricSnapshot(
            service_id=service.id, metric_name=METRIC_NAME, timestamp=now + timedelta(seconds=10 * index),
            collection_status="ok", request_count=10, error_rate=rate, metric_labels={REDIS_EVIDENCE: rate},
        )
        db_session.add(snapshot)
        await db_session.flush()
        result = await detect_redis_failure(db_session, snapshot, 300)
        if index == 0:
            assert result is None
        elif incident_id is None:
            assert result is not None
            incident_id = result
        else:
            assert result == incident_id
    await db_session.commit()
    try:
        response = await client.get(f"/api/v1/incidents/{incident_id}", headers=viewer_headers)
        assert response.json()["created_by_rule"] == REDIS_RULE
        response = await client.post(
            f"/api/v1/demo/incidents/{incident_id}/analysis", headers=viewer_headers, json={"mode": mode},
        )
        assert response.status_code == 200, response.text
        diagnosis = response.json()
        assert diagnosis["affected_component"] == "redis"
        assert diagnosis["failure_type"] == "DEPENDENCY_FAILURE"
        assert diagnosis["is_mock"] == (mode == "mock")
        assert [item["service"] for item in diagnosis["evidence_used"]] == ["redis", "redis"]
        assert "50.0%" in diagnosis["evidence_used"][0]["observation"]
        assert "90.0%" in diagnosis["evidence_used"][1]["observation"]
    finally:
        await db_session.execute(delete(Incident).where(Incident.id == incident_id))
        await db_session.delete(service)
        await db_session.commit()
