"""Phase 4 read APIs: auth, filtering, ordering and pagination."""

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType

pytestmark = pytest.mark.asyncio

BASE = datetime.now(UTC).replace(tzinfo=None)


def _metric(service_id: uuid.UUID, minutes_ago: int, request_count: int) -> MetricSnapshot:
    return MetricSnapshot(
        service_id=service_id,
        incident_id=None,
        metric_name="http_metrics_window",
        value=0.01,
        timestamp=BASE - timedelta(minutes=minutes_ago),
        window_seconds=60,
        request_count=request_count,
        error_count=1,
        error_rate=0.01,
        p50_ms=5.0,
        p95_ms=50.0,
        collection_status="ok",
    )


def _log(
    service_id: uuid.UUID, minutes_ago: int, level: str, message: str, slow: bool = False
) -> LogSnapshot:
    moment = BASE - timedelta(minutes=minutes_ago)
    entry: dict[str, Any] = {
        "timestamp": moment.isoformat(),
        "level": level,
        "message": message,
        "service": "order-service",
    }
    if slow:
        entry["slow"] = True
    return LogSnapshot(
        incident_id=None,
        service_id=service_id,
        window_start=moment,
        window_end=moment,
        entries=[entry],
        entry_count=1,
        level=level,
        message=message,
        fingerprint=uuid.uuid4().hex,
    )


@pytest_asyncio.fixture
async def signal_service(db_session: AsyncSession) -> AsyncGenerator[Service, None]:
    service = Service(
        name=f"signals-test-{uuid.uuid4()}",
        service_type=ServiceType.API.value,
    )
    db_session.add(service)
    await db_session.commit()
    await db_session.refresh(service)
    service_id = service.id

    yield service

    async with AsyncSessionLocal() as session:
        await session.execute(delete(LogSnapshot).where(LogSnapshot.service_id == service_id))
        await session.execute(
            delete(MetricSnapshot).where(MetricSnapshot.service_id == service_id)
        )
        await session.execute(delete(Service).where(Service.id == service_id))
        await session.commit()


async def _seed_metrics(db_session: AsyncSession, service_id: uuid.UUID) -> None:
    db_session.add_all(
        [
            _metric(service_id, 30, 10),
            _metric(service_id, 20, 20),
            _metric(service_id, 10, 30),
        ]
    )
    await db_session.commit()


async def test_metrics_requires_authentication(
    client: AsyncClient, signal_service: Service
) -> None:
    response = await client.get(f"/api/v1/services/{signal_service.id}/metrics")
    assert response.status_code == 401


async def test_logs_requires_authentication(
    client: AsyncClient, signal_service: Service
) -> None:
    response = await client.get(f"/api/v1/services/{signal_service.id}/logs")
    assert response.status_code == 401


async def test_metrics_returns_newest_first_and_paginates(
    client: AsyncClient,
    db_session: AsyncSession,
    signal_service: Service,
    viewer_headers: dict[str, str],
) -> None:
    await _seed_metrics(db_session, signal_service.id)

    response = await client.get(
        f"/api/v1/services/{signal_service.id}/metrics",
        headers=viewer_headers,
        params={"limit": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["service"] == signal_service.name
    assert body["count"] == 2
    assert body["limit"] == 2
    assert [item["request_count"] for item in body["items"]] == [30, 20]

    item = body["items"][0]
    assert set(item) == {
        "id",
        "service_id",
        "collected_at",
        "window_seconds",
        "request_count",
        "error_count",
        "error_rate",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "db_connection_pool_available",
        "collection_status",
        "error_message",
    }
    assert item["window_seconds"] == 60
    assert item["error_rate"] == pytest.approx(0.01)
    assert item["collection_status"] == "ok"
    datetime.fromisoformat(item["collected_at"])


async def test_metrics_since_filter(
    client: AsyncClient,
    db_session: AsyncSession,
    signal_service: Service,
    engineer_headers: dict[str, str],
) -> None:
    await _seed_metrics(db_session, signal_service.id)
    since = (BASE - timedelta(minutes=15)).isoformat()

    response = await client.get(
        f"/api/v1/services/{signal_service.id}/metrics",
        headers=engineer_headers,
        params={"since": since},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["request_count"] == 30


async def test_service_can_be_addressed_by_name(
    client: AsyncClient,
    db_session: AsyncSession,
    signal_service: Service,
    viewer_headers: dict[str, str],
) -> None:
    await _seed_metrics(db_session, signal_service.id)

    response = await client.get(
        f"/api/v1/services/{signal_service.name}/metrics",
        headers=viewer_headers,
    )

    assert response.status_code == 200
    assert response.json()["count"] == 3


async def test_unknown_service_returns_404(
    client: AsyncClient, viewer_headers: dict[str, str]
) -> None:
    for identifier in (str(uuid.uuid4()), f"nope-{uuid.uuid4()}"):
        response = await client.get(
            f"/api/v1/services/{identifier}/metrics", headers=viewer_headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "Service not found"


async def test_metrics_limit_validation(
    client: AsyncClient, signal_service: Service, viewer_headers: dict[str, str]
) -> None:
    response = await client.get(
        f"/api/v1/services/{signal_service.id}/metrics",
        headers=viewer_headers,
        params={"limit": 0},
    )
    assert response.status_code == 422


async def test_logs_filter_by_level(
    client: AsyncClient,
    db_session: AsyncSession,
    signal_service: Service,
    viewer_headers: dict[str, str],
) -> None:
    db_session.add_all(
        [
            _log(signal_service.id, 30, "ERROR", "injected crash"),
            _log(signal_service.id, 20, "WARNING", "chaos activated"),
            _log(signal_service.id, 10, "INFO", "slow request", slow=True),
        ]
    )
    await db_session.commit()

    errors = await client.get(
        f"/api/v1/services/{signal_service.id}/logs",
        headers=viewer_headers,
        params={"level": "error"},
    )
    assert errors.status_code == 200
    assert errors.json()["count"] == 1
    assert errors.json()["items"][0]["level"] == "ERROR"
    assert errors.json()["items"][0]["message"] == "injected crash"

    warnings = await client.get(
        f"/api/v1/services/{signal_service.id}/logs",
        headers=viewer_headers,
        params={"level": "WARNING"},
    )
    assert warnings.json()["count"] == 1
    assert warnings.json()["items"][0]["message"] == "chaos activated"

    everything = await client.get(
        f"/api/v1/services/{signal_service.id}/logs", headers=viewer_headers
    )
    body = everything.json()
    assert body["count"] == 3
    assert [item["level"] for item in body["items"]] == ["INFO", "WARNING", "ERROR"]
    assert body["items"][0]["is_slow"] is True
    assert body["items"][1]["is_slow"] is False
    assert body["items"][0]["entry"]["message"] == "slow request"


async def test_logs_since_and_limit(
    client: AsyncClient,
    db_session: AsyncSession,
    signal_service: Service,
    viewer_headers: dict[str, str],
) -> None:
    db_session.add_all(
        [
            _log(signal_service.id, 30, "ERROR", "oldest"),
            _log(signal_service.id, 20, "ERROR", "middle"),
            _log(signal_service.id, 10, "ERROR", "newest"),
        ]
    )
    await db_session.commit()

    response = await client.get(
        f"/api/v1/services/{signal_service.id}/logs",
        headers=viewer_headers,
        params={
            "since": (BASE - timedelta(minutes=25)).isoformat(),
            "limit": 2,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert body["limit"] == 2
    assert [item["message"] for item in body["items"]] == ["newest", "middle"]
