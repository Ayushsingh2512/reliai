import hmac
import logging
import math
import os
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from time import monotonic, perf_counter
from typing import Annotated, Literal

import asyncpg
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request
from pydantic import BaseModel, Field
from shared.observability import setup_observability

SERVICE_NAME = os.environ.get("SERVICE_NAME", "user-service")
MOCK_USERS = {
    "1": {"name": "Alice", "status": "active"},
    "2": {"name": "Bob", "status": "active"},
    "3": {"name": "Charlie", "status": "suspended"},
}
WINDOW_SECONDS = 60
logger = logging.getLogger("user-service")


class UserFault(BaseModel):
    mode: Literal["db_query_latency", "lookup_failure"]
    duration_seconds: int = Field(default=60, ge=1, le=3600)
    latency_ms: int = Field(default=3000, ge=1, le=10000)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    database_url = os.environ.get("USER_DATABASE_URL")
    pool = await asyncpg.create_pool(database_url, min_size=1, max_size=15) if database_url else None
    app.state.pool = pool
    try:
        if pool is not None:
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute("CREATE SCHEMA IF NOT EXISTS demo_users")
                await conn.execute(
                    "CREATE TABLE IF NOT EXISTS demo_users.users "
                    "(id text PRIMARY KEY, name text NOT NULL, status text NOT NULL)"
                )
                await conn.executemany(
                    "INSERT INTO demo_users.users VALUES ($1, $2, $3) ON CONFLICT (id) DO NOTHING",
                    [(key, user["name"], user["status"]) for key, user in MOCK_USERS.items()],
                )
        yield
    finally:
        if pool is not None:
            await pool.close()


app = FastAPI(title="Demo User Service", lifespan=lifespan)
setup_observability(app, SERVICE_NAME)
samples: deque[tuple[float, float, float, bool]] = deque(maxlen=10000)
fault: tuple[float, UserFault] | None = None


def require_chaos_token(x_chaos_token: Annotated[str, Header()] = "") -> None:
    token = os.environ.get("CHAOS_TOKEN", "")
    if not token:
        raise HTTPException(status_code=503, detail="Chaos control disabled")
    if not hmac.compare_digest(x_chaos_token.encode(), token.encode()):
        raise HTTPException(status_code=403, detail="Invalid chaos token")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    pool = getattr(request.app.state, "pool", None)
    if pool is not None:
        try:
            await pool.fetchval("SELECT 1", timeout=2)
        except (asyncpg.PostgresError, OSError, TimeoutError) as exc:
            raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ready", "service": SERVICE_NAME}


@app.post("/chaos", dependencies=[Depends(require_chaos_token)])
async def set_chaos(payload: UserFault, request: Request) -> dict[str, str | int]:
    global fault
    if getattr(request.app.state, "pool", None) is None:
        raise HTTPException(status_code=409, detail="PostgreSQL-backed user service is required for faults")
    fault = monotonic() + payload.duration_seconds, payload
    samples.clear()
    return {
        "mode": payload.mode,
        "duration_seconds": payload.duration_seconds,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=payload.duration_seconds)).isoformat(),
    }


@app.delete("/chaos", dependencies=[Depends(require_chaos_token)])
async def clear_chaos() -> dict[str, str]:
    global fault
    if fault is not None:
        fault = None
        samples.clear()
    return {"status": "cleared"}


def percentile(values: list[float], quantile: float) -> float:
    return round(sorted(values)[math.ceil(len(values) * quantile) - 1], 2) if values else 0


def active_fault_state() -> tuple[float, UserFault] | None:
    global fault
    if fault is not None and monotonic() >= fault[0]:
        fault = None
        samples.clear()
    return fault


@app.get("/signals", dependencies=[Depends(require_chaos_token)])
async def signals() -> dict[str, int | float]:
    active_fault_state()
    now = monotonic()
    while samples and samples[0][0] <= now - WINDOW_SECONDS:
        samples.popleft()
    requests = [sample[1] for sample in samples]
    errors = sum(sample[3] for sample in samples)
    return {
        "window_seconds": WINDOW_SECONDS,
        "request_count": len(requests),
        "error_count": errors,
        "error_rate": errors / len(requests) if requests else 0,
        "p50_ms": percentile(requests, 0.50),
        "p95_ms": percentile(requests, 0.95),
        "p99_ms": percentile(requests, 0.99),
        "db_query_p99_ms": percentile([sample[2] for sample in samples], 0.99),
    }


@app.get("/users/{user_id}")
async def get_user(
    user_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,50}$")],
    request: Request,
) -> dict[str, str]:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        user = MOCK_USERS.get(user_id)
    else:
        started = perf_counter()
        query_ms = 0.0
        failed = False
        active_fault = active_fault_state()
        try:
            if active_fault is not None and active_fault[1].mode == "lookup_failure":
                failed = True
                raise HTTPException(status_code=503, detail="User lookup unavailable")
            async with pool.acquire(timeout=12) as conn:
                query_started = perf_counter()
                if active_fault is not None:
                    await conn.execute("SELECT pg_sleep($1)", active_fault[1].latency_ms / 1000)
                user = await conn.fetchrow(
                    "SELECT name, status FROM demo_users.users WHERE id = $1", user_id, timeout=12
                )
                query_ms = (perf_counter() - query_started) * 1000
        except (asyncpg.PostgresError, OSError, TimeoutError) as exc:
            failed = True
            logger.warning("User lookup database call failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Database unavailable") from exc
        finally:
            if active_fault is active_fault_state():
                samples.append((monotonic(), (perf_counter() - started) * 1000, query_ms, failed))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"user_id": user_id, "name": user["name"], "status": user["status"]}
