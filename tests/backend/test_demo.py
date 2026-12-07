from types import SimpleNamespace
from uuid import UUID

import pytest
from app.config import settings
from app.core.diagnosis_provider import ProviderMode
from app.models.signal import MetricSnapshot
from app.models.topology import Service, ServiceType
from app.tasks import celery_app, diagnose
from httpx import AsyncClient
from pytest import MonkeyPatch


@pytest.mark.asyncio
async def test_s1_investigation_persists(
    client: AsyncClient, monkeypatch: MonkeyPatch, viewer_headers: dict[str, str],
    engineer_headers: dict[str, str],
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", False)
    root = "/api/v1/demo/incidents"
    assert (await client.post(root, headers=viewer_headers)).status_code == 404
    monkeypatch.setattr(settings, "demo_enabled", True)
    assert (await client.post(root)).status_code == 401

    response = await client.post(root, headers=viewer_headers)
    assert response.status_code == 201
    incident_id = response.json()["id"]
    investigation = f"{root}/{incident_id}/investigation"
    analysis = f"{root}/{incident_id}/analysis"

    before = (await client.get(investigation, headers=viewer_headers)).json()
    assert before["diagnosis"] is None
    assert len(before["evidence"]) == 2
    assert "40 of 100" in before["evidence"][0]["observation"]

    response = await client.post(analysis, headers=viewer_headers)
    assert response.status_code == 200
    result = response.json()
    assert result["rca_mode"] == "RCA_BASELINE"
    assert result["is_mock"] is False
    assert result["affected_component"] == "order-service"
    assert result["failure_type"] == "CODE_ERROR"
    assert result["evidence_used"] == before["evidence"]
    assert result["analysis_duration_ms"] >= 0
    assert (await client.post(analysis, headers=viewer_headers)).json() == result
    assert (await client.get(investigation, headers=viewer_headers)).json()["diagnosis"] == result

    samples = (await client.get(root, headers=viewer_headers)).json()
    assert any(row["id"] == incident_id and row["status"] == "ANALYSED" for row in samples)

    incident_path = f"/api/v1/incidents/{incident_id}"
    for _ in range(2):
        resolved = await client.post(f"{incident_path}/resolve", headers=engineer_headers)
        assert resolved.status_code == 200 and resolved.json()["status"] == "RESOLVED"
    signals = (await client.get(f"{incident_path}/signals", headers=viewer_headers)).json()
    snapshot, = [row for row in signals["logs"] if row["entries"][0].get("event") == "INCIDENT_RESOLVED"]
    assert snapshot["entries"][0]["actor"].startswith("engineer-")
    saved = (await client.get(investigation, headers=viewer_headers)).json()
    assert saved["evidence"] == before["evidence"] and saved["diagnosis"] == result


@pytest.mark.asyncio
async def test_mock_diagnosis_persists_citations_with_mode_label(client, viewer_headers, monkeypatch):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    monkeypatch.setattr(settings, "ai_mock_mode", True)
    root = "/api/v1/demo/incidents"
    incident_id = (await client.post(root, headers=viewer_headers)).json()["id"]
    path = f"{root}/{incident_id}"
    response = await client.post(f"{path}/analysis", headers=viewer_headers, json={"mode": "mock"})
    assert response.status_code == 200, response.text
    result = response.json()
    current = (await client.get(f"{path}/investigation", headers=viewer_headers)).json()
    assert result["is_mock"] and result["rca_mode"] == "RCA_AI"
    assert current["diagnosis"] == result
    assert current["evidence"] == result["evidence_used"]
    assert (await client.post(f"{path}/analysis", headers=viewer_headers)).status_code == 409
    saved = await client.get("/api/v1/analysis", headers=viewer_headers)
    record = next(item for item in saved.json() if item["incident_id"] == incident_id)
    assert record["is_mock"] and record["rca_mode"] == "RCA_AI"
    cited = await client.get(f"/api/v1/analysis/{incident_id}/evidence", headers=viewer_headers)
    assert cited.json() == result["evidence_used"]


@pytest.mark.asyncio
async def test_queued_diagnosis_persists_once_after_redelivery(client, viewer_headers, monkeypatch):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    jobs = []

    def publish(task, *, args):
        jobs.append((task, args))
        return SimpleNamespace(id="test-job")

    monkeypatch.setattr(celery_app, "send_task", publish)
    incident_id = (await client.post("/api/v1/demo/incidents", headers=viewer_headers)).json()["id"]
    path = f"/api/v1/analysis/{incident_id}"
    assert (await client.post(f"{path}/trigger")).status_code == 401
    trigger = await client.post(f"{path}/trigger", headers=viewer_headers)
    assert trigger.status_code == 202 and trigger.json()["task_id"] == "test-job"
    assert jobs == [("reliai.run_diagnosis", [incident_id, "offline"])]
    assert (await client.get(path, headers=viewer_headers)).status_code == 404

    first = await diagnose(UUID(incident_id), ProviderMode.OFFLINE)
    assert await diagnose(UUID(incident_id), ProviderMode.OFFLINE) == first
    saved = await client.get(path, headers=viewer_headers)
    assert saved.status_code == 200 and saved.json()["evidence_used"] == first["evidence_used"]
    analyses = (await client.get("/api/v1/analysis", headers=viewer_headers)).json()
    assert len([item for item in analyses if item["incident_id"] == incident_id]) == 1


@pytest.mark.asyncio
async def test_analysis_direct_endpoint_works_when_demo_is_disabled(
    client, viewer_headers, monkeypatch,
):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    incident_id = (await client.post("/api/v1/demo/incidents", headers=viewer_headers)).json()["id"]

    # Disable demo mode and verify /api/v1/analysis/{incident_id} still functions independently.
    monkeypatch.setattr(settings, "demo_enabled", False)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "ai_mock_mode", True)

    response = await client.post(
        f"/api/v1/analysis/{incident_id}", headers=viewer_headers, json={"mode": "mock"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["is_mock"] is True
    assert result["affected_component"] == "order-service"
    assert result["failure_type"] == "CODE_ERROR"


@pytest.mark.asyncio
async def test_remediation_requires_engineer_review_and_persists_decision(
    client, viewer_headers, engineer_headers, monkeypatch,
):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    root = "/api/v1/demo/incidents"
    incident_id = (await client.post(root, headers=viewer_headers)).json()["id"]
    response = await client.post(f"{root}/{incident_id}/analysis", headers=viewer_headers)
    assert response.status_code == 200, response.text

    recommendations = f"/api/v1/remediation/{incident_id}"
    pending, = (await client.get(recommendations, headers=viewer_headers)).json()
    assert pending["status"] == "PENDING"
    path = f"/api/v1/remediation/{pending['id']}"
    assert (await client.post(f"{path}/approve", headers=viewer_headers)).status_code == 403
    approved = await client.post(f"{path}/approve", headers=engineer_headers)
    assert approved.status_code == 200, approved.text
    review = approved.json()
    assert review["status"] == "APPROVED" and review["reviewed_by"] and review["reviewed_at"]
    assert (await client.post(f"{path}/approve", headers=engineer_headers)).json() == review
    assert (await client.post(f"{path}/reject", headers=engineer_headers)).status_code == 409
    assert (await client.get(recommendations, headers=viewer_headers)).json() == [review]


@pytest.mark.asyncio
async def test_generic_incident_offline_analysis_and_non_s1_recommendation(
    client: AsyncClient, db_session, engineer_headers: dict[str, str],
) -> None:
    service = Service(name=f"manual-svc-{UUID(int=42)}", service_type=ServiceType.DATABASE.value)
    db_session.add(service)
    await db_session.flush()
    created = await client.post(
        "/api/v1/incidents",
        headers=engineer_headers,
        json={"title": "Pool saturation", "severity": "HIGH"},
    )
    assert created.status_code == 201
    incident_id = created.json()["id"]
    db_session.add(
        MetricSnapshot(
            service_id=service.id,
            incident_id=UUID(incident_id),
            metric_name="db_connection_pool_available",
            value=0.0,
            collection_status="ok",
        )
    )
    await db_session.commit()

    analysed = await client.post(
        f"/api/v1/analysis/{incident_id}", headers=engineer_headers, json={"mode": "offline"},
    )
    assert analysed.status_code == 200, analysed.text
    body = analysed.json()
    assert body["rca_mode"] == "RCA_BASELINE"
    assert body["failure_type"] == "RESOURCE_EXHAUSTION"
    recs = (await client.get(f"/api/v1/remediation/{incident_id}", headers=engineer_headers)).json()
    assert len(recs) == 1 and recs[0]["status"] == "PENDING"


@pytest.mark.asyncio
async def test_live_diagnosis_requires_engineer_or_admin(
    client: AsyncClient, monkeypatch: MonkeyPatch, viewer_headers: dict[str, str],
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    incident_id = (await client.post("/api/v1/demo/incidents", headers=viewer_headers)).json()["id"]
    assert (
        await client.post(f"/api/v1/analysis/{incident_id}", headers=viewer_headers, json={"mode": "live"})
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/analysis/{incident_id}/trigger", headers=viewer_headers, params={"mode": "live"})
    ).status_code == 403
