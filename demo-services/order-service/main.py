"""Demo order service with controllable failure injection (Phase 3 MVP).

Emits structured JSON logs and JSON rolling-window metrics so the later
ingestion and detection phases have realistic signals to consume.
"""

import asyncio
import hmac
import json
import logging
import math
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

SERVICE_NAME = os.environ.get("SERVICE_NAME", "order-service")
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://reliai:password@postgres:5432/reliai",
)
DEMO_DB_SCHEMA = os.environ.get("DEMO_DB_SCHEMA", "demo")
CHAOS_TOKEN = os.environ.get("CHAOS_TOKEN", "")
METRICS_WINDOW_SECONDS = max(1, int(os.environ.get("METRICS_WINDOW_SECONDS", "60")))
LOG_BUFFER_SIZE = max(1, int(os.environ.get("LOG_BUFFER_SIZE", "1000")))

if not re.fullmatch(r"[a-z_][a-z0-9_]*", DEMO_DB_SCHEMA):
    raise RuntimeError(f"Invalid DEMO_DB_SCHEMA: {DEMO_DB_SCHEMA!r}")

ORDERS_TABLE = f'"{DEMO_DB_SCHEMA}".orders'
# Control and read-only collection endpoints stay reachable during chaos and
# are not themselves recorded as traffic (which would pollute metrics/logs).
CHAOS_EXEMPT_PATHS = frozenset({"/chaos", "/metrics", "/logs", "/prometheus"})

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
        self._samples: deque[tuple[float, float, bool]] = deque()

    def record(self, duration_ms: float, is_error: bool) -> None:
        now = time.monotonic()
        self._samples.append((now, duration_ms, is_error))
        self._prune(now)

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
        }


metrics = RollingMetrics(METRICS_WINDOW_SECONDS)

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class InjectedDatabaseError(RuntimeError):
    """Raised when db_error chaos mode is active."""


def _check_db_chaos() -> None:
    state = chaos.active()
    if state is not None and state.mode == "db_error":
        raise InjectedDatabaseError("db_error chaos mode is active")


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
    yield
    await engine.dispose()


app = FastAPI(title="Demo Order Service", lifespan=lifespan)
Instrumentator(excluded_handlers=list(CHAOS_EXEMPT_PATHS)).instrument(app).expose(
    app, endpoint="/prometheus",
)


@app.middleware("http")
async def observability_middleware(request: Request, call_next: Any) -> Response:
    path = request.url.path
    if path in CHAOS_EXEMPT_PATHS:
        response: Response = await call_next(request)
        return response

    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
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
        if state is not None and state.mode == "latency":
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
                if state is not None and state.mode == "db_error":
                    error = "injected db_error"
                else:
                    error = f"status {status_code}"

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    metrics.record(duration_ms, status_code >= 500)
    if status_code >= 500:
        level = logging.ERROR
    elif status_code >= 400:
        level = logging.WARNING
    else:
        level = logging.INFO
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
    return response


class OrderCreate(BaseModel):
    user_id: str = Field(min_length=1, max_length=50)
    item: str = Field(min_length=1, max_length=255)
    amount: float = Field(gt=0, le=1_000_000)


ChaosMode = Literal["crash", "latency", "db_error"]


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


@app.get("/metrics")
async def get_metrics() -> dict[str, Any]:
    payload = metrics.snapshot()
    payload["service"] = SERVICE_NAME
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
                await session.execute(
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
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return _order_payload(row)


@app.get("/orders")
async def list_orders() -> dict[str, Any]:
    try:
        _check_db_chaos()
        async with AsyncSessionLocal() as session:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT id, user_id, item, amount, status, created_at
                        FROM {ORDERS_TABLE}
                        ORDER BY created_at DESC, id
                        """
                    )
                )
            ).mappings().all()
    except InjectedDatabaseError:
        raise HTTPException(status_code=503, detail="Database unavailable (chaos: db_error)")
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"orders": [_order_payload(row) for row in rows], "count": len(rows)}


@app.get("/orders/{order_id}")
async def get_order(order_id: str) -> dict[str, Any]:
    try:
        _check_db_chaos()
        async with AsyncSessionLocal() as session:
            row = (
                await session.execute(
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
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable")
    if row is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return _order_payload(row)


@app.post("/chaos")
async def set_chaos(
    payload: ChaosRequest,
    _token: Annotated[None, Depends(require_chaos_token)],
) -> dict[str, Any]:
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
    chaos.clear()
    logger.warning("chaos cleared")
    return _chaos_payload(None)
