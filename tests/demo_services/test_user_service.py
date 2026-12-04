import importlib.util
import os
import sys

from fastapi.testclient import TestClient


def load_app(module_name: str, path: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module

user_service_main = load_app("user_service_main", os.path.abspath(os.path.join(os.path.dirname(__file__), "../../demo-services/user-service/main.py")))
app = user_service_main.app

def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "user-service"}

def test_valid_user() -> None:
    with TestClient(app) as client:
        response = client.get("/users/1")
        assert response.status_code == 200
        assert response.json() == {"user_id": "1", "name": "Alice", "status": "active"}

def test_missing_user() -> None:
    with TestClient(app) as client:
        response = client.get("/users/999")
        assert response.status_code == 404
        assert response.json() == {"detail": "User not found"}


def test_postgresql_query_latency_and_recovery(monkeypatch) -> None:
    monkeypatch.setenv("USER_DATABASE_URL", os.environ["DATABASE_URL"].replace("postgresql+asyncpg:", "postgresql:", 1))
    headers = {"X-Chaos-Token": os.environ["CHAOS_TOKEN"]}
    fault = {"mode": "db_query_latency", "latency_ms": 1100, "duration_seconds": 30}
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        assert client.post("/chaos", json=fault).status_code == 403
        assert client.get("/users/1").json()["name"] == "Alice"
        assert 0 < client.get("/signals", headers=headers).json()["db_query_p99_ms"] < 1000
        assert client.post("/chaos", headers=headers, json=fault).status_code == 200
        try:
            assert client.get("/users/1").status_code == 200
            reading = client.get("/signals", headers=headers).json()
            assert reading["request_count"] == 1
            assert reading["p99_ms"] >= reading["db_query_p99_ms"] >= 1100
        finally:
            assert client.delete("/chaos", headers=headers).status_code == 200
        assert client.get("/users/1").status_code == 200
        assert 0 < client.get("/signals", headers=headers).json()["db_query_p99_ms"] < 1000


def test_lookup_failure_keeps_service_healthy(monkeypatch) -> None:
    monkeypatch.setenv("USER_DATABASE_URL", os.environ["DATABASE_URL"].replace("postgresql+asyncpg:", "postgresql:", 1))
    headers = {"X-Chaos-Token": os.environ["CHAOS_TOKEN"]}
    with TestClient(app) as client:
        assert client.post("/chaos", headers=headers, json={
            "mode": "lookup_failure", "duration_seconds": 30,
        }).status_code == 200
        try:
            assert client.get("/health").status_code == 200
            assert client.get("/users/1").status_code == 503
            assert client.get("/signals", headers=headers).json()["error_rate"] == 1
        finally:
            assert client.delete("/chaos", headers=headers).status_code == 200
        assert client.get("/users/1").status_code == 200
