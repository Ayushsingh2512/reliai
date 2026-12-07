"""Demo order service with controllable failure injection (Phase 3 MVP).

Emits structured JSON logs and JSON rolling-window metrics so the later
ingestion and detection phases have realistic signals to consume.
"""

import asyncio
import hmac
import json
import logging
import math
import mmap
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote
from urllib.request import Request as URLRequest
from urllib.request import urlopen

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import REGISTRY, Counter, Gauge, Histogram
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.engine import Result
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.sql.elements import TextClause
from starlette.background import BackgroundTasks

SERVICE_NAME = os.environ.get("SERVICE_NAME", "order-service")
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://reliai:password@postgres:5432/reliai",
)
DEMO_DB_SCHEMA = os.environ.get("DEMO_DB_SCHEMA", "demo")
CHAOS_TOKEN = os.environ.get("CHAOS_TOKEN", "")
LOG_INGEST_URL = os.environ.get("RELIAI_LOG_INGEST_URL", "")
INGEST_API_KEY = os.environ.get("INGEST_API_KEY", "")
METRICS_WINDOW_SECONDS = max(1, int(os.environ.get("METRICS_WINDOW_SECONDS", "60")))
LOG_BUFFER_SIZE = max(1, int(os.environ.get("LOG_BUFFER_SIZE", "1000")))
DB_POOL_SIZE = 5
DB_POOL_OVERFLOW = 10
DB_POOL_CAPACITY = DB_POOL_SIZE + DB_POOL_OVERFLOW
DB_POOL_TIMEOUT_SECONDS = float(os.environ.get("DB_POOL_TIMEOUT_SECONDS", "30"))
MEMORY_PRESSURE_BYTES = 480 * 1024 * 1024
MEMORY_HEADROOM_BYTES = 96 * 1024 * 1024

if not re.fullmatch(r"[a-z_][a-z0-9_]*", DEMO_DB_SCHEMA):
    raise RuntimeError(f"Invalid DEMO_DB_SCHEMA: {DEMO_DB_SCHEMA!r}")

ORDERS_TABLE = f'"{DEMO_DB_SCHEMA}".orders'
# Control and read-only collection endpoints stay reachable during chaos and
# are not themselves recorded as traffic (which would pollute metrics/logs).
CHAOS_EXEMPT_PATHS = frozenset({"/chaos", "/metrics", "/logs", "/prometheus", "/ready"})

logger = logging.getLogger("order-service")


class JsonFormatter(logging.Formatter):
    """One JSON object per log line, with the fields Phase 4 will parse."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "service": SERVICE_NAME,
            "level": record.levelname,
            "request_id": getattr(record, "request_id", None),
            "path": getattr(record, "path", None),
            "status": getattr(record, "status", None),
            "duration_ms": getattr(record, "duration_ms", None),
            "error": getattr(record, "error", None),
            "message": record.getMessage(),
        }
        return json.dumps(payload, default=str)


_log_buffer: deque[dict[str, Any]] = deque(maxlen=LOG_BUFFER_SIZE)
_log_lock = threading.Lock()
_log_sequence = 0


class RingBufferHandler(logging.Handler):
    """Keep the most recent JSON log entries for the read-only /logs endpoint."""

    def __init__(self, buffer: deque[dict[str, Any]], formatter: logging.Formatter) -> None:
        super().__init__()
        self._buffer = buffer
        self._formatter = formatter

    def emit(self, record: logging.LogRecord) -> None:
        global _log_sequence
        try:
            entry = json.loads(self._formatter.format(record))
        except Exception:  # noqa: BLE001 - logging must never fail a request
            return
        with _log_lock:
            _log_sequence += 1
            entry["seq"] = _log_sequence
            self._buffer.append(entry)


def _configure_logging() -> None:
    formatter = JsonFormatter()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.addHandler(RingBufferHandler(_log_buffer, formatter))
    root.setLevel(logging.INFO)
    # Route uvicorn's own logs through the JSON formatter and drop access logs,
    # so every line on stdout is machine-parseable.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True


def _ensure_log_pipeline() -> None:
    """Re-assert the JSON/ring pipeline if something reconfigured logging.

    Library code that calls ``logging.config.fileConfig`` (Alembic does, when
    migrations run inside the same process) replaces the root handlers, which
    would silently empty the /logs buffer.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(handler, RingBufferHandler) for handler in root.handlers):
        root.addHandler(RingBufferHandler(_log_buffer, JsonFormatter()))


_configure_logging()


@dataclass
class ChaosState:
    mode: str
    latency_ms: int
    duration_seconds: int
    expires_at: float
    expires_at_wall: datetime


class ChaosController:
    """In-memory, self-expiring failure injection state."""

    def __init__(self) -> None:
        self._state: ChaosState | None = None

    def activate(self, mode: str, duration_seconds: int, latency_ms: int) -> ChaosState:
        now = time.monotonic()
        self._state = ChaosState(
            mode=mode,
            latency_ms=latency_ms,
            duration_seconds=duration_seconds,
            expires_at=now + duration_seconds,
            expires_at_wall=datetime.now(UTC) + timedelta(seconds=duration_seconds),
        )
        return self._state

    def active(self) -> ChaosState | None:
        state = self._state
        if state is not None and time.monotonic() >= state.expires_at:
            self._state = None
            return None
        return state

    def clear(self) -> None:
        self._state = None


chaos = ChaosController()


def _percentile(sorted_values: list[float], percentile: int) -> float:
    if not sorted_values:
        return 0.0
    rank = max(0, math.ceil(percentile / 100 * len(sorted_values)) - 1)
    return round(sorted_values[rank], 2)


class RollingMetrics:
    """Rolling-window request counters and latency percentiles."""

    def __init__(self, window_seconds: int) -> None:
        self.window_seconds = window_seconds
        self._samples: deque[tuple[float, float, bool]] = deque(maxlen=10000)
        self._last_slow_wall_ts: float | None = None

    def record(self, duration_ms: float, is_error: bool) -> None:
        now = time.monotonic()
        self._samples.append((now, duration_ms, is_error))
        if duration_ms > 500:
            self._last_slow_wall_ts = time.time()
        self._prune(now)

    def reset(self) -> None:
        self._samples.clear()
        self._last_slow_wall_ts = None

    def last_slow_request(self) -> float | None:
        self._prune(time.monotonic())
        return next((timestamp for timestamp, duration, _ in reversed(self._samples) if duration > 500), None)

    def last_slow_request_ts(self) -> float | None:
        if self.last_slow_request() is None:
            return None
        return self._last_slow_wall_ts

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def snapshot(self) -> dict[str, Any]:
        self._prune(time.monotonic())
        durations = sorted(sample[1] for sample in self._samples)
        request_count = len(durations)
        error_count = sum(1 for sample in self._samples if sample[2])
        return {
            "timestamp": datetime.now(UTC).isoformat(),
            "window_seconds": self.window_seconds,
            "request_count": request_count,
            "error_count": error_count,
            "error_rate": round(error_count / request_count, 4) if request_count else 0.0,
            "p50_ms": _percentile(durations, 50),
            "p95_ms": _percentile(durations, 95),
            "p99_ms": _percentile(durations, 99),
        }


metrics = RollingMetrics(METRICS_WINDOW_SECONDS)
db_metrics = RollingMetrics(METRICS_WINDOW_SECONDS)
redis_metrics = RollingMetrics(METRICS_WINDOW_SECONDS)
user_dependency_metrics = RollingMetrics(METRICS_WINDOW_SECONDS)
user_service_url = os.environ.get("USER_SERVICE_URL")
redis_operations = Counter("redis_operations", "Order snapshot cache operations", ["outcome"])
cache_url = os.environ.get("ORDER_CACHE_URL")
order_cache = Redis.from_url(cache_url, socket_timeout=1, socket_connect_timeout=1,
                             retry_on_timeout=False) if cache_url else None
db_query_duration = Histogram("db_query_duration_seconds", "Order-service SQL execution latency")

engine = create_async_engine(
    DATABASE_URL, echo=False, pool_pre_ping=True, pool_size=DB_POOL_SIZE,
    max_overflow=DB_POOL_OVERFLOW, pool_timeout=DB_POOL_TIMEOUT_SECONDS,
)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

chaos_lock = asyncio.Lock()
held_connections: AsyncExitStack | None = None
held_memory: mmap.mmap | None = None
resource_expiry: asyncio.Task[None] | None = None


def available_db_connections() -> int:
    return max(0, DB_POOL_CAPACITY - engine.pool.checkedout())


Gauge(
    "db_connection_pool_available", "Available connection slots in the order-service PostgreSQL pool"
).set_function(available_db_connections)


async def clear_chaos_state() -> None:
    global held_connections, held_memory, resource_expiry
    expiry, resource_expiry = resource_expiry, None
    if expiry is not None and expiry is not asyncio.current_task():
        expiry.cancel()
    connections, held_connections = held_connections, None
    if connections is not None:
        await connections.aclose()
    memory, held_memory = held_memory, None
    if memory is not None:
        memory.close()
        metrics.reset()
    chaos.clear()


async def expire_resource_fault(duration_seconds: int) -> None:
    await asyncio.sleep(duration_seconds)
    async with chaos_lock:
        await clear_chaos_state()


async def saturate_pool(duration_seconds: int) -> None:
    global held_connections, resource_expiry
    slots = available_db_connections()
    async with AsyncExitStack() as connections:
        for _ in range(slots):
            await connections.enter_async_context(engine.connect())
        held_connections = connections.pop_all()
    resource_expiry = asyncio.create_task(expire_resource_fault(duration_seconds))


def allocate_pressure_memory() -> mmap.mmap:
    try:
        limit = int(Path("/sys/fs/cgroup/memory.max").read_text())
        usage = int(Path("/sys/fs/cgroup/memory.current").read_text())
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="A finite container memory limit is required") from exc
    if limit - usage < MEMORY_PRESSURE_BYTES + MEMORY_HEADROOM_BYTES:
        raise HTTPException(status_code=409, detail="Insufficient container memory for the bounded fault")
    reserved = mmap.mmap(-1, MEMORY_PRESSURE_BYTES)
    try:
        for offset in range(0, MEMORY_PRESSURE_BYTES, mmap.PAGESIZE):
            reserved[offset] = 1
    except BaseException:
        reserved.close()
        raise
    return reserved


class InjectedDatabaseError(RuntimeError):
    """Raised when db_error chaos mode is active."""


def _check_db_chaos() -> None:
    state = chaos.active()
    if state is not None and state.mode == "db_error":
        raise InjectedDatabaseError("db_error chaos mode is active")


async def timed_query(
    session: AsyncSession, statement: TextClause, params: dict[str, Any] | None = None,
) -> Result[Any]:
    started = time.perf_counter()
    failed = True
    try:
        result = await session.execute(statement, params)
        failed = False
        return result
    finally:
        duration = time.perf_counter() - started
        db_metrics.record(duration * 1000, failed)
        db_query_duration.observe(duration)


async def order_query(
    session: AsyncSession, statement: TextClause, params: dict[str, Any] | None = None,
) -> Result[Any]:
    await session.connection()
    state = chaos.active()
    if state is not None and state.mode == "db_query_latency":
        await timed_query(session, text("SELECT pg_sleep(:seconds)"), {"seconds": state.latency_ms / 1000})
    return await timed_query(session, statement, params)


async def init_db() -> None:
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{DEMO_DB_SCHEMA}"'))
        await connection.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {ORDERS_TABLE} (
                    id VARCHAR(50) PRIMARY KEY,
                    user_id VARCHAR(50) NOT NULL,
                    item VARCHAR(255) NOT NULL,
                    amount NUMERIC(10, 2) NOT NULL,
                    status VARCHAR(50) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        existing = (
            await connection.execute(text(f"SELECT count(*) FROM {ORDERS_TABLE}"))
        ).scalar_one()
        if existing == 0:
            await connection.execute(
                text(
                    f"""
                    INSERT INTO {ORDERS_TABLE} (id, user_id, item, amount, status) VALUES
                        ('A100', '1', 'Laptop', 999.99, 'shipped'),
                        ('A101', '1', 'Mouse', 49.99, 'processing'),
                        ('B200', '2', 'Keyboard', 89.99, 'delivered')
                    """
                )
            )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    _ensure_log_pipeline()
    try:
        await init_db()
        logger.info("database initialized")
    except Exception as exc:  # noqa: BLE001 - service must still start for liveness
        logger.error("database initialization failed: %s", exc)
    async with httpx.AsyncClient(timeout=3) as client:
        app.state.user_client = client
        try:
            yield
        finally:
            async with chaos_lock:
                await clear_chaos_state()
            if order_cache is not None:
                await order_cache.aclose()
            await engine.dispose()


app = FastAPI(title="Demo Order Service", lifespan=lifespan)


_TRACEPARENT_RE = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")


def _extract_trace_id(traceparent: str | None) -> str | None:
    if not traceparent:
        return None
    match = _TRACEPARENT_RE.fullmatch(traceparent.strip().lower())
    return match.group(1) if match else None


def _forward_log_entry(
    level: str, message: str, request_id: str, trace_id: str | None = None,
) -> None:
    if not (LOG_INGEST_URL and INGEST_API_KEY):
        return
    entry: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": level,
        "message": message[:4000],
        "request_id": request_id[:100],
    }
    if trace_id is not None:
        entry["trace_id"] = trace_id
    req = URLRequest(
        LOG_INGEST_URL,
        headers={"Content-Type": "application/json", "X-API-Key": INGEST_API_KEY},
        data=json.dumps({"service": SERVICE_NAME, "entries": [entry]}).encode(),
    )
    try:
        with urlopen(req, timeout=2):
            pass
    except OSError as exc:
        logger.debug("ReliAI log ingestion unavailable: %s", type(exc).__name__)


@app.middleware("http")
async def observability_middleware(request: Request, call_next: Any) -> Response:
    path = request.url.path
    if path in CHAOS_EXEMPT_PATHS:
        response: Response = await call_next(request)
        return response

    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    traceparent = request.headers.get("traceparent")
    trace_id = _extract_trace_id(traceparent)
    request.state.traceparent = traceparent if trace_id else None
    request.state.trace_id = trace_id
    started = time.perf_counter()
    state = chaos.active()
    error: str | None = None

    if state is not None and state.mode == "crash":
        status_code = 500
        error = "injected crash"
        response: Response = JSONResponse(
            {"detail": "Service unavailable (chaos: crash)"}, status_code=500
        )
    else:
        if state is not None and state.mode in {"latency", "memory_pressure"}:
            await asyncio.sleep(state.latency_ms / 1000)
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - never leak a stack trace to clients
            status_code = 500
            error = f"{type(exc).__name__}: {exc}"
            response = JSONResponse({"detail": "Internal server error"}, status_code=500)
        else:
            status_code = response.status_code
            if status_code >= 500:
                if state is not None and state.mode in {"db_error", "pool_saturation"}:
                    error = f"injected {state.mode}"
                else:
                    error = f"status {status_code}"

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    if state is None or state.mode != "memory_pressure" or chaos.active() is state:
        metrics.record(duration_ms, status_code >= 500)
    if status_code >= 500:
        level = logging.ERROR
    elif status_code >= 400:
        level = logging.WARNING
    else:
        level = logging.INFO
    level_name = logging.getLevelName(level)
    logger.log(
        level,
        "http_request",
        extra={
            "request_id": request_id,
            "path": path,
            "status": status_code,
            "duration_ms": duration_ms,
            "error": error,
        },
    )
    response.headers["X-Request-ID"] = request_id
    if LOG_INGEST_URL and INGEST_API_KEY and path != "/health":
        summary = f"{request.method} {path} returned HTTP {status_code}"
        if error:
            summary = f"{summary}: {error}"
        tasks = BackgroundTasks([response.background] if response.background is not None else None)
        tasks.add_task(_forward_log_entry, level_name, summary, request_id, trace_id)
        response.background = tasks
    return response


Instrumentator(excluded_handlers=list(CHAOS_EXEMPT_PATHS)).instrument(app).expose(
    app, endpoint="/prometheus",
)


class OrderCreate(BaseModel):
    user_id: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9_-]{1,50}$")
    item: str = Field(min_length=1, max_length=255)
    amount: float = Field(gt=0, le=1_000_000)


ChaosMode = Literal["crash", "latency", "db_error", "pool_saturation", "db_query_latency", "memory_pressure"]


class ChaosRequest(BaseModel):
    mode: ChaosMode
    duration_seconds: int = Field(default=60, ge=1, le=3600)
    latency_ms: int = Field(default=3000, ge=0, le=10000)


def require_chaos_token(
    x_chaos_token: Annotated[str | None, Header(alias="X-Chaos-Token")] = None,
) -> None:
    if not CHAOS_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Chaos control disabled: CHAOS_TOKEN is not configured",
        )
    if x_chaos_token is None or not hmac.compare_digest(x_chaos_token, CHAOS_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid or missing chaos token")


def _chaos_payload(state: ChaosState | None) -> dict[str, Any]:
    if state is None:
        return {"active": False, "mode": None, "remaining_seconds": 0}
    remaining = max(0.0, state.expires_at - time.monotonic())
    return {
        "active": remaining > 0,
        "mode": state.mode,
        "latency_ms": state.latency_ms,
        "duration_seconds": state.duration_seconds,
        "remaining_seconds": round(remaining, 2),
        "expires_at": state.expires_at_wall.isoformat(),
    }


def _order_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "item": row["item"],
        "amount": float(row["amount"]),
        "status": row["status"],
        "created_at": row["created_at"].isoformat(),
    }


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/ready")
async def readiness() -> dict[str, str]:
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f"SELECT 1 FROM {ORDERS_TABLE} LIMIT 1"))
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("order database readiness failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Order database unavailable") from exc
    return {"status": "ready"}


@app.get("/metrics")
async def get_metrics() -> dict[str, Any]:
    payload = metrics.snapshot()
    payload["service"] = SERVICE_NAME
    payload["db_connection_pool_available"] = available_db_connections()
    payload["db_query_p99_ms"] = db_metrics.snapshot()["p99_ms"]
    payload["last_slow_request_monotonic"] = metrics.last_slow_request()
    payload["last_slow_request_ts"] = metrics.last_slow_request_ts()
    resident_bytes = REGISTRY.get_sample_value("process_resident_memory_bytes")
    if resident_bytes is not None:
        payload["process_resident_memory_bytes"] = int(resident_bytes)
    if order_cache is not None:
        cache_metrics = redis_metrics.snapshot()
        if cache_metrics["request_count"]:
            payload["redis_operations_error_rate"] = cache_metrics["error_rate"]
    upstream = user_dependency_metrics.snapshot()
    if upstream["request_count"]:
        payload["user_dependency_error_rate"] = upstream["error_rate"]
    return payload


@app.get("/logs")
async def get_logs(
    _token: Annotated[None, Depends(require_chaos_token)],
    since: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """Return buffered log entries with ``seq > since`` (read-only, token-gated).

    ``seq`` restarts with the process, so the response also reports ``tail``
    (the newest sequence held). A reader whose cursor is beyond ``tail`` knows
    the service restarted and must re-read from zero.
    """
    with _log_lock:
        entries = [entry for entry in _log_buffer if entry["seq"] > since][:limit]
        tail = _log_buffer[-1]["seq"] if _log_buffer else 0
    next_since = entries[-1]["seq"] if entries else since
    return {
        "entries": entries,
        "count": len(entries),
        "next_since": next_since,
        "tail": tail,
    }


@app.post("/orders", status_code=201)
async def create_order(order: OrderCreate) -> dict[str, Any]:
    order_id = f"ord_{uuid.uuid4().hex[:12]}"
    try:
        _check_db_chaos()
        async with AsyncSessionLocal() as session:
            row = (
                await order_query(
                    session,
                    text(
                        f"""
                        INSERT INTO {ORDERS_TABLE} (id, user_id, item, amount, status)
                        VALUES (:id, :user_id, :item, :amount, 'created')
                        RETURNING id, user_id, item, amount, status, created_at
                        """
                    ),
                    {
                        "id": order_id,
                        "user_id": order.user_id,
                        "item": order.item,
                        "amount": order.amount,
                    },
                )
            ).mappings().one()
            await session.commit()
    except InjectedDatabaseError:
        raise HTTPException(status_code=503, detail="Database unavailable (chaos: db_error)")
    except (SQLAlchemyError, OSError, TimeoutError):
        raise HTTPException(status_code=503, detail="Database unavailable")
    return _order_payload(row)


@app.get("/orders")
async def list_orders(
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    try:
        _check_db_chaos()
        async with AsyncSessionLocal() as session:
            rows = (
                await order_query(
                    session,
                    text(
                        f"""
                        SELECT id, user_id, item, amount, status, created_at
                        FROM {ORDERS_TABLE}
                        ORDER BY created_at DESC, id
                        LIMIT :limit OFFSET :offset
                        """
                    ),
                    {"limit": limit, "offset": offset},
                )
            ).mappings().all()
    except InjectedDatabaseError:
        raise HTTPException(status_code=503, detail="Database unavailable (chaos: db_error)")
    except (SQLAlchemyError, OSError, TimeoutError):
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"orders": [_order_payload(row) for row in rows], "count": len(rows)}


@app.get("/orders/{order_id}")
async def get_order(order_id: str, request: Request, include_user: bool = False) -> dict[str, Any]:
    try:
        _check_db_chaos()
        async with AsyncSessionLocal() as session:
            row = (
                await order_query(
                    session,
                    text(
                        f"""
                        SELECT id, user_id, item, amount, status, created_at
                        FROM {ORDERS_TABLE}
                        WHERE id = :order_id
                        """
                    ),
                    {"order_id": order_id},
                )
            ).mappings().fetchone()
    except InjectedDatabaseError:
        raise HTTPException(status_code=503, detail="Database unavailable (chaos: db_error)")
    except (SQLAlchemyError, OSError, TimeoutError):
        raise HTTPException(status_code=503, detail="Database unavailable")
    if row is None:
        raise HTTPException(status_code=404, detail="Order not found")
    payload = _order_payload(row)
    if order_cache is not None:
        started = time.perf_counter()
        try:
            await order_cache.set(f"demo:order:{order_id}", json.dumps(payload), ex=60)
        except RedisError as exc:
            redis_metrics.record((time.perf_counter() - started) * 1000, True)
            redis_operations.labels(outcome="error").inc()
            raise HTTPException(status_code=503, detail="Order snapshot cache unavailable") from exc
        redis_metrics.record((time.perf_counter() - started) * 1000, False)
        redis_operations.labels(outcome="success").inc()
    if include_user:
        if not user_service_url:
            raise HTTPException(status_code=503, detail="User service URL is unavailable")
        started = time.perf_counter()
        target_user_id = quote(str(payload["user_id"]), safe="")
        try:
            traceparent = getattr(request.state, "traceparent", None)
            headers = {"traceparent": traceparent} if isinstance(traceparent, str) else None
            upstream = (
                await request.app.state.user_client.get(
                    f"{user_service_url}/users/{target_user_id}",
                    headers=headers,
                )
                if headers
                else await request.app.state.user_client.get(
                    f"{user_service_url}/users/{target_user_id}"
                )
            )
            upstream.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise HTTPException(
                    status_code=exc.response.status_code,
                    detail="Order user lookup failed",
                ) from exc
            user_dependency_metrics.record((time.perf_counter() - started) * 1000, True)
            raise HTTPException(status_code=503, detail="Order user dependency unavailable") from exc
        except httpx.HTTPError as exc:
            user_dependency_metrics.record((time.perf_counter() - started) * 1000, True)
            raise HTTPException(status_code=503, detail="Order user dependency unavailable") from exc
        user_dependency_metrics.record((time.perf_counter() - started) * 1000, False)
        payload["user"] = upstream.json()
    return payload


@app.post("/chaos")
async def set_chaos(
    payload: ChaosRequest,
    _token: Annotated[None, Depends(require_chaos_token)],
) -> dict[str, Any]:
    global held_memory, resource_expiry
    async with chaos_lock:
        await clear_chaos_state()
        if payload.mode == "pool_saturation":
            try:
                await saturate_pool(payload.duration_seconds)
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                raise HTTPException(status_code=503, detail="Could not reserve the demo database pool") from exc
        if payload.mode == "memory_pressure":
            held_memory = await asyncio.to_thread(allocate_pressure_memory)
            resource_expiry = asyncio.create_task(expire_resource_fault(payload.duration_seconds))
        state = chaos.activate(payload.mode, payload.duration_seconds, payload.latency_ms)
    logger.warning(
        "chaos activated",
        extra={"error": f"mode={payload.mode} duration={payload.duration_seconds}s"},
    )
    return _chaos_payload(state)


@app.get("/chaos")
async def get_chaos(_token: Annotated[None, Depends(require_chaos_token)]) -> dict[str, Any]:
    return _chaos_payload(chaos.active())


@app.delete("/chaos")
async def clear_chaos(
    _token: Annotated[None, Depends(require_chaos_token)],
) -> dict[str, Any]:
    async with chaos_lock:
        await clear_chaos_state()
    logger.warning("chaos cleared")
    return _chaos_payload(None)
