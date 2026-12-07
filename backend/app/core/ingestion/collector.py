"""Phase 4 signal ingestion.

Polls a demo service's JSON ``/metrics`` and read-only ``/logs`` endpoints and
persists the readings as ``MetricSnapshot`` / ``LogSnapshot`` rows. The collector
runs as an asyncio background task in the FastAPI lifespan, so it must never
raise: a down service, a malformed payload or a database hiccup is logged and
retried on the next interval.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any, TypeGuard, cast

import httpx
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.core.detection import (
    DB_LATENCY_EVIDENCE,
    HEALTH_EVIDENCE,
    LAST_SLOW_REQUEST,
    MEMORY_EVIDENCE,
    POOL_EVIDENCE,
    REDIS_EVIDENCE,
    USER_DEPENDENCY_RATE,
    causal_dependency_rate,
    detect_cascade,
    detect_db_latency,
    detect_db_pool_pressure,
    detect_http_5xx,
    detect_latency,
    detect_memory_pressure,
    detect_redis_failure,
    detect_user_unavailable,
    previous_window,
    redis_fault_rate,
)
from app.core.ingestion.metric_scraper import (
    HTTP_WINDOW_SECONDS,
    PrometheusUnavailable,
    scrape_gateway_p99_ms,
    scrape_http_counts,
)
from app.core.study_detection import correlate_study_alerts, persist_threshold_alerts
from app.database import AsyncSessionLocal
from app.models.incident import DetectionMode
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service

logger = logging.getLogger(__name__)

METRIC_NAME = "http_metrics_window"
OK_STATUS = "ok"
ERROR_STATUS = "error"
MISSING_SERVICE_STATUS = "missing_service"

# Levels that are always worth keeping as evidence.
STORED_LEVELS = frozenset({"WARNING", "ERROR", "CRITICAL"})


def _parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp into a naive UTC datetime."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fingerprint(entry: Mapping[str, Any]) -> str:
    """Stable identity for a log line, independent of the buffer sequence.

    The service restarts its ``seq`` counter with the process, so deduplication
    across collector restarts has to be based on the line's own content.
    ``request_id`` is unique per request; the timestamp keeps unrelated lines
    with the same message apart.
    """
    parts = [
        str(entry.get("timestamp") or ""),
        str(entry.get("request_id") or ""),
        str(entry.get("level") or ""),
        str(entry.get("path") or ""),
        str(entry.get("status") or ""),
        str(entry.get("message") or ""),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


@dataclass(slots=True)
class PollResult:
    """Outcome of a single collection cycle."""

    status: str
    metric_id: uuid.UUID | None = None
    stored_logs: int = 0
    duplicate_logs: int = 0
    error: str | None = None


class SignalCollector:
    """Pulls metrics and logs for one service and stores them as snapshots."""

    def __init__(
        self,
        *,
        service_name: str = "order-service",
        base_url: str | None = None,
        metrics_path: str = "/metrics",
        collect_logs: bool = True,
        token: str | None = None,
        interval_seconds: int | None = None,
        log_limit: int | None = None,
        slow_threshold_ms: int | None = None,
        retention_hours: int | None = None,
        retention_sweep_seconds: int | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
        automatic_detection: bool = False,
        detection_mode: DetectionMode = DetectionMode.THRESHOLD_ONLY,
    ) -> None:
        self.service_name = service_name
        self.base_url = (base_url or settings.order_service_url).rstrip("/")
        self._metrics_path = metrics_path
        self._reads_logs = collect_logs
        self.token = settings.chaos_token if token is None else token
        self.interval_seconds = max(
            1, interval_seconds or settings.collector_interval_seconds
        )
        self.log_limit = max(1, log_limit or settings.collector_log_limit)
        self.slow_threshold_ms = (
            settings.slow_request_threshold_ms
            if slow_threshold_ms is None
            else slow_threshold_ms
        )
        self.retention_hours = max(
            1, retention_hours or settings.snapshot_retention_hours
        )
        self.retention_sweep_seconds = max(
            1, retention_sweep_seconds or settings.retention_sweep_seconds
        )
        self._session_factory = session_factory or AsyncSessionLocal
        self._clock = clock
        self._automatic_detection = automatic_detection
        self._detection_mode = detection_mode
        self._formal_study = automatic_detection and settings.formal_detection_study
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(5.0),
            headers={"X-Chaos-Token": self.token} if self.token else {},
        )
        self._log_cursor = 0
        self._last_cleanup = 0.0

    # -- public API -----------------------------------------------------

    async def poll_once(self) -> PollResult:
        """Collect and store one sample. Never raises."""
        try:
            return await self._poll_once()
        except Exception as exc:  # noqa: BLE001 - the collector must never break the app
            logger.warning(
                "collector: poll aborted for %s: %s: %s",
                self.service_name,
                type(exc).__name__,
                exc,
            )
            return PollResult(status=ERROR_STATUS, error=str(exc))

    async def cleanup(self) -> tuple[int, int]:
        """Delete periodic snapshots older than the retention window.

        Rows attached to an incident are evidence and are never removed here.
        Returns ``(deleted_metrics, deleted_logs)``.
        """
        cutoff = self._now() - timedelta(hours=self.retention_hours)
        async with self._session_factory() as session:
            metric_result = await session.execute(
                delete(MetricSnapshot).where(
                    MetricSnapshot.incident_id.is_(None),
                    MetricSnapshot.timestamp < cutoff,
                )
            )
            log_result = await session.execute(
                delete(LogSnapshot).where(
                    LogSnapshot.incident_id.is_(None),
                    LogSnapshot.window_start < cutoff,
                )
            )
            await session.commit()
        metrics = cast(CursorResult[Any], metric_result).rowcount or 0
        logs = cast(CursorResult[Any], log_result).rowcount or 0
        if metrics or logs:
            logger.info("collector: retention removed %s metrics, %s logs", metrics, logs)
        return metrics, logs

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        """Poll until ``stop_event`` is set, keeping a fixed cadence."""
        stop = stop_event or asyncio.Event()
        logger.info(
            "collector: polling %s (%s) every %ss",
            self.base_url,
            self.service_name,
            self.interval_seconds,
        )
        while not stop.is_set():
            started = time.monotonic()
            await self.poll_once()
            delay = max(0.0, self.interval_seconds - (time.monotonic() - started))
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                continue

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # -- internals ------------------------------------------------------

    def _now(self) -> datetime:
        if self._clock is not None:
            return self._clock()
        return datetime.now(UTC).replace(tzinfo=None)

    async def _poll_once(self) -> PollResult:
        service_id = await self._resolve_service_id()
        if service_id is None:
            logger.warning(
                "collector: service %r has no topology row; skipping poll "
                "(run scripts/seed_topology.py)",
                self.service_name,
            )
            return PollResult(status=MISSING_SERVICE_STATUS)

        try:
            payload = await self._fetch_metrics()
            snapshot = self._build_metric_snapshot(service_id, payload)
            if self._formal_study and not await self._health_check(self._client, "/health"):
                snapshot.metric_labels = {**(snapshot.metric_labels or {}), HEALTH_EVIDENCE: 0}
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            return await self._record_failure(service_id, exc)

        async with self._session_factory() as session:
            session.add(snapshot)
            await session.commit()
            await session.refresh(snapshot)

        stored = duplicates = 0
        if self._reads_logs:
            try:
                stored, duplicates = await self._collect_logs(service_id)
            except (httpx.HTTPError, TypeError, ValueError, SQLAlchemyError) as exc:
                logger.warning("collector: log read failed for %s: %s", self.service_name, exc)

        if self._formal_study:
            async with self._session_factory() as session:
                await self._evaluate_study(session, snapshot)
                await session.commit()
        elif self._automatic_detection and self.service_name == "user-service":
            async with self._session_factory() as session:
                dedup_seconds = max(settings.dedup_window_seconds, 2 * self.interval_seconds)
                await detect_db_latency(session, snapshot, dedup_seconds, service_name=self.service_name)
                await session.commit()

        if not self._formal_study and self._automatic_detection and self.service_name == "order-service":
            async with self._session_factory() as session:
                causal_rate = causal_dependency_rate(snapshot)
                if self._detection_mode is DetectionMode.HYBRID_CORRELATION or causal_rate is not None:
                    await self._collect_peer_metrics(session, snapshot.timestamp)
                dedup_seconds = max(settings.dedup_window_seconds, 2 * self.interval_seconds)
                redis_failure = redis_fault_rate(snapshot) is not None
                upstream_failure = causal_rate is not None
                pool_pressure = await detect_db_pool_pressure(session, snapshot, dedup_seconds)
                created_causal = None
                if redis_failure:
                    created_causal = await detect_redis_failure(session, snapshot, dedup_seconds)
                elif upstream_failure:
                    created_causal = await detect_cascade(session, snapshot, dedup_seconds)
                if created_causal is None and pool_pressure is None:
                    await detect_http_5xx(
                        session, snapshot, self.interval_seconds, dedup_seconds, self._detection_mode,
                    )
                if pool_pressure is None:
                    memory_pressure = await detect_memory_pressure(session, snapshot, dedup_seconds)
                    database_latency = await detect_db_latency(session, snapshot, dedup_seconds)
                    if not (redis_failure or upstream_failure or memory_pressure or database_latency):
                        await detect_latency(session, snapshot, self.interval_seconds, dedup_seconds)
                await session.commit()

        await self._maybe_cleanup()

        return PollResult(
            status=OK_STATUS,
            metric_id=snapshot.id,
            stored_logs=stored,
            duplicate_logs=duplicates,
        )

    @staticmethod
    async def _health_check(client: httpx.AsyncClient, path: str) -> bool:
        try:
            return (await client.get(path)).status_code == 200
        except httpx.RequestError:
            return False

    async def _evaluate_study(self, session: AsyncSession, snapshot: MetricSnapshot) -> None:
        readings = [snapshot]
        if self.service_name == "order-service" and settings.gateway_service_url:
            gateway = await session.scalar(select(Service).where(Service.name == "api-gateway"))
            if gateway is not None:
                async with httpx.AsyncClient(timeout=3) as client:
                    healthy = await self._health_check(
                        client, settings.gateway_service_url.rstrip("/") + "/health"
                    )
                async with httpx.AsyncClient(base_url=settings.prometheus_url, timeout=3) as client:
                    try:
                        counts = await scrape_http_counts(client)
                    except PrometheusUnavailable:
                        counts = {}
                    try:
                        p99_ms = await scrape_gateway_p99_ms(client)
                    except PrometheusUnavailable:
                        p99_ms = None
                count, errors = counts.get("api-gateway", (0, 0))
                peer = MetricSnapshot(
                    service_id=gateway.id, metric_name=METRIC_NAME, timestamp=snapshot.timestamp,
                    request_count=count, error_count=errors, error_rate=errors / count if count else None, p99_ms=p99_ms,
                    collection_status=OK_STATUS if healthy else ERROR_STATUS,
                    metric_labels={"collector": "study-peer", "service": gateway.name,
                                   HEALTH_EVIDENCE: int(healthy)},
                )
                session.add(peer)
                await session.flush()
                readings.append(peer)
        if self._detection_mode is DetectionMode.THRESHOLD_ONLY:
            for reading in readings:
                collector = "signal" if reading is snapshot else "study-peer"
                previous = await previous_window(session, reading, self.interval_seconds, collector=collector)
                await persist_threshold_alerts(session, reading, previous)
        elif self.service_name == "order-service":
            await correlate_study_alerts(session, snapshot.timestamp, METRIC_NAME, self.interval_seconds)

    async def _collect_peer_metrics(self, session: AsyncSession, timestamp: datetime) -> None:
        async with httpx.AsyncClient(base_url=settings.prometheus_url, timeout=3) as client:
            try:
                counts = await scrape_http_counts(client)
            except PrometheusUnavailable:
                logger.warning("collector: unable to read peer metrics from Prometheus")
                return
        if not counts:
            return
        services = await session.scalars(select(Service).where(Service.prometheus_job.in_(counts)))
        for service in services:
            if service.prometheus_job is None:
                continue
            requests, errors = counts[service.prometheus_job]
            rate = errors / requests if requests else 0.0
            session.add(MetricSnapshot(
                service_id=service.id, metric_name=METRIC_NAME, timestamp=timestamp,
                value=rate, window_seconds=HTTP_WINDOW_SECONDS, request_count=requests,
                error_count=errors, error_rate=rate, collection_status=OK_STATUS,
                metric_labels={"collector": "prometheus", "service": service.name},
            ))
        await session.flush()

    async def _resolve_service_id(self) -> uuid.UUID | None:
        async with self._session_factory() as session:
            result = await session.execute(
                select(Service.id).where(Service.name == self.service_name)
            )
            return result.scalar_one_or_none()

    async def _fetch_metrics(self) -> dict[str, Any]:
        response = await self._client.get(self._metrics_path)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("metrics payload is not a JSON object")
        return payload

    def _build_metric_snapshot(
        self, service_id: uuid.UUID, payload: Mapping[str, Any]
    ) -> MetricSnapshot:
        def count(key: str) -> int:
            value = payload.get(key)
            if not _is_number(value):
                raise ValueError(f"metrics payload is missing numeric {key!r}")
            return int(value)

        def number(key: str) -> float:
            value = payload.get(key)
            if not _is_number(value) or not isfinite(value):
                raise ValueError(f"metrics payload is missing finite numeric {key!r}")
            return float(value)

        error_rate = number("error_rate")
        p99 = payload.get("p99_ms")
        pool_available = payload.get(POOL_EVIDENCE)
        labels: dict[str, object] = {"collector": "signal", "service": self.service_name}
        if type(pool_available) is int and pool_available >= 0:
            labels[POOL_EVIDENCE] = pool_available
        query_p99 = payload.get(DB_LATENCY_EVIDENCE)
        if _is_number(query_p99) and query_p99 >= 0 and isfinite(query_p99):
            labels[DB_LATENCY_EVIDENCE] = query_p99
        last_slow_request = payload.get(LAST_SLOW_REQUEST)
        if _is_number(last_slow_request) and isfinite(last_slow_request) and last_slow_request >= 0:
            labels[LAST_SLOW_REQUEST] = last_slow_request
        last_slow_ts = payload.get("last_slow_request_ts")
        if _is_number(last_slow_ts) and isfinite(last_slow_ts) and last_slow_ts >= 0:
            labels["last_slow_request_ts"] = last_slow_ts
        redis_rate = payload.get(REDIS_EVIDENCE)
        if _is_number(redis_rate) and 0 <= redis_rate <= 1:
            labels[REDIS_EVIDENCE] = redis_rate
        dependency_rate = payload.get(USER_DEPENDENCY_RATE)
        if _is_number(dependency_rate) and 0 <= dependency_rate <= 1:
            labels[USER_DEPENDENCY_RATE] = dependency_rate
        resident_bytes = payload.get(MEMORY_EVIDENCE)
        if type(resident_bytes) is int and resident_bytes >= 0:
            labels[MEMORY_EVIDENCE] = resident_bytes
        return MetricSnapshot(
            service_id=service_id,
            incident_id=None,
            metric_name=METRIC_NAME,
            metric_labels=labels,
            value=error_rate,
            timestamp=_parse_iso(payload.get("timestamp")) or self._now(),
            window_seconds=count("window_seconds"),
            request_count=count("request_count"),
            error_count=count("error_count"),
            error_rate=error_rate,
            p50_ms=number("p50_ms"),
            p95_ms=number("p95_ms"),
            p99_ms=float(p99) if _is_number(p99) and 0 <= p99 and isfinite(p99) else None,
            collection_status=OK_STATUS,
        )

    async def _record_failure(
        self, service_id: uuid.UUID, exc: Exception
    ) -> PollResult:
        raw_message = f"{type(exc).__name__}: {exc}"
        message = re.sub(r"https?://\S+", "<redacted-url>", raw_message)[:2000]
        health_unavailable = False
        if self._formal_study or (self._automatic_detection and self.service_name == "user-service"):
            try:
                health = await self._client.get("/health")
                health_unavailable = health.status_code != 200 if self._formal_study else health.status_code >= 500
            except httpx.RequestError:
                health_unavailable = True
        snapshot = MetricSnapshot(
            service_id=service_id,
            incident_id=None,
            metric_name=METRIC_NAME,
            metric_labels={"collector": "signal", "service": self.service_name},
            value=None,
            timestamp=self._now(),
            collection_status=ERROR_STATUS,
            error_message=message,
        )
        if health_unavailable:
            snapshot.metric_labels = {**(snapshot.metric_labels or {}), HEALTH_EVIDENCE: 0}
        try:
            async with self._session_factory() as session:
                session.add(snapshot)
                if self._formal_study or health_unavailable:
                    await session.flush()
                    if self._formal_study:
                        await self._evaluate_study(session, snapshot)
                    else:
                        dedup_seconds = max(settings.dedup_window_seconds, 2 * self.interval_seconds)
                        await detect_user_unavailable(session, snapshot, self.interval_seconds, dedup_seconds)
                await session.commit()
                await session.refresh(snapshot)
        except Exception as db_exc:  # noqa: BLE001 - database may be down too
            logger.warning(
                "collector: could not record failed poll: %s: %s",
                type(db_exc).__name__,
                db_exc,
            )
            return PollResult(status=ERROR_STATUS, error=message)

        logger.warning("collector: poll failed for %s: %s", self.service_name, message)
        return PollResult(status=ERROR_STATUS, metric_id=snapshot.id, error=message)

    async def _fetch_log_page(self, since: int) -> dict[str, Any]:
        response = await self._client.get(
            "/logs", params={"since": since, "limit": self.log_limit}
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("logs payload is not a JSON object")
        if not isinstance(payload.get("entries"), list):
            raise TypeError("logs payload has no entries list")
        return payload

    async def _collect_logs(self, service_id: uuid.UUID) -> tuple[int, int]:
        stored = duplicates = 0
        for _ in range(5):
            payload = await self._fetch_log_page(self._log_cursor)

            # The service restarts its sequence counter with the process. If our
            # cursor is beyond the newest entry the service holds, re-read from the
            # start of its buffer instead of waiting forever for seq > cursor.
            tail = payload.get("tail")
            if isinstance(tail, int) and self._log_cursor > tail:
                logger.info(
                    "collector: log cursor %s is past service tail %s; re-reading from 0",
                    self._log_cursor,
                    tail,
                )
                self._log_cursor = 0
                payload = await self._fetch_log_page(0)

            entries = payload["entries"]
            rows = [
                self._log_row(service_id, entry)
                for entry in entries
                if isinstance(entry, dict) and self._should_store(entry)
            ]

            if rows:
                async with self._session_factory() as session:
                    batch_stored = 0
                    for start in range(0, len(rows), 500):
                        batch = rows[start : start + 500]
                        statement = (
                            pg_insert(LogSnapshot)
                            .values(batch)
                            .on_conflict_do_nothing(
                                index_elements=["service_id", "fingerprint"]
                            )
                            .returning(LogSnapshot.id)
                        )
                        result = await session.execute(statement)
                        batch_stored += len(result.scalars().all())
                    await session.commit()
                stored += batch_stored
                duplicates += len(rows) - batch_stored

            prev_cursor = self._log_cursor
            next_since = payload.get("next_since")
            if isinstance(next_since, int):
                self._log_cursor = next_since
            if len(entries) < self.log_limit or not isinstance(next_since, int) or next_since <= prev_cursor:
                break
        return stored, duplicates

    def _is_slow(self, entry: Mapping[str, Any]) -> bool:
        duration = entry.get("duration_ms")
        return _is_number(duration) and duration >= self.slow_threshold_ms

    def _should_store(self, entry: Mapping[str, Any]) -> bool:
        level = str(entry.get("level") or "").upper()
        return level in STORED_LEVELS or self._is_slow(entry)

    def _log_row(
        self, service_id: uuid.UUID, entry: Mapping[str, Any]
    ) -> dict[str, Any]:
        timestamp = _parse_iso(entry.get("timestamp")) or self._now()
        stored_entry = dict(entry)
        if self._is_slow(entry):
            stored_entry["slow"] = True
        return {
            "id": uuid.uuid4(),
            "incident_id": None,
            "service_id": service_id,
            "window_start": timestamp,
            "window_end": timestamp,
            "entries": [stored_entry],
            "entry_count": 1,
            "level": str(entry.get("level") or "INFO").upper(),
            "message": str(entry.get("message") or ""),
            "fingerprint": _fingerprint(entry),
        }

    async def _maybe_cleanup(self) -> None:
        now = time.monotonic()
        if now - self._last_cleanup < self.retention_sweep_seconds:
            return
        self._last_cleanup = now
        try:
            await self.cleanup()
        except Exception as exc:  # noqa: BLE001 - cleanup must not stop collection
            logger.warning(
                "collector: retention sweep failed: %s: %s", type(exc).__name__, exc
            )


def create_collector(**overrides: Any) -> SignalCollector:
    """Build the collector from application settings."""
    overrides.setdefault("automatic_detection", settings.automatic_detection_enabled)
    overrides.setdefault("detection_mode", DetectionMode(settings.detection_mode))
    return SignalCollector(**overrides)
