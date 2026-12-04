from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from app.config import settings
from app.core.ingestion.metric_scraper import TargetHealth
from app.models.topology import Service, ServiceType
from app.models.trace import TraceSpan


@pytest.mark.asyncio
async def test_otlp_ingestion_is_authenticated_and_idempotent(client, viewer_headers, monkeypatch):
    token = "test-trace-key"
    monkeypatch.setattr(settings, "ingest_api_key_hash", sha256(token.encode()).hexdigest())
    trace_id = "4b7f0138fa6b4f72813246d7414ca9bc"
    span_id = "0000000000001234"
    batch = {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "order-service"}}]},
        "scopeSpans": [{"spans": [{
            "traceId": trace_id, "spanId": span_id, "parentSpanId": "", "name": "GET /orders/{id}",
            "startTimeUnixNano": "1796249116000000000", "endTimeUnixNano": "1796249116001500000",
        }]}],
    }]}
    assert (await client.post("/ingest/v1/traces", json=batch)).status_code == 401
    for _ in range(2):
        response = await client.post("/ingest/v1/traces", json=batch, headers={"X-API-Key": token})
        assert response.status_code == 200, response.text
    path = f"/api/v1/traces/{trace_id}"
    assert (await client.get(path)).status_code == 401
    response = await client.get(path, headers=viewer_headers)
    assert response.status_code == 200, response.text
    assert len(response.json()) == 1
    span = response.json()[0]
    assert span["span_id"] == span_id and span["parent_span_id"] is None
    assert span["service"] == "order-service" and span["duration_ms"] == 1.5


@pytest.mark.asyncio
async def test_topology_exposes_recent_cross_service_trace_edges(client, db_session, viewer_headers):
    caller = Service(name=f"caller-{uuid4()}", service_type=ServiceType.GATEWAY.value)
    target = Service(name=f"target-{uuid4()}", service_type=ServiceType.API.value)
    trace_id = uuid4().hex
    started = datetime.now(UTC)
    parent = TraceSpan(trace_id=trace_id, span_id="0123456789abcdef", service=caller.name,
                       operation="GET", started_at=started, duration_ms=5)
    child = TraceSpan(trace_id=trace_id, span_id="fedcba9876543210", parent_span_id=parent.span_id,
                      service=target.name, operation="GET", started_at=started, duration_ms=3)
    db_session.add_all([caller, target, parent, child])
    await db_session.commit()
    try:
        response = await client.get(f"/api/v1/services/{caller.id}/dependencies", headers=viewer_headers)
        assert response.status_code == 200, response.text
        topology = response.json()
        assert {node["name"] for node in topology["nodes"]} == {caller.name, target.name}
        edge, = topology["edges"]
        assert edge["source_service_id"] == str(caller.id) and edge["target_service_id"] == str(target.id)
        assert edge["last_observed_at"] and edge["dependency_type"] == "http"
    finally:
        for row in (parent, child, caller, target):
            await db_session.delete(row)
        await db_session.commit()


@pytest.mark.asyncio
async def test_service_health_reports_all_matching_targets(client, db_session, viewer_headers, monkeypatch):
    name = f"health-{uuid4()}"
    service = Service(name=name, prometheus_job=name, service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.commit()

    async def targets():
        return [
            TargetHealth(job=name, instance="healthy", observed_at=1, up=True),
            TargetHealth(job=name, instance="unhealthy", observed_at=1, up=False),
            TargetHealth(job="other", instance="other", observed_at=1, up=True),
        ]

    monkeypatch.setattr("app.api.routers.topology.read_metrics_summary", targets)
    try:
        path = f"/api/v1/services/{name}/health"
        assert (await client.get(path)).status_code == 401
        response = await client.get(path, headers=viewer_headers)
        assert response.status_code == 200
        assert response.json()["status"] == "down"
        assert [row["instance"] for row in response.json()["targets"]] == ["healthy", "unhealthy"]
    finally:
        await db_session.delete(service)
        await db_session.commit()
