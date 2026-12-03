"""Detect a sustained order-service HTTP 5xx spike from collected evidence."""

from datetime import UTC, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.correlation import connected_violations, is_anomalous, score_correlation
from app.models.incident import DetectionMode, Incident, IncidentEvent, IncidentStatus, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceDependency

HTTP_5XX_RULE = "order_service_http_5xx"


def crosses_error_threshold(snapshot: MetricSnapshot) -> bool:
    return (
        snapshot.collection_status == "ok"
        and bool(snapshot.request_count)
        and snapshot.error_rate is not None
        and 0.05 < snapshot.error_rate <= 1
    )


async def detect_http_5xx(
    db: AsyncSession, snapshot: MetricSnapshot, interval_seconds: int, dedup_seconds: int,
    mode: DetectionMode = DetectionMode.THRESHOLD_ONLY,
) -> UUID | None:
    if not crosses_error_threshold(snapshot):
        return None

    # Serialize incident creation for this service across concurrent collectors.
    await db.execute(select(Service.id).where(Service.id == snapshot.service_id).with_for_update())
    # Re-read the submitted snapshot after acquiring the lock.
    current = await db.get(MetricSnapshot, snapshot.id)
    if current is None:
        return None
    if current.incident_id is not None:
        return current.incident_id

    previous = await db.scalar(
        select(MetricSnapshot)
        .where(
            MetricSnapshot.service_id == current.service_id,
            MetricSnapshot.metric_name == current.metric_name,
            MetricSnapshot.timestamp < current.timestamp,
            MetricSnapshot.timestamp >= current.timestamp - timedelta(seconds=2 * interval_seconds),
        )
        .order_by(MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc())
        .limit(1)
    )
    if previous is None or not crosses_error_threshold(previous):
        return None

    incident = await db.scalar(
        select(Incident)
        .where(
            Incident.created_by_rule == HTTP_5XX_RULE,
            Incident.detection_mode == mode.value,
            Incident.status.in_([
                IncidentStatus.OPEN.value, IncidentStatus.INVESTIGATING.value,
                IncidentStatus.ANALYSED.value,
            ]),
            Incident.metric_snapshots.any(
                (MetricSnapshot.service_id == current.service_id)
                & (MetricSnapshot.timestamp >= current.timestamp - timedelta(seconds=dedup_seconds))
            ),
        )
        .order_by(Incident.detected_at.desc())
        .limit(1)
    )
    if incident is not None:
        current.incident_id = incident.id
        return incident.id

    correlation_score, blast_radius = None, None
    if mode is DetectionMode.HYBRID_CORRELATION:
        correlation_score, blast_radius = await correlate_http_violation(db, current)
        if correlation_score <= settings.correlation_threshold:
            return None

    latest_resolution = await db.scalar(select(func.max(Incident.resolved_at)).where(
        Incident.created_by_rule == HTTP_5XX_RULE,
        Incident.detection_mode == mode.value,
        Incident.metric_snapshots.any(MetricSnapshot.service_id == current.service_id),
    ))
    earliest_log = previous.timestamp - timedelta(seconds=previous.window_seconds or interval_seconds)
    if latest_resolution is not None:
        earliest_log = max(earliest_log, latest_resolution)
    logs = await db.scalars(
        select(LogSnapshot)
        .where(
            LogSnapshot.service_id == current.service_id,
            LogSnapshot.incident_id.is_(None),
            LogSnapshot.window_start >= earliest_log,
            LogSnapshot.window_start <= current.timestamp,
            LogSnapshot.level == "ERROR",
        )
        .order_by(LogSnapshot.window_start.desc())
        .limit(100)
    )
    log = next((
        row for row in logs if any(
            isinstance(status := entry.get("status"), int) and 500 <= status < 600
            for entry in row.entries
        )
    ), None)
    if log is None:
        return None

    incident = Incident(
        title="Order service HTTP 5xx spike",
        description="Collected HTTP 5xx rate exceeded 5% on two consecutive polls.",
        severity=Severity.HIGH.value,
        detection_mode=mode.value,
        created_by_rule=HTTP_5XX_RULE,
        detected_at=current.timestamp,
        correlation_score=correlation_score,
        blast_radius=blast_radius,
    )
    db.add(incident)
    await db.flush()
    db.add(IncidentEvent(incident_id=incident.id, event_type="DETECTED", message="Order service HTTP 5xx spike detected",
                         actor="system", occurred_at=current.timestamp.replace(tzinfo=UTC)))
    if previous.incident_id is None:
        previous.incident_id = incident.id
    current.incident_id = incident.id
    log.incident_id = incident.id
    return incident.id


async def correlate_http_violation(db: AsyncSession, current: MetricSnapshot) -> tuple[float, int]:
    known_ids = set(await db.scalars(select(Service.id).where(
        Service.is_active.is_(True), Service.prometheus_job.is_not(None),
    ))) | {current.service_id}
    edges = (await db.scalars(select(ServiceDependency))).all()
    latest = await db.scalars(select(MetricSnapshot).distinct(MetricSnapshot.service_id).where(
        MetricSnapshot.service_id.in_(known_ids),
        MetricSnapshot.metric_name == current.metric_name,
        MetricSnapshot.timestamp <= current.timestamp,
        MetricSnapshot.timestamp >= current.timestamp - timedelta(seconds=settings.correlation_window_seconds),
    ).order_by(MetricSnapshot.service_id, MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()))
    by_service = {row.service_id: row for row in latest if crosses_error_threshold(row)}
    by_service[current.service_id] = current
    correlated, critical = connected_violations(current.service_id, set(by_service), edges)
    anomalies = 0
    for service_id in correlated:
        row = by_service[service_id]
        recent = await db.scalars(select(MetricSnapshot.error_rate).where(
            MetricSnapshot.service_id == service_id,
            MetricSnapshot.metric_name == current.metric_name,
            MetricSnapshot.timestamp < row.timestamp,
            MetricSnapshot.collection_status == "ok",
            MetricSnapshot.request_count > 0,
            MetricSnapshot.error_rate.is_not(None),
        ).order_by(MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()).limit(10))
        history = [value for value in recent if value is not None]
        if row.error_rate is not None and is_anomalous(row.error_rate, history):
            anomalies += 1
    return score_correlation(0.75, len(correlated), len(known_ids), anomalies, critical), len(correlated)
