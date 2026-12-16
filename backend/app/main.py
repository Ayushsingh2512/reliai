import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routers import (
    analysis,
    analytics,
    auth,
    demo,
    incidents,
    logs,
    metrics,
    remediation,
    signals,
    study,
    topology,
    traces,
)
from app.config import settings
from app.core.ingestion.collector import create_collector
from app.core.ingestion.log_buffer import open_log_buffer
from app.database import get_db

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Run the Phase 4 collector in-process; it never takes the API down."""
    if settings.environment not in {"development", "test"}:
        if (
            settings.jwt_secret_key == "dev-secret-do-not-use-in-production"
            or len(settings.jwt_secret_key) < 32
        ):
            raise RuntimeError(
                f"Refusing to start with ENVIRONMENT={settings.environment!r} and an insecure JWT_SECRET_KEY"
            )
        if "*" in settings.cors_origins:
            raise RuntimeError(
                f"Refusing to start with ENVIRONMENT={settings.environment!r} and wildcard CORS_ORIGINS"
            )
    stop = asyncio.Event()
    collectors = []
    if settings.signal_collector_enabled and not settings.celery_signal_collection:
        collectors.append(create_collector())
        if settings.user_service_url:
            collectors.append(create_collector(
                service_name="user-service", base_url=settings.user_service_url,
                metrics_path="/signals", collect_logs=False,
            ))
    tasks = [asyncio.create_task(collector.run(stop), name=f"signal-collector-{collector.service_name}")
             for collector in collectors]

    try:
        yield
    finally:
        stop.set()
        for collector, task in zip(collectors, tasks, strict=True):
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            except Exception:  # shutdown must not mask startup errors
                logger.exception("signal collector stopped unexpectedly")
            await collector.aclose()


_dev_docs = settings.environment in {"development", "test"}
app = FastAPI(
    title="ReliAI API",
    lifespan=lifespan,
    docs_url="/docs" if _dev_docs else None,
    redoc_url="/redoc" if _dev_docs else None,
    openapi_url="/openapi.json" if _dev_docs else None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)
if settings.environment != "hosted-app":
    Instrumentator(excluded_handlers=["/metrics"]).instrument(app).expose(app)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(incidents.router, prefix="/api/v1")
app.include_router(signals.router, prefix="/api/v1")
app.include_router(demo.router, prefix="/api/v1")
app.include_router(metrics.router, prefix="/api/v1")
app.include_router(analytics.router, prefix="/api/v1")
app.include_router(analysis.router, prefix="/api/v1")
app.include_router(study.router, prefix="/api/v1")
app.include_router(topology.router, prefix="/api/v1")
app.include_router(remediation.router, prefix="/api/v1")
app.include_router(traces.router)
app.include_router(logs.router)

@app.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "environment": settings.environment}

@app.get("/health/db")
async def health_db_check(db: AsyncSession = Depends(get_db)) -> dict[str, str]:  # noqa: B008
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="Database connection failed")


@app.get("/health/ready")
async def health_ready_check(db: AsyncSession = Depends(get_db)) -> JSONResponse:  # noqa: B008
    checks: dict[str, str] = {"database": "connected", "redis": "disabled"}
    healthy = True
    try:
        await db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        checks["database"] = "unavailable"
        healthy = False

    if settings.redis_url:
        try:
            async with open_log_buffer(settings.redis_url) as cache:
                await cache.ping()
                checks["redis"] = "connected"
        except (RedisError, OSError, TimeoutError):
            checks["redis"] = "unavailable"
            healthy = False

    status_code = 200 if healthy else 503
    return JSONResponse(
        status_code=status_code,
        content={"status": "ok" if healthy else "degraded", **checks},
    )
