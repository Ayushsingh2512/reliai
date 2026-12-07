"""Tests for the Phase 3 demo order service: CRUD, metrics, logs, chaos."""

import json
import logging
import mmap
import time
from datetime import datetime
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

REQUIRED_LOG_FIELDS = {
    "timestamp",
    "service",
    "level",
    "request_id",
    "path",
    "status",
    "duration_ms",
    "error",
}


def _order_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "user_id": "42",
        "item": "Standing desk",
        "amount": 349.5,
    }
    payload.update(overrides)
    return payload


# --- ENDPOINT TESTS ---


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "order-service"}


def test_readiness_checks_order_database_without_polluting_metrics(client: TestClient) -> None:
    before = client.get("/metrics").json()["request_count"]
    assert client.get("/ready").json() == {"status": "ready"}
    assert client.get("/metrics").json()["request_count"] == before


def test_redis_cache_failure_records_operation_errors_and_recovers(client, service_module, monkeypatch):
    cache = AsyncMock()
    monkeypatch.setattr(service_module, "order_cache", cache)
    monkeypatch.setattr(service_module, "redis_metrics", service_module.RollingMetrics(60))
    assert client.get("/orders/A100").status_code == 200
    assert client.get("/metrics").json()["redis_operations_error_rate"] == 0
    cache.set.side_effect = RedisConnectionError("unavailable")
    assert client.get("/orders/A100").status_code == 503
    assert client.get("/metrics").json()["redis_operations_error_rate"] == 0.5
    cache.set.side_effect = None
    assert client.get("/orders/A100").status_code == 200


def test_memory_fault_cleanup_releases_allocation(client, service_module, monkeypatch, chaos_headers):
    memory = mmap.mmap(-1, mmap.PAGESIZE)
    monkeypatch.setattr(service_module, "allocate_pressure_memory", lambda: memory)
    try:
        response = client.post("/chaos", headers=chaos_headers, json={
            "mode": "memory_pressure", "duration_seconds": 30, "latency_ms": 1,
        })
        assert response.status_code == 200
        assert not memory.closed
        assert client.get("/orders/A100").status_code == 200
        assert client.get("/metrics").json()["p99_ms"] >= 1
        assert client.delete("/chaos", headers=chaos_headers).status_code == 200
        assert memory.closed
        assert client.get("/metrics").json()["request_count"] == 0
    finally:
        client.delete("/chaos", headers=chaos_headers)
        memory.close()


def test_create_and_get_order(client: TestClient) -> None:
    created = client.post("/orders", json=_order_payload())
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["id"].startswith("ord_")
    assert body["user_id"] == "42"
    assert body["item"] == "Standing desk"
    assert body["amount"] == 349.5
    assert body["status"] == "created"
    assert body["created_at"]

    fetched = client.get(f"/orders/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == body


def test_list_orders_contains_created_order(client: TestClient) -> None:
    created = client.post(
        "/orders",
        json=_order_payload(item=f"Monitor {time.time_ns()}"),
    )
    assert created.status_code == 201

    response = client.get("/orders")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == len(body["orders"])
    assert body["count"] >= 1
    assert created.json()["id"] in {order["id"] for order in body["orders"]}


def test_get_missing_order_returns_404(client: TestClient) -> None:
    response = client.get("/orders/does-not-exist")
    assert response.status_code == 404
    assert response.json()["detail"] == "Order not found"


def test_create_order_validation(client: TestClient) -> None:
    assert client.post("/orders", json=_order_payload(amount=0)).status_code == 422
    assert client.post("/orders", json=_order_payload(item="")).status_code == 422
    assert client.post("/orders", json={"user_id": "42"}).status_code == 422


# --- METRICS TESTS ---


def test_metrics_shape(client: TestClient) -> None:
    response = client.get("/metrics")
    assert response.status_code == 200
    body = response.json()

    for key in (
        "window_seconds",
        "request_count",
        "error_count",
        "error_rate",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "db_connection_pool_available",
        "timestamp",
    ):
        assert key in body, f"missing metrics key: {key}"

    assert body["window_seconds"] == 60
    assert body["request_count"] >= 0
    assert body["error_count"] <= body["request_count"]
    assert 0.0 <= body["error_rate"] <= 1.0
    assert body["p50_ms"] <= body["p95_ms"] <= body["p99_ms"]
    datetime.fromisoformat(body["timestamp"])


def test_pool_fault_reserves_real_connections_and_clear_releases_them(
    client: TestClient, chaos_headers: dict[str, str], service_module: ModuleType, monkeypatch,
) -> None:
    monkeypatch.setattr(service_module, "db_metrics", service_module.RollingMetrics(60))
    assert client.get("/orders").status_code == 200
    capacity = client.get("/metrics").json()["db_connection_pool_available"]
    observed_queries = service_module.db_metrics.snapshot()["request_count"]
    assert capacity > 2
    fault = client.post("/chaos", headers=chaos_headers, json={"mode": "pool_saturation", "duration_seconds": 30})
    assert fault.status_code == 200, fault.text
    assert client.get("/metrics").json()["db_connection_pool_available"] == 0
    assert "db_connection_pool_available 0.0" in client.get("/prometheus").text
    assert client.get("/orders").status_code == 503
    assert service_module.db_metrics.snapshot()["request_count"] == observed_queries
    cleared = client.delete("/chaos", headers=chaos_headers)
    assert cleared.status_code == 200
    assert client.get("/metrics").json()["db_connection_pool_available"] == capacity
    assert client.get("/orders").status_code == 200


def test_query_latency_fault_is_measured_in_postgresql(client: TestClient, chaos_headers: dict[str, str]) -> None:
    fault = client.post(
        "/chaos", headers=chaos_headers,
        json={"mode": "db_query_latency", "duration_seconds": 30, "latency_ms": 1200},
    )
    assert fault.status_code == 200
    try:
        assert client.get("/orders/A100").status_code == 200
        observed = client.get("/metrics").json()
        assert observed["db_query_p99_ms"] >= 1000
        assert observed["p99_ms"] >= 1000
    finally:
        assert client.delete("/chaos", headers=chaos_headers).status_code == 200
    assert client.get("/orders/A100").status_code == 200


def test_metrics_count_requests_and_errors(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    before = client.get("/metrics").json()
    assert client.get("/health").status_code == 200
    assert client.get("/orders").status_code == 200

    poison = client.post(
        "/chaos",
        json={"mode": "crash", "duration_seconds": 10},
        headers=chaos_headers,
    )
    assert poison.status_code == 200
    assert client.get("/orders").status_code == 500
    assert client.delete("/chaos", headers=chaos_headers).status_code == 200

    after = client.get("/metrics").json()
    assert after["request_count"] >= before["request_count"] + 3
    assert after["error_count"] >= before["error_count"] + 1
    assert after["error_rate"] > 0


# --- STRUCTURED LOG TESTS ---


def test_request_logs_are_single_line_json(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
    service_module: ModuleType,
) -> None:
    caplog.set_level(logging.INFO, logger="order-service")
    assert client.get("/health").status_code == 200

    records = [
        record for record in caplog.records if getattr(record, "path", None) == "/health"
    ]
    assert records, "no request log record captured"

    formatter = service_module.JsonFormatter()
    for record in records:
        line = formatter.format(record)
        assert "\n" not in line, "log line must be a single line"
        payload = json.loads(line)
        assert REQUIRED_LOG_FIELDS <= payload.keys()
        assert payload["service"] == "order-service"
        assert payload["level"] == "INFO"
        assert payload["status"] == 200
        assert payload["error"] is None
        assert payload["request_id"]
        assert isinstance(payload["duration_ms"], (int, float))


# --- CHAOS AUTH TESTS ---


def test_chaos_requires_secret_token(client: TestClient) -> None:
    body = {"mode": "crash", "duration_seconds": 5}
    assert client.post("/chaos", json=body).status_code == 401
    assert client.get("/chaos").status_code == 401
    assert client.delete("/chaos").status_code == 401
    assert (
        client.post(
            "/chaos", json=body, headers={"X-Chaos-Token": "wrong-token"}
        ).status_code
        == 401
    )
    assert client.get("/chaos", headers={"X-Chaos-Token": "wrong-token"}).status_code == 401


def test_chaos_set_status_and_clear(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    created = client.post(
        "/chaos",
        json={"mode": "crash", "duration_seconds": 30},
        headers=chaos_headers,
    )
    assert created.status_code == 200
    state = created.json()
    assert state["active"] is True
    assert state["mode"] == "crash"
    assert 0 < state["remaining_seconds"] <= 30
    assert state["expires_at"]

    status = client.get("/chaos", headers=chaos_headers)
    assert status.status_code == 200
    assert status.json()["mode"] == "crash"

    cleared = client.delete("/chaos", headers=chaos_headers)
    assert cleared.status_code == 200
    assert cleared.json()["active"] is False
    assert cleared.json()["mode"] is None


# --- FAILURE MODE TESTS ---


def test_crash_mode_returns_500(client: TestClient, chaos_headers: dict[str, str]) -> None:
    client.post(
        "/chaos",
        json={"mode": "crash", "duration_seconds": 30},
        headers=chaos_headers,
    )

    assert client.get("/orders").status_code == 500
    assert client.get("/orders/A100").status_code == 500
    assert client.get("/health").status_code == 500
    # Control and metrics stay reachable so the failure can be inspected/cleared.
    assert client.get("/metrics").status_code == 200
    assert client.get("/chaos", headers=chaos_headers).status_code == 200

    client.delete("/chaos", headers=chaos_headers)
    assert client.get("/orders").status_code == 200


def test_latency_mode_delays_requests(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    injected_ms = 250
    response = client.post(
        "/chaos",
        json={
            "mode": "latency",
            "duration_seconds": 30,
            "latency_ms": injected_ms,
        },
        headers=chaos_headers,
    )
    assert response.status_code == 200
    assert response.json()["latency_ms"] == injected_ms

    started = time.perf_counter()
    delayed = client.get("/orders")
    elapsed = time.perf_counter() - started
    assert delayed.status_code == 200
    assert elapsed >= (injected_ms / 1000) * 0.9

    client.delete("/chaos", headers=chaos_headers)
    started = time.perf_counter()
    assert client.get("/orders").status_code == 200
    assert time.perf_counter() - started < injected_ms / 1000


def test_db_error_mode_returns_503(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    client.post(
        "/chaos",
        json={"mode": "db_error", "duration_seconds": 30},
        headers=chaos_headers,
    )

    assert client.post("/orders", json=_order_payload()).status_code == 503
    assert client.get("/orders").status_code == 503
    assert client.get("/orders/A100").status_code == 503
    # Health is liveness-only, so it stays up while DB operations fail.
    assert client.get("/health").status_code == 200

    client.delete("/chaos", headers=chaos_headers)
    assert client.get("/orders").status_code == 200


# --- LOG READ ENDPOINT TESTS ---


def test_logs_requires_token(client: TestClient) -> None:
    assert client.get("/logs").status_code == 401
    assert client.get("/logs", headers={"X-Chaos-Token": "wrong-token"}).status_code == 401


def test_logs_returns_buffered_json_entries(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    assert client.get("/health").status_code == 200

    response = client.get(
        "/logs", params={"since": 0, "limit": 100}, headers=chaos_headers
    )
    assert response.status_code == 200
    body = response.json()

    assert body["count"] == len(body["entries"])
    assert body["count"] >= 1
    assert body["next_since"] == body["entries"][-1]["seq"]
    assert body["tail"] >= body["next_since"]
    assert "/health" in {entry["path"] for entry in body["entries"]}

    for entry in body["entries"]:
        assert REQUIRED_LOG_FIELDS <= entry.keys()
        assert isinstance(entry["seq"], int)
        assert entry["service"] == "order-service"


def test_logs_since_cursor_and_limit(
    client: TestClient, chaos_headers: dict[str, str]
) -> None:
    for _ in range(3):
        assert client.get("/health").status_code == 200

    # Drain the whole buffer so the cursor sits at its tail, independent of
    # entries left behind by earlier tests in this module.
    first = client.get(
        "/logs", params={"since": 0, "limit": 1000}, headers=chaos_headers
    ).json()
    cursor = first["next_since"]
    assert cursor > 0
    assert all(entry["seq"] <= cursor for entry in first["entries"])

    assert client.get("/health").status_code == 200
    after = client.get(
        "/logs", params={"since": cursor, "limit": 50}, headers=chaos_headers
    ).json()

    # Only entries newer than the cursor come back, oldest first.
    assert after["count"] >= 1
    assert all(entry["seq"] > cursor for entry in after["entries"])
    assert [entry["seq"] for entry in after["entries"]] == sorted(
        entry["seq"] for entry in after["entries"]
    )
    assert after["next_since"] == after["entries"][-1]["seq"]
    assert "/health" in {entry["path"] for entry in after["entries"]}

    limited = client.get(
        "/logs", params={"since": cursor, "limit": 1}, headers=chaos_headers
    ).json()
    assert limited["count"] == 1
    assert limited["entries"][0]["seq"] > cursor


def test_chaos_auto_expires(client: TestClient, chaos_headers: dict[str, str]) -> None:
    client.post(
        "/chaos",
        json={"mode": "crash", "duration_seconds": 1},
        headers=chaos_headers,
    )
    assert client.get("/orders").status_code == 500

    time.sleep(1.2)

    assert client.get("/orders").status_code == 200
    status = client.get("/chaos", headers=chaos_headers).json()
    assert status["active"] is False
    assert status["mode"] is None


def test_create_order_rejects_unsafe_user_id_characters(client: TestClient) -> None:
    assert client.post("/orders", json=_order_payload(user_id="../metrics")).status_code == 422
