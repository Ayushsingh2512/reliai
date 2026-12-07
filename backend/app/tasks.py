"""Celery tasks for the existing collectors and persistent diagnosis workflow."""

import asyncio
from time import monotonic, time
from uuid import UUID

from celery import Celery  # type: ignore[import-untyped]
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import LockError, RedisError
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.core.diagnosis_provider import ProviderMode
from app.core.ingestion.collector import create_collector
from app.core.rca_service import DiagnosisRequest, analyse_incident
from app.database import AsyncSessionLocal, engine

celery_app = Celery("reliai", broker=settings.celery_broker_url, backend=settings.celery_result_backend)
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    result_expires=3600,
    beat_schedule={
        "collect-reliability-signals": {
            "task": "reliai.collect_signals",
            "schedule": settings.collector_interval_seconds,
            "options": {"expires": settings.collector_interval_seconds},
        },
    } if settings.celery_signal_collection else {},
)


class TransientDiagnosisError(Exception):
    pass


async def diagnose(incident_id: UUID, mode: ProviderMode) -> dict[str, object]:
    try:
        async with AsyncSessionLocal() as db:
            try:
                # The existing incident-row lock and unique result protect against redelivery.
                diagnosis = await analyse_incident(incident_id, db, DiagnosisRequest(mode=mode))
            except HTTPException as exc:
                if exc.status_code == 503:
                    raise TransientDiagnosisError(str(exc.detail)) from None
                raise
            return diagnosis.model_dump(mode="json")
    finally:
        await engine.dispose()


async def collect_once(slot: int) -> list[str]:
    collectors = []
    try:
        async with Redis.from_url(settings.celery_broker_url) as redis:
            lock = redis.lock("reliai:collector:running", timeout=95, blocking=False)
            if not await lock.acquire():
                return []
            try:
                slot_retention = max(120, 2 * settings.collector_interval_seconds)
                if not await redis.set(f"reliai:collector:slot:{slot}", "scheduled", nx=True, ex=slot_retention):
                    return []
                collectors.append(create_collector())
                if settings.user_service_url:
                    collectors.append(create_collector(
                        service_name="user-service", base_url=settings.user_service_url,
                        metrics_path="/signals", collect_logs=False,
                    ))
                supports_state = callable(getattr(redis, "get", None))
                if supports_state:
                    for collector in collectors:
                        cursor = await redis.get(f"reliai:collector:cursor:{collector.service_name}")
                        if cursor is not None:
                            try:
                                collector._log_cursor = max(0, int(cursor))
                            except ValueError:
                                pass
                    last_cleanup = await redis.get("reliai:collector:last_cleanup")
                    if last_cleanup is not None:
                        try:
                            delta = max(0.0, time() - float(last_cleanup))
                            for collector in collectors:
                                collector._last_cleanup = max(0.0, monotonic() - delta)
                        except ValueError:
                            pass
                    else:
                        now_mono = monotonic()
                        for collector in collectors:
                            collector._last_cleanup = now_mono
                async with asyncio.timeout(90):
                    statuses = [result.status for result in await asyncio.gather(
                        *(collector.poll_once() for collector in collectors),
                    )]
                if supports_state:
                    for collector in collectors:
                        await redis.set(
                            f"reliai:collector:cursor:{collector.service_name}",
                            str(collector._log_cursor),
                            ex=max(3600, settings.snapshot_retention_hours * 3600),
                        )
                    await redis.set(
                        "reliai:collector:last_cleanup",
                        str(time()),
                        ex=max(3600, settings.snapshot_retention_hours * 3600),
                    )
                return statuses
            finally:
                try:
                    await lock.release()
                except LockError:
                    pass
    finally:
        for collector in collectors:
            await collector.aclose()
        await engine.dispose()


@celery_app.task(name="reliai.collect_signals", autoretry_for=(RedisError,), retry_backoff=True, max_retries=2)  # type: ignore[untyped-decorator]
def collect_signals() -> list[str]:
    if not settings.celery_signal_collection:
        return []
    return asyncio.run(collect_once(int(time()) // settings.collector_interval_seconds))


@celery_app.task(name="reliai.run_diagnosis", autoretry_for=(TransientDiagnosisError, DBAPIError),
                 retry_backoff=True, max_retries=3)  # type: ignore[untyped-decorator]
def run_diagnosis(incident_id: str, mode: str) -> dict[str, object]:
    return asyncio.run(diagnose(UUID(incident_id), ProviderMode(mode)))
