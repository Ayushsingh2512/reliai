"""Targeted checks for the public API shape without touching a database."""

import pytest

from app.config import Settings
from app.hosted_demo import SAMPLE_ID, app
from fastapi.testclient import TestClient


def test_only_hosted_demo_uses_system_ca_verification() -> None:
    hosted = Settings(_env_file=None, environment="hosted-demo")
    local = Settings(_env_file=None, environment="development")
    assert hosted.database_connect_args == {"ssl": True}
    assert local.database_connect_args == {}


@pytest.mark.parametrize("suffix", ["?sslmode=require&channel_binding=require", "?ssl=verify-full"])
def test_hosted_demo_accepts_direct_neon_urls(suffix: str) -> None:
    settings = Settings(
        _env_file=None,
        environment="hosted-demo",
        database_url=f"postgresql://demo:test%40value@ep-demo.neon.tech/reliai_viva{suffix}",
    )
    url = settings.database_engine_url
    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "test@value"
    assert not url.query
    assert settings.database_connect_args == {"ssl": True}


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("ep-demo-pooler.neon.tech/reliai_viva", "pooling off"),
        ("ep-demo.neon.tech/neondb", "dedicated reliai_viva database"),
        ("localhost/reliai_viva", "direct Neon host"),
    ],
)
def test_hosted_demo_rejects_other_database_targets(target: str, message: str) -> None:
    settings = Settings(
        _env_file=None, environment="hosted-demo", database_url=f"postgresql://demo@{target}"
    )
    with pytest.raises(RuntimeError, match=message):
        _ = settings.database_engine_url


def test_guest_session_has_viewer_access() -> None:
    # Avoid running the startup seeder. These endpoints require no database.
    client = TestClient(app)
    assert client.get("/api/v1/auth/me").status_code == 401
    session = client.get("/api/v1/auth/guest")
    assert session.headers["cache-control"] == "no-store"
    assert "set-cookie" not in session.headers
    auth = {"Authorization": f"Bearer {session.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=auth).json()["role"] == "viewer"
    assert client.get("/api/v1/incidents").status_code == 401


def test_guest_cannot_publish_or_modify_data() -> None:
    client = TestClient(app)
    token = client.get("/api/v1/auth/guest").json()["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    for method, path in (
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/demo/incidents"),
        ("POST", "/api/v1/incidents"),
        ("PATCH", f"/api/v1/incidents/{SAMPLE_ID}"),
        ("DELETE", f"/api/v1/incidents/{SAMPLE_ID}"),
        ("POST", f"/api/v1/incidents/{SAMPLE_ID}/resolve"),
        ("POST", f"/api/v1/analysis/{SAMPLE_ID}"),
        ("POST", f"/api/v1/analysis/{SAMPLE_ID}/trigger"),
        ("POST", f"/api/v1/remediation/{SAMPLE_ID}/approve"),
        ("POST", "/ingest/v1/logs"),
        ("POST", "/ingest/v1/traces"),
        ("POST", "/chaos"),
        ("GET", "/api/v1/experiments"),
        ("GET", "/metrics"),
    ):
        assert client.request(method, path, headers=auth).status_code in (404, 405), path
