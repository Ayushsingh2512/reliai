import uuid

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio

INCIDENTS_URL = "/api/v1/incidents"


def _incident_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "title": f"pytest-incident-{uuid.uuid4()}",
        "description": "Synthetic incident created by the API test suite",
        "severity": "HIGH",
        "created_by_rule": "pytest-http-500-spike",
        "correlation_score": 0.82,
        "blast_radius": 3,
    }
    payload.update(overrides)
    return payload


async def _create_incident(
    client: AsyncClient,
    headers: dict[str, str],
    **overrides: object,
) -> dict:
    response = await client.post(
        INCIDENTS_URL, json=_incident_payload(**overrides), headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


# --- AUTHENTICATION / AUTHORIZATION TESTS ---


async def test_create_incident_requires_authentication(client: AsyncClient) -> None:
    response = await client.post(INCIDENTS_URL, json=_incident_payload())
    assert response.status_code == 401


async def test_list_incidents_requires_authentication(client: AsyncClient) -> None:
    response = await client.get(INCIDENTS_URL)
    assert response.status_code == 401


async def test_viewer_cannot_create_incident(
    client: AsyncClient, viewer_headers: dict[str, str]
) -> None:
    response = await client.post(
        INCIDENTS_URL, json=_incident_payload(), headers=viewer_headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Not enough privileges"


async def test_viewer_cannot_delete_incident(
    client: AsyncClient, engineer_headers: dict[str, str], viewer_headers: dict[str, str]
) -> None:
    incident = await _create_incident(client, engineer_headers)

    response = await client.delete(
        f"{INCIDENTS_URL}/{incident['id']}", headers=viewer_headers
    )
    assert response.status_code == 403


async def test_viewer_can_comment_but_cannot_mutate_status_or_severity_via_patch(
    client: AsyncClient, engineer_headers: dict[str, str], viewer_headers: dict[str, str]
) -> None:
    incident = await _create_incident(client, engineer_headers)

    denied_status = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"status": "RESOLVED"},
        headers=viewer_headers,
    )
    assert denied_status.status_code == 403

    denied_severity = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"severity": "CRITICAL"},
        headers=viewer_headers,
    )
    assert denied_severity.status_code == 403

    comment = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"comment": "Viewer investigation note"},
        headers=viewer_headers,
    )
    assert comment.status_code == 200
    assert comment.json()["status"] == "OPEN"


# --- CREATE TESTS ---


async def test_create_incident_persists_defaults(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    payload = _incident_payload()
    response = await client.post(INCIDENTS_URL, json=payload, headers=engineer_headers)

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["title"] == payload["title"]
    assert data["severity"] == "HIGH"
    assert data["status"] == "OPEN"
    assert data["detection_mode"] == "HYBRID_CORRELATION"
    assert data["resolved_at"] is None
    assert data["blast_radius"] == 3
    assert data["correlation_score"] == pytest.approx(0.82)
    assert data["detected_at"] is not None
    assert data["created_at"] is not None
    assert data["updated_at"] is not None

    detail = await client.get(f"{INCIDENTS_URL}/{data['id']}", headers=engineer_headers)
    assert detail.status_code == 200
    assert detail.json() == data


async def test_create_incident_accepts_explicit_detection_fields(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await client.post(
        INCIDENTS_URL,
        json=_incident_payload(
            severity="CRITICAL",
            detection_mode="THRESHOLD_ONLY",
            detected_at="2026-11-01T12:00:00",
        ),
        headers=engineer_headers,
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["severity"] == "CRITICAL"
    assert data["detection_mode"] == "THRESHOLD_ONLY"
    assert data["detected_at"].startswith("2026-11-01T12:00:00")


async def test_create_incident_rejects_invalid_fields(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    bad_severity = await client.post(
        INCIDENTS_URL,
        json=_incident_payload(severity="SUPER_HIGH"),
        headers=engineer_headers,
    )
    assert bad_severity.status_code == 422

    blank_title = await client.post(
        INCIDENTS_URL, json=_incident_payload(title=""), headers=engineer_headers
    )
    assert blank_title.status_code == 422

    bad_score = await client.post(
        INCIDENTS_URL,
        json=_incident_payload(correlation_score=1.5),
        headers=engineer_headers,
    )
    assert bad_score.status_code == 422


# --- LIST TESTS ---


async def test_list_incidents_filters_by_severity(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    low_ids = [
        (await _create_incident(client, engineer_headers, severity="LOW"))["id"]
        for _ in range(2)
    ]
    critical = await _create_incident(client, engineer_headers, severity="CRITICAL")

    response = await client.get(
        INCIDENTS_URL,
        params={"severity": "LOW", "limit": 100},
        headers=engineer_headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] >= 2
    assert body["limit"] == 100
    assert body["offset"] == 0
    assert all(item["severity"] == "LOW" for item in body["items"])
    returned_ids = {item["id"] for item in body["items"]}
    assert set(low_ids) <= returned_ids
    assert critical["id"] not in returned_ids


async def test_list_incidents_filters_by_status_and_paginates(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    created = [
        (await _create_incident(client, engineer_headers, severity="MEDIUM"))["id"]
        for _ in range(3)
    ]

    first_page = await client.get(
        INCIDENTS_URL,
        params={"status": "OPEN", "limit": 2, "offset": 0},
        headers=engineer_headers,
    )
    assert first_page.status_code == 200, first_page.text
    body = first_page.json()
    assert len(body["items"]) == 2
    assert body["total"] >= 3
    assert all(item["status"] == "OPEN" for item in body["items"])

    second_page = await client.get(
        INCIDENTS_URL,
        params={"status": "OPEN", "limit": 2, "offset": 2},
        headers=engineer_headers,
    )
    assert second_page.status_code == 200, second_page.text
    second_ids = {item["id"] for item in second_page.json()["items"]}
    assert set(created) <= ({item["id"] for item in body["items"]} | second_ids)

    bad_limit = await client.get(
        INCIDENTS_URL, params={"limit": 0}, headers=engineer_headers
    )
    assert bad_limit.status_code == 422

    bad_status = await client.get(
        INCIDENTS_URL, params={"status": "NOT_A_STATUS"}, headers=engineer_headers
    )
    assert bad_status.status_code == 422


# --- DETAIL TESTS ---


async def test_get_incident_not_found(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await client.get(
        f"{INCIDENTS_URL}/{uuid.uuid4()}", headers=engineer_headers
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Incident not found"


async def test_get_incident_rejects_malformed_uuid(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await client.get(f"{INCIDENTS_URL}/not-a-uuid", headers=engineer_headers)
    assert response.status_code == 422


# --- UPDATE TESTS ---


async def test_update_incident_fields(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    incident = await _create_incident(client, engineer_headers)

    response = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"severity": "CRITICAL", "description": "Updated by on-call engineer"},
        headers=engineer_headers,
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["severity"] == "CRITICAL"
    assert data["description"] == "Updated by on-call engineer"
    assert data["status"] == "OPEN"
    assert data["resolved_at"] is None


async def test_resolve_and_reopen_incident(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    incident = await _create_incident(client, engineer_headers)

    resolved = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"status": "RESOLVED"},
        headers=engineer_headers,
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "RESOLVED"
    assert resolved.json()["resolved_at"] is not None

    reopened = await client.patch(
        f"{INCIDENTS_URL}/{incident['id']}",
        json={"status": "INVESTIGATING"},
        headers=engineer_headers,
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "INVESTIGATING"
    assert reopened.json()["resolved_at"] is None


async def test_update_incident_not_found(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await client.patch(
        f"{INCIDENTS_URL}/{uuid.uuid4()}",
        json={"status": "RESOLVED"},
        headers=engineer_headers,
    )
    assert response.status_code == 404


# --- DELETE TESTS ---


async def test_delete_incident(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    incident = await _create_incident(client, engineer_headers)

    response = await client.delete(
        f"{INCIDENTS_URL}/{incident['id']}", headers=engineer_headers
    )
    assert response.status_code == 204
    assert response.content == b""

    detail = await client.get(f"{INCIDENTS_URL}/{incident['id']}", headers=engineer_headers)
    assert detail.status_code == 404


async def test_delete_incident_not_found(
    client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await client.delete(
        f"{INCIDENTS_URL}/{uuid.uuid4()}", headers=engineer_headers
    )
    assert response.status_code == 404
