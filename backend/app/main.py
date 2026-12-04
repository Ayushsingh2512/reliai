import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator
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
from app.database import get_db

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Run the Phase 4 collector in-process; it never takes the API down."""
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


app = FastAPI(title="ReliAI API", lifespan=lifespan)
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
