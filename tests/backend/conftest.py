import asyncio
import os
import re
import uuid
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+asyncpg://reliai:password@localhost:5433/reliai_test"
)
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)

# app.config reads DATABASE_URL from the environment with priority over .env,
# so this must happen before any app module is imported.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from app.config import settings  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.database import AsyncSessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.user import User, UserRole  # noqa: E402

TEST_DB_URL = make_url(TEST_DATABASE_URL)
TEST_DB_NAME = TEST_DB_URL.database or ""

# Safety rail: the session fixture drops and recreates this database.
if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", TEST_DB_NAME) or not TEST_DB_NAME.endswith(
    "_test"
):
    raise RuntimeError(
        "TEST_DATABASE_URL must name a database ending in '_test' "
        f"(got {TEST_DB_NAME!r}); refusing to touch anything else."
    )

if settings.database_url != TEST_DATABASE_URL:
    raise RuntimeError(
        "Tests refused to run: app settings did not pick up TEST_DATABASE_URL "
        f"({settings.database_url!r} != {TEST_DATABASE_URL!r})."
    )


def _admin_dsn(url: URL) -> str:
    """DSN for the maintenance database, used to drop/create the test database."""
    return url.set(database="postgres").render_as_string(hide_password=False).replace(
        "postgresql+asyncpg://", "postgresql://", 1
    )


async def _reset_test_database() -> None:
    connection = await asyncpg.connect(_admin_dsn(TEST_DB_URL))
    try:
        await connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            TEST_DB_NAME,
        )
        await connection.execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"')
        await connection.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
    finally:
        await connection.close()


def _migrate_test_database() -> None:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")


@pytest.fixture(scope="session", autouse=True)
def _test_database() -> Iterator[None]:
    """Recreate the dedicated test database and build its schema from Alembic."""
    asyncio.run(_reset_test_database())
    _migrate_test_database()
    yield


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _dispose_engine(_test_database: None) -> AsyncGenerator[None, None]:
    """Close pooled connections while the session event loop is still running."""
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test"
    ) as ac:
        yield ac


async def _create_user_with_role(db_session: AsyncSession, role: UserRole) -> User:
    user = User(
        email=f"{role.value}-{uuid.uuid4()}@example.com",
        password_hash=hash_password("TestPassword123!"),
        role=role.value,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest_asyncio.fixture
async def engineer_headers(db_session: AsyncSession) -> AsyncGenerator[dict[str, str], None]:
    user = await _create_user_with_role(db_session, UserRole.ENGINEER)
    token = create_access_token(user_id=str(user.id))
    yield {"Authorization": f"Bearer {token}"}
    await db_session.delete(user)
    await db_session.commit()


@pytest_asyncio.fixture
async def viewer_headers(db_session: AsyncSession) -> AsyncGenerator[dict[str, str], None]:
    user = await _create_user_with_role(db_session, UserRole.VIEWER)
    token = create_access_token(user_id=str(user.id))
    yield {"Authorization": f"Bearer {token}"}
    await db_session.delete(user)
    await db_session.commit()
