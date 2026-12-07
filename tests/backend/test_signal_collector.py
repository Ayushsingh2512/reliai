"""Phase 4 collector: storage, dedupe, failure isolation and retention."""

import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from app.config import settings
from app.core.detection import HTTP_5XX_RULE, POOL_RULE, REDIS_RULE
from app.core.ingestion.collector import (
    ERROR_STATUS,
    METRIC_NAME,
    MISSING_SERVICE_STATUS,
    OK_STATUS,
    SignalCollector,
)
from app.database import AsyncSessionLocal
from app.models.incident import Incident
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.asyncio

SLOW_THRESHOLD_MS = 500


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def metrics_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "service": "order-service",
        "window_seconds": 60,
        "request_count": 12,
        "error_count": 3,
        "error_rate": 0.25,
        "p50_ms": 4.2,
        "p95_ms": 88.5,
    }
    payload.update(overrides)
    return payload


def log_entry(
    *,
    level: str = "ERROR",
    message: str = "boom",
    seq: int = 1,
    status: int = 500,
    duration_ms: float = 5.0,
) -> dict[str, Any]:
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "service": "order-service",
        "level": level,
        "request_id": str(uuid.uuid4()),
        "path": "/orders",
        "status": status,
        "duration_ms": duration_ms,
        "error": None if status < 500 else "injected crash",
        "message": message,
        "seq": seq,
    }


def logs_payload(entries: list[dict[str, Any]], next_since: int | None = None) -> dict[str, Any]:
    return {
        "entries": entries,
        "count": len(entries),
        "next_since": entries[-1]["seq"] if entries and next_since is None else (next_since or 0),
    }


def make_handler(
    *,
    metrics: dict[str, Any] | None = None,
    logs: dict[str, Any] | None = None,
    seen: list[httpx.Request] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/metrics":
            return httpx.Response(200, json=metrics if metrics is not None else metrics_payload())
        if request.url.path == "/logs":
            return httpx.Response(200, json=logs if logs is not None else logs_payload([]))
        return httpx.Response(404, json={"detail": "not found"})

    return handler


def make_collector(
    service_name: str,
    handler: Callable[[httpx.Request], httpx.Response],
    **overrides: Any,
) -> SignalCollector:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://order-service:8000",
        headers={"X-Chaos-Token": "test-token"},
    )
    return SignalCollector(
        service_name=service_name,
        client=client,
        token="test-token",
        slow_threshold_ms=SLOW_THRESHOLD_MS,
        **overrides,
    )


@pytest_asyncio.fixture
async def collector_service(db_session: AsyncSession) -> AsyncGenerator[Service, None]:
    service = Service(
        name=f"collector-test-{uuid.uuid4()}",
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


async def _metrics(db_session: AsyncSession, service_id: uuid.UUID) -> list[MetricSnapshot]:
    stmt = (
        select(MetricSnapshot)
        .where(MetricSnapshot.service_id == service_id)
        .order_by(MetricSnapshot.timestamp)
    )
    return list((await db_session.execute(stmt)).scalars().all())


async def _logs(db_session: AsyncSession, service_id: uuid.UUID) -> list[LogSnapshot]:
    stmt = (
        select(LogSnapshot)
        .where(LogSnapshot.service_id == service_id)
        .order_by(LogSnapshot.window_start)
    )
    return list((await db_session.execute(stmt)).scalars().all())


@pytest.mark.parametrize(("labels", "rule", "error"), [
    ({"redis_operations_error_rate": 0.25}, REDIS_RULE, "status 503"),
    ({"db_connection_pool_available": 0, "db_query_p99_ms": 1400}, POOL_RULE, "injected pool_saturation"),
])
async def test_dependency_errors_with_slow_requests_open_only_specific_incident(
    db_session: AsyncSession, collector_service: Service, monkeypatch: pytest.MonkeyPatch,
    labels: dict, rule: str, error: str,
) -> None:
    timestamp = _now()

    def handler(request: httpx.Request) -> httpx.Response:
        entry = {**log_entry(status=503), "timestamp": timestamp.isoformat(), "error": error}
        return make_handler(
            metrics=metrics_payload(timestamp=timestamp.isoformat(), p99_ms=1400, **labels),
            logs=logs_payload([entry]),
        )(request)

    collector = make_collector("order-service", handler, automatic_detection=True)

    async def resolve_service() -> uuid.UUID:
        return collector_service.id

    monkeypatch.setattr(collector, "_resolve_service_id", resolve_service)
    try:
        for _ in range(2):
            assert (await collector.poll_once()).status == OK_STATUS
            timestamp += timedelta(seconds=10)
        incidents = (await db_session.scalars(select(Incident).where(
            Incident.metric_snapshots.any(MetricSnapshot.service_id == collector_service.id),
        ))).all()
        assert [incident.created_by_rule for incident in incidents] == [rule]
    finally:
        await db_session.execute(delete(Incident).where(
            Incident.metric_snapshots.any(MetricSnapshot.service_id == collector_service.id),
        ))
        await db_session.commit()
        await collector._client.aclose()


async def test_two_polls_create_one_investigation_and_link_collected_evidence(
    db_session: AsyncSession, client: httpx.AsyncClient,
    viewer_headers: dict[str, str], engineer_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "demo_enabled", True)
    service = await db_session.scalar(select(Service).where(Service.name == "order-service"))
    if service is None:
        service = Service(name="order-service", service_type=ServiceType.API.value)
        db_session.add(service)
        await db_session.commit()
    now = _now()
    timestamp = now
    healthy = True
    failure = log_entry(message="http_request")

    def handler(request: httpx.Request) -> httpx.Response:
        return make_handler(
            metrics=metrics_payload(
                timestamp=timestamp.isoformat(),
                **({"error_count": 0, "error_rate": 0.0} if healthy else {}),
            ),
            logs=logs_payload(
                [failure] if not healthy and request.url.params.get("since") == "0" else [],
                0 if healthy else 1,
            ),
        )(request)

    collector = make_collector("order-service", handler, automatic_detection=True)
    query = select(Incident).where(
        Incident.created_by_rule == HTTP_5XX_RULE, Incident.detected_at >= now,
    )
    try:
        assert (await collector.poll_once()).status == OK_STATUS
        assert await db_session.scalar(query) is None
        healthy = False
        timestamp += timedelta(seconds=10)
        assert (await collector.poll_once()).status == OK_STATUS
        assert await db_session.scalar(query) is None
        timestamp += timedelta(seconds=10)
        assert (await collector.poll_once()).status == OK_STATUS
        incident = (await db_session.scalars(query)).one()
        assert incident.severity == "HIGH"
        root = "/api/v1/demo"
        response = await client.get(f"{root}/detected-incidents", headers=viewer_headers)
        assert any(row["id"] == str(incident.id) for row in response.json())
        investigation = f"{root}/incidents/{incident.id}"
        response = await client.get(f"{investigation}/investigation", headers=viewer_headers)
        assert response.status_code == 200
        assert [item["kind"] for item in response.json()["evidence"]] == ["Metric", "Metric", "Log"]
        assert response.json()["linked_poll_count"] == 2
        original_evidence = response.json()["evidence"]
        timestamp += timedelta(seconds=10)
        assert (await collector.poll_once()).status == OK_STATUS
        assert (await db_session.scalars(query)).one().id == incident.id
        response = await client.get(f"{investigation}/investigation", headers=viewer_headers)
        assert response.status_code == 200
        assert response.json()["linked_poll_count"] == 3
        assert response.json()["latest_poll_at"] == timestamp.isoformat()
        assert response.json()["evidence"] == original_evidence
        response = await client.post(f"{investigation}/analysis", headers=viewer_headers)
        assert response.status_code == 200
        assert response.json()["failure_type"] == "CODE_ERROR"
        response = await client.patch(
            f"/api/v1/incidents/{incident.id}",
            json={"status": "RESOLVED"},
            headers=engineer_headers,
        )
        assert response.status_code == 200
        assert response.json()["resolved_at"]
        response = await client.get(f"/api/v1/incidents/{incident.id}", headers=viewer_headers)
        assert response.status_code == 200
        assert response.json()["status"] == "RESOLVED"
    finally:
        await db_session.execute(
            delete(Incident).where(
                Incident.created_by_rule == HTTP_5XX_RULE, Incident.detected_at >= now,
            )
        )
        await db_session.commit()


async def test_poll_stores_metric_snapshot_and_keeps_failures_and_slow_lines(
    collector_service: Service, db_session: AsyncSession
) -> None:
    entries = [
        log_entry(level="ERROR", message="injected crash", seq=1),
        log_entry(level="WARNING", message="chaos activated", seq=2, status=200),
        log_entry(level="INFO", message="fast ok", seq=3, status=200, duration_ms=3.0),
        log_entry(level="INFO", message="slow ok", seq=4, status=200, duration_ms=900.0),
    ]
    collector = make_collector(
        collector_service.name,
        make_handler(logs=logs_payload(entries)),
    )

    result = await collector.poll_once()

    assert result.status == OK_STATUS
    assert result.stored_logs == 3
    assert result.duplicate_logs == 0
    assert result.error is None

    snapshots = await _metrics(db_session, collector_service.id)
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot.metric_name == METRIC_NAME
    assert snapshot.collection_status == OK_STATUS
    assert snapshot.service_id == collector_service.id
    assert snapshot.incident_id is None
    assert snapshot.window_seconds == 60
    assert snapshot.request_count == 12
    assert snapshot.error_count == 3
    assert snapshot.error_rate == pytest.approx(0.25)
    assert snapshot.p50_ms == pytest.approx(4.2)
    assert snapshot.p95_ms == pytest.approx(88.5)
    assert snapshot.value == pytest.approx(0.25)
    assert snapshot.timestamp is not None

    stored = await _logs(db_session, collector_service.id)
    assert [row.level for row in stored] == ["ERROR", "WARNING", "INFO"]
    assert [row.message for row in stored] == ["injected crash", "chaos activated", "slow ok"]
    assert all(row.entry_count == 1 and len(row.entries) == 1 for row in stored)
    assert all(row.incident_id is None for row in stored)
    assert stored[2].entries[0]["slow"] is True
    assert "slow" not in stored[0].entries[0]
    assert all(len(row.fingerprint or "") == 64 for row in stored)


async def test_repeated_lines_are_deduplicated(
    collector_service: Service, db_session: AsyncSession
) -> None:
    entries = [log_entry(level="ERROR", seq=index + 1) for index in range(3)]
    collector = make_collector(
        collector_service.name,
        make_handler(logs=logs_payload(entries)),
    )

    first = await collector.poll_once()
    second = await collector.poll_once()

    assert first.stored_logs == 3
    assert second.stored_logs == 0
    assert second.duplicate_logs == 3

    rows = await _logs(db_session, collector_service.id)
    assert len(rows) == 3
    assert len({row.fingerprint for row in rows}) == 3


async def test_log_cursor_advances_from_next_since(collector_service: Service) -> None:
    seen: list[httpx.Request] = []
    handler = make_handler(
        logs=logs_payload([log_entry(seq=7)], next_since=7),
        seen=seen,
    )
    collector = make_collector(collector_service.name, handler)

    await collector.poll_once()
    await collector.poll_once()

    log_requests = [req for req in seen if req.url.path == "/logs"]
    assert [req.url.params["since"] for req in log_requests] == ["0", "7"]


async def test_cursor_resets_when_service_sequence_restarts(
    collector_service: Service, db_session: AsyncSession
) -> None:
    seen: list[int] = []
    first_page = {"pending": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/metrics":
            return httpx.Response(200, json=metrics_payload())
        since = int(request.url.params["since"])
        seen.append(since)
        if first_page["pending"]:
            first_page["pending"] = False
            entry = log_entry(seq=500, message="before restart")
            return httpx.Response(
                200,
                json={"entries": [entry], "count": 1, "next_since": 500, "tail": 500},
            )
        if since > 2:
            # The service restarted: it only holds seq 1..2 now.
            return httpx.Response(
                200, json={"entries": [], "count": 0, "next_since": since, "tail": 2}
            )
        entry = log_entry(seq=1, message="after restart")
        return httpx.Response(
            200,
            json={"entries": [entry], "count": 1, "next_since": 1, "tail": 2},
        )

    collector = make_collector(collector_service.name, handler)

    first = await collector.poll_once()
    second = await collector.poll_once()

    assert first.stored_logs == 1
    assert second.stored_logs == 1
    assert seen == [0, 500, 0]

    rows = await _logs(db_session, collector_service.id)
    assert {row.message for row in rows} == {"before restart", "after restart"}


async def test_connection_error_records_failed_poll_without_raising(
    collector_service: Service, db_session: AsyncSession
) -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    collector = make_collector(collector_service.name, failing_handler)

    result = await collector.poll_once()

    assert result.status == ERROR_STATUS
    assert result.error is not None and "ConnectError" in result.error

    snapshots = await _metrics(db_session, collector_service.id)
    assert len(snapshots) == 1
    failed = snapshots[0]
    assert failed.collection_status == ERROR_STATUS
    assert failed.error_message is not None and "connection refused" in failed.error_message
    assert failed.request_count is None
    assert failed.error_rate is None
    assert failed.value is None
    assert failed.metric_name == METRIC_NAME


async def test_malformed_metrics_payload_records_failed_poll(
    collector_service: Service, db_session: AsyncSession
) -> None:
    collector = make_collector(
        collector_service.name,
        make_handler(metrics={"timestamp": datetime.now(UTC).isoformat(), "request_count": 1}),
    )

    result = await collector.poll_once()

    assert result.status == ERROR_STATUS
    snapshots = await _metrics(db_session, collector_service.id)
    assert len(snapshots) == 1
    assert snapshots[0].collection_status == ERROR_STATUS
    assert snapshots[0].error_message is not None
    assert "numeric" in snapshots[0].error_message


async def test_unregistered_service_is_skipped_without_rows(db_session: AsyncSession) -> None:
    collector = make_collector(
        f"missing-{uuid.uuid4()}",
        make_handler(logs=logs_payload([log_entry(seq=1)])),
    )

    result = await collector.poll_once()

    assert result.status == MISSING_SERVICE_STATUS
    count = (
        await db_session.execute(
            select(func.count()).select_from(MetricSnapshot).where(
                MetricSnapshot.metric_labels["service"].astext == collector.service_name
            )
        )
    ).scalar_one()
    assert count == 0


async def test_retention_deletes_old_periodic_rows_but_keeps_evidence(
    collector_service: Service, db_session: AsyncSession
) -> None:
    old = _now() - timedelta(hours=48)
    fresh = _now()

    incident = Incident(title=f"retention-{uuid.uuid4()}", severity="HIGH")
    db_session.add(incident)
    await db_session.commit()
    await db_session.refresh(incident)
    incident_id = incident.id

    db_session.add_all(
        [
            MetricSnapshot(
                service_id=collector_service.id,
                incident_id=None,
                metric_name=METRIC_NAME,
                value=0.0,
                timestamp=old,
                collection_status=OK_STATUS,
            ),
            MetricSnapshot(
                service_id=collector_service.id,
                incident_id=None,
                metric_name=METRIC_NAME,
                value=0.0,
                timestamp=fresh,
                collection_status=OK_STATUS,
            ),
            MetricSnapshot(
                service_id=collector_service.id,
                incident_id=incident_id,
                metric_name=METRIC_NAME,
                value=0.0,
                timestamp=old,
                collection_status=OK_STATUS,
            ),
            LogSnapshot(
                incident_id=None,
                service_id=collector_service.id,
                window_start=old,
                window_end=old,
                entries=[{"level": "ERROR", "message": "old"}],
                entry_count=1,
                level="ERROR",
                message="old",
                fingerprint=f"old-{uuid.uuid4()}",
            ),
            LogSnapshot(
                incident_id=None,
                service_id=collector_service.id,
                window_start=fresh,
                window_end=fresh,
                entries=[{"level": "ERROR", "message": "fresh"}],
                entry_count=1,
                level="ERROR",
                message="fresh",
                fingerprint=f"fresh-{uuid.uuid4()}",
            ),
            LogSnapshot(
                incident_id=incident_id,
                service_id=collector_service.id,
                window_start=old,
                window_end=old,
                entries=[{"level": "ERROR", "message": "evidence"}],
                entry_count=1,
                level="ERROR",
                message="evidence",
                fingerprint=f"evidence-{uuid.uuid4()}",
            ),
        ]
    )
    await db_session.commit()

    collector = make_collector(
        collector_service.name,
        make_handler(),
        retention_hours=24,
    )
    deleted_metrics, deleted_logs = await collector.cleanup()

    assert (deleted_metrics, deleted_logs) == (1, 1)

    remaining_metrics = await _metrics(db_session, collector_service.id)
    remaining_logs = await _logs(db_session, collector_service.id)
    assert len(remaining_metrics) == 2
    assert {row.incident_id for row in remaining_metrics} == {None, incident_id}
    assert len(remaining_logs) == 2
    assert {row.incident_id for row in remaining_logs} == {None, incident_id}

    async with AsyncSessionLocal() as session:
        await session.execute(delete(Incident).where(Incident.id == incident_id))
        await session.commit()
