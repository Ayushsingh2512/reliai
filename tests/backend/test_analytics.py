from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.models.incident import Incident, IncidentStatus, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType


@pytest.mark.asyncio
async def test_slo_requires_both_objectives_and_excludes_idle_windows(client, viewer_headers, db_session):
    service = Service(name=f"slo-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        MetricSnapshot(service_id=service.id, timestamp=now, metric_name="http_metrics_window",
                       metric_labels={"collector": "signal"}, collection_status="ok", request_count=count,
                       error_rate=rate, p99_ms=p99)
        for count, rate, p99 in ((100, 0.001, 500), (100, 0, 501), (100, 0.01, 200), (0, 0, 0))
    ])
    await db_session.commit()
    try:
        response = await client.get("/api/v1/analytics/slo", headers=viewer_headers)
        assert response.status_code == 200, response.text
        result = next(item for item in response.json() if item["service"] == service.name)
        assert result["observed_windows"] == 3
        assert result["compliant_windows"] == 1
    finally:
        await db_session.delete(service)
        await db_session.commit()


@pytest.mark.asyncio
async def test_incident_history_and_resolution_metrics_deduplicate_linked_signals(
    client, viewer_headers, db_session,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    service = Service(name=f"analytics-{uuid4()}", service_type=ServiceType.API.value)
    incident = Incident(title="Measured incident", severity=Severity.HIGH.value,
                        detected_at=now - timedelta(seconds=42), resolved_at=now,
                        status=IncidentStatus.RESOLVED.value)
    db_session.add_all([service, incident])
    await db_session.flush()
    metric = MetricSnapshot(service_id=service.id, incident_id=incident.id,
                            metric_name="http_metrics_window", timestamp=now)
    log = LogSnapshot(service_id=service.id, incident_id=incident.id, window_start=now,
                      window_end=now, entries=[{"message": "Observed failure"}], entry_count=1)
    db_session.add_all([metric, log])
    await db_session.commit()
    try:
        history = await client.get(f"/api/v1/services/{service.id}/incidents", headers=viewer_headers)
        assert history.status_code == 200, history.text
        assert history.json()["total"] == 1 and history.json()["items"][0]["id"] == str(incident.id)
        signals = await client.get(f"/api/v1/incidents/{incident.id}/signals", headers=viewer_headers)
        assert signals.status_code == 200, signals.text
        assert [row["id"] for row in signals.json()["metrics"]] == [str(metric.id)]
        assert [row["id"] for row in signals.json()["logs"]] == [str(log.id)]
        response = await client.get("/api/v1/analytics/mttr?days=2", headers=viewer_headers)
        assert response.status_code == 200, response.text
        row = next(item for item in response.json() if item["service"] == service.name)
        assert row["resolved_incidents"] == 1 and row["mean_seconds"] == 42
        frequency = await client.get("/api/v1/analytics/incidents?days=2", headers=viewer_headers)
        assert frequency.status_code == 200, frequency.text
        assert len(frequency.json()) == 2
        assert next(item for item in frequency.json() if item["day"] == incident.detected_at.date().isoformat())["count"] >= 1
        service_days = await client.get("/api/v1/analytics/service-incidents?days=2", headers=viewer_headers)
        assert service_days.status_code == 200, service_days.text
        assert [row for row in service_days.json() if row["service_id"] == str(service.id)] == [{
            "service_id": str(service.id), "day": incident.detected_at.date().isoformat(),
            "count": 1, "high_or_critical": 1,
        }]
    finally:
        await db_session.delete(incident)
        await db_session.delete(service)
        await db_session.commit()
