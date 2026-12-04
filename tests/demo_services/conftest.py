import asyncio
import importlib.util
import os
import re
import sys
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import asyncpg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL, make_url

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+asyncpg://reliai:password@localhost:5433/reliai_test"
)
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
TEST_DB_URL = make_url(TEST_DATABASE_URL)
TEST_DB_NAME = TEST_DB_URL.database or ""
DEMO_TEST_SCHEMA = "demo_test"
CHAOS_TEST_TOKEN = "test-chaos-token"

if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", TEST_DB_NAME):
    raise RuntimeError(f"Unsafe test database name: {TEST_DB_NAME!r}")

# Configure the service before importing it: isolated schema, test secrets.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DEMO_DB_SCHEMA"] = DEMO_TEST_SCHEMA
os.environ["CHAOS_TOKEN"] = CHAOS_TEST_TOKEN
os.environ["METRICS_WINDOW_SECONDS"] = "60"
os.environ["DB_POOL_TIMEOUT_SECONDS"] = "1"

SERVICE_MAIN = (
    Path(__file__).resolve().parents[2] / "demo-services" / "order-service" / "main.py"
)


def _plain_dsn(url: URL) -> str:
    return url.render_as_string(hide_password=False).replace(
        "postgresql+asyncpg://", "postgresql://", 1
    )


async def _database_exists() -> bool:
    connection = await asyncpg.connect(_plain_dsn(TEST_DB_URL.set(database="postgres")))
    try:
        return bool(
            await connection.fetchval(
                "SELECT 1 FROM pg_database WHERE datname = $1", TEST_DB_NAME
            )
        )
    finally:
        await connection.close()


async def _create_database() -> None:
    connection = await asyncpg.connect(_plain_dsn(TEST_DB_URL.set(database="postgres")))
    try:
        await connection.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
    finally:
        await connection.close()


async def _drop_schema() -> None:
    connection = await asyncpg.connect(_plain_dsn(TEST_DB_URL))
    try:
        await connection.execute(
            f'DROP SCHEMA IF EXISTS "{DEMO_TEST_SCHEMA}" CASCADE'
        )
    finally:
        await connection.close()


def _ensure_database() -> None:
    if not asyncio.run(_database_exists()):
        asyncio.run(_create_database())


def _load_service() -> ModuleType:
    spec = importlib.util.spec_from_file_location("order_service_main", SERVICE_MAIN)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SERVICE_MAIN}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["order_service_main"] = module
    spec.loader.exec_module(module)
    return module


order_service_main = _load_service()
app = order_service_main.app


@pytest.fixture(scope="session", autouse=True)
def demo_schema() -> Generator[None, None, None]:
    """Provision the test database and start from an empty demo schema."""
    _ensure_database()
    asyncio.run(_drop_schema())
    yield
    asyncio.run(_drop_schema())


@pytest.fixture(autouse=True)
def reset_chaos(demo_schema: None) -> Generator[None, None, None]:
    order_service_main.chaos.clear()
    yield
    order_service_main.chaos.clear()


@pytest.fixture
def client(demo_schema: None) -> Generator[TestClient, None, None]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def chaos_headers() -> dict[str, str]:
    return {"X-Chaos-Token": CHAOS_TEST_TOKEN}


@pytest.fixture
def service_module() -> ModuleType:
    return order_service_main
