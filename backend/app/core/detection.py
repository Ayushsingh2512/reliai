"""Detect sustained order-service error and latency violations."""

from datetime import UTC, timedelta
from math import isfinite
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.config import settings
from app.core.correlation import connected_violations, is_anomalous, score_correlation
from app.models.incident import DetectionMode, Incident, IncidentEvent, IncidentStatus, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceDependency

HTTP_5XX_RULE = "order_service_http_5xx"
LATENCY_RULE = "order_service_latency_p99"
LATENCY_EVIDENCE = "http_request_latency_p99_ms"
LAST_SLOW_REQUEST = "last_slow_request_monotonic"
POOL_RULE = "order_service_db_pool_exhaustion"
POOL_EVIDENCE = "db_connection_pool_available"
DB_LATENCY_RULE = "order_service_db_query_latency"
USER_DB_LATENCY_RULE = "user_service_db_query_latency"
DB_LATENCY_SERVICES = {DB_LATENCY_RULE: "order-service", USER_DB_LATENCY_RULE: "user-service"}
DB_LATENCY_EVIDENCE = "db_query_p99_ms"
REDIS_RULE = "order_service_redis_unavailable"
REDIS_EVIDENCE = "redis_operations_error_rate"
USER_UNAVAILABLE_RULE = "user_service_unavailable"
HEALTH_EVIDENCE = "service_health_up"
CASCADE_RULE = "user_order_gateway_cascade"
CASCADE_EVIDENCE = "cascade_error_rate"
USER_DEPENDENCY_RATE = "user_dependency_error_rate"
MEMORY_RULE = "order_service_memory_pressure"
MEMORY_EVIDENCE = "process_resident_memory_bytes"
RSS_THRESHOLD = 500_000_000
DERIVED_METRICS = (LATENCY_EVIDENCE, POOL_EVIDENCE, DB_LATENCY_EVIDENCE, REDIS_EVIDENCE,
                   HEALTH_EVIDENCE, CASCADE_EVIDENCE, MEMORY_EVIDENCE)
OPEN_STATUSES = (IncidentStatus.OPEN.value, IncidentStatus.INVESTIGATING.value, IncidentStatus.ANALYSED.value)


def crosses_error_threshold(snapshot: MetricSnapshot) -> bool:
    return (
        snapshot.collection_status == "ok"
        and bool(snapshot.request_count)
        and snapshot.error_rate is not None
        and 0.05 < snapshot.error_rate <= 1
    )


def latency_severity(snapshot: MetricSnapshot) -> Severity | None:
    p99 = snapshot.p99_ms
    if snapshot.collection_status != "ok" or not snapshot.request_count or p99 is None or not isfinite(p99):
        return None
    if p99 > 2000:
        return Severity.HIGH
    return Severity.MEDIUM if p99 > 500 else None


async def previous_window(
    db: AsyncSession, snapshot: MetricSnapshot, interval_seconds: int, *, collector: str | None = None,
) -> MetricSnapshot | None:
    statement = select(MetricSnapshot).where(
        MetricSnapshot.service_id == snapshot.service_id,
        MetricSnapshot.metric_name == snapshot.metric_name,
        MetricSnapshot.timestamp < snapshot.timestamp,
        MetricSnapshot.timestamp >= snapshot.timestamp - timedelta(seconds=2 * interval_seconds),
    )
    if collector:
        statement = statement.where(MetricSnapshot.metric_labels["collector"].as_string() == collector)
    return await db.scalar(statement.order_by(MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()).limit(1))


async def active_incident(
    db: AsyncSession, snapshot: MetricSnapshot, rule: str, mode: DetectionMode, dedup_seconds: int,
) -> Incident | None:
    return await db.scalar(select(Incident).where(
        Incident.created_by_rule == rule,
        Incident.detection_mode == mode.value,
        Incident.status.in_(OPEN_STATUSES),
        Incident.metric_snapshots.any(
            (MetricSnapshot.service_id == snapshot.service_id)
            & (MetricSnapshot.timestamp >= snapshot.timestamp - timedelta(seconds=dedup_seconds))
        ),
    ).order_by(Incident.detected_at.desc()).limit(1))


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

    previous = await previous_window(db, current, interval_seconds)
    if previous is None or not crosses_error_threshold(previous):
        return None

    incident = await active_incident(db, current, HTTP_5XX_RULE, mode, dedup_seconds)
    if incident is not None:
        current.incident_id = incident.id
        return incident.id

    correlation_score, blast_radius = None, None
    correlation_evidence: dict[str, object] | None = None
    if mode is DetectionMode.HYBRID_CORRELATION:
        correlation_score, blast_radius, correlation_evidence = await correlate_http_violation(db, current)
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
            and entry.get("error") != "injected pool_saturation"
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
                         actor="system", occurred_at=current.timestamp.replace(tzinfo=UTC),
                         event_metadata=correlation_evidence))
    if previous.incident_id is None:
        previous.incident_id = incident.id
    current.incident_id = incident.id
    log.incident_id = incident.id
    return incident.id


def latency_evidence(snapshot: MetricSnapshot, incident_id: UUID) -> MetricSnapshot:
    # The same poll can be cited by an HTTP error incident and a latency incident.
    return MetricSnapshot(
        service_id=snapshot.service_id, incident_id=incident_id, timestamp=snapshot.timestamp,
        metric_name=LATENCY_EVIDENCE, metric_labels={"source_snapshot_id": str(snapshot.id)},
        request_count=snapshot.request_count, window_seconds=snapshot.window_seconds,
        value=snapshot.p99_ms, p99_ms=snapshot.p99_ms, collection_status=snapshot.collection_status,
    )


async def detect_latency(
    db: AsyncSession, snapshot: MetricSnapshot, interval_seconds: int, dedup_seconds: int,
) -> UUID | None:
    severity = latency_severity(snapshot)
    if severity is None:
        return None
    await db.execute(select(Service.id).where(Service.id == snapshot.service_id).with_for_update())
    previous = await previous_window(db, snapshot, interval_seconds)
    if previous is None or (previous_severity := latency_severity(previous)) is None:
        return None
    latest_slow = (snapshot.metric_labels or {}).get("last_slow_request_ts") or (snapshot.metric_labels or {}).get(
        LAST_SLOW_REQUEST
    )
    previous_slow = (previous.metric_labels or {}).get("last_slow_request_ts") or (previous.metric_labels or {}).get(
        LAST_SLOW_REQUEST
    )
    if (isinstance(latest_slow, (int, float)) and isinstance(previous_slow, (int, float))
            and latest_slow <= previous_slow):
        return None
    severity = Severity.HIGH if severity is previous_severity is Severity.HIGH else Severity.MEDIUM
    mode = DetectionMode.THRESHOLD_ONLY
    incident = await active_incident(db, snapshot, LATENCY_RULE, mode, dedup_seconds)
    if incident is not None:
        if severity is Severity.HIGH:
            incident.severity = Severity.HIGH.value
        evidence_id = await db.scalar(select(MetricSnapshot.id).where(
            MetricSnapshot.incident_id == incident.id,
            MetricSnapshot.metric_name == LATENCY_EVIDENCE,
            MetricSnapshot.metric_labels["source_snapshot_id"].as_string() == str(snapshot.id),
        ).limit(1))
        if evidence_id is None:
            db.add(latency_evidence(snapshot, incident.id))
            await db.flush()
        return incident.id

    latest_resolution = await db.scalar(select(func.max(Incident.resolved_at)).where(
        Incident.created_by_rule == LATENCY_RULE,
        Incident.metric_snapshots.any(MetricSnapshot.service_id == snapshot.service_id),
    ))
    window_start = snapshot.timestamp - timedelta(seconds=snapshot.window_seconds or interval_seconds)
    if latest_resolution is not None and latest_resolution >= window_start:
        slow_request = await db.scalar(select(LogSnapshot.id).where(
            LogSnapshot.service_id == snapshot.service_id, LogSnapshot.window_start > latest_resolution,
            LogSnapshot.window_start <= snapshot.timestamp,
            LogSnapshot.entries[0]["slow"].as_boolean().is_(True),
        ).limit(1))
        if slow_request is None:
            return None

    incident = Incident(
        title="Order service p99 latency spike", description="P99 request latency exceeded a threshold on two consecutive polls.",
        severity=severity.value, detection_mode=mode.value, created_by_rule=LATENCY_RULE,
        detected_at=snapshot.timestamp,
    )
    db.add(incident)
    await db.flush()
    db.add_all([
        latency_evidence(previous, incident.id), latency_evidence(snapshot, incident.id),
        IncidentEvent(incident_id=incident.id, event_type="DETECTED", message="Sustained order-service latency detected",
                      actor="system", occurred_at=snapshot.timestamp.replace(tzinfo=UTC)),
    ])
    await db.flush()
    return incident.id


async def detect_db_pool_pressure(
    db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int,
) -> UUID | None:
    available = (snapshot.metric_labels or {}).get(POOL_EVIDENCE)
    if snapshot.collection_status != "ok" or type(available) is not int or not 0 <= available <= 2:
        return None
    return await record_metric_incident(
        db, snapshot, dedup_seconds, rule=POOL_RULE, metric=POOL_EVIDENCE, value=available,
        title="Order service database pool exhausted",
        description="The order-service PostgreSQL pool has at most two available connection slots.",
        recovered=MetricSnapshot.metric_labels[POOL_EVIDENCE].as_integer() > 2,
    )


def crosses_db_latency_threshold(snapshot: MetricSnapshot) -> bool:
    query_p99 = (snapshot.metric_labels or {}).get(DB_LATENCY_EVIDENCE)
    return (
        latency_severity(snapshot) is not None
        and isinstance(query_p99, (int, float))
        and isfinite(query_p99)
        and query_p99 > 1000
    )


async def detect_db_latency(
    db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int, *, service_name: str = "order-service",
) -> UUID | None:
    if not crosses_db_latency_threshold(snapshot):
        return None
    query_p99 = (snapshot.metric_labels or {}).get(DB_LATENCY_EVIDENCE)
    assert isinstance(query_p99, (int, float))
    return await record_metric_incident(
        db, snapshot, dedup_seconds,
        rule=USER_DB_LATENCY_RULE if service_name == "user-service" else DB_LATENCY_RULE,
        metric=DB_LATENCY_EVIDENCE, value=query_p99,
        title=f"{service_name.replace('-', ' ').capitalize()} database query latency",
        description=f"PostgreSQL query p99 exceeded 1 second alongside elevated {service_name} request latency.",
        recovered=MetricSnapshot.metric_labels[DB_LATENCY_EVIDENCE].as_float() <= 1000,
    )


def redis_fault_rate(snapshot: MetricSnapshot) -> float | None:
    rate = (snapshot.metric_labels or {}).get(REDIS_EVIDENCE)
    if (
        snapshot.collection_status == "ok" and snapshot.request_count
        and (snapshot.error_rate or 0) > 0.05
        and isinstance(rate, (int, float)) and not isinstance(rate, bool) and 0.05 < rate <= 1
    ):
        return float(rate)
    return None


async def detect_redis_failure(db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int) -> UUID | None:
    rate = redis_fault_rate(snapshot)
    if rate is None:
        return None
    return await record_metric_incident(
        db, snapshot, dedup_seconds, rule=REDIS_RULE, metric=REDIS_EVIDENCE, value=rate,
        title="Order service cache failure",
        description="Redis operations and order-service requests failed in the same observation window.",
        recovered=or_(
            MetricSnapshot.metric_labels[REDIS_EVIDENCE].as_float() <= 0.05,
            (MetricSnapshot.collection_status == "ok")
            & MetricSnapshot.metric_labels[REDIS_EVIDENCE].as_string().is_(None),
        ),
    )


async def detect_user_unavailable(
    db: AsyncSession, snapshot: MetricSnapshot, interval_seconds: int, dedup_seconds: int,
) -> UUID | None:
    if (snapshot.metric_labels or {}).get(HEALTH_EVIDENCE) != 0:
        return None
    previous = await previous_window(db, snapshot, interval_seconds, collector="signal")
    if previous is None or (previous.metric_labels or {}).get(HEALTH_EVIDENCE) != 0:
        return None
    return await record_metric_incident(
        db, snapshot, dedup_seconds, rule=USER_UNAVAILABLE_RULE, metric=HEALTH_EVIDENCE, value=0,
        title="User service unavailable",
        description="Two consecutive checks could not reach the user-service health endpoint.",
        recovered=(MetricSnapshot.collection_status == "ok")
        & (MetricSnapshot.metric_labels["collector"].as_string() == "signal"),
        related_evidence=((previous, 0),),
        severity=Severity.CRITICAL,
    )


def causal_dependency_rate(snapshot: MetricSnapshot) -> float | None:
    rate = (snapshot.metric_labels or {}).get(USER_DEPENDENCY_RATE)
    if (isinstance(rate, (int, float)) and not isinstance(rate, bool) and 0.05 < rate <= 1
            and snapshot.collection_status == "ok" and (snapshot.error_rate or 0) > 0.05):
        return float(rate)
    return None


async def detect_cascade(db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int) -> UUID | None:
    rate = causal_dependency_rate(snapshot)
    if rate is None:
        return None
    peers = (await db.execute(select(Service.name, MetricSnapshot).join(Service).where(
        MetricSnapshot.metric_name == snapshot.metric_name, MetricSnapshot.timestamp == snapshot.timestamp,
        MetricSnapshot.metric_labels["collector"].as_string() == "prometheus",
        MetricSnapshot.error_rate > 0.05, Service.name.in_(("user-service", "api-gateway")),
    ))).all()
    by_name = {name: row for name, row in peers}
    if len(by_name) != 2:
        return None
    user = by_name["user-service"]
    gateway = by_name["api-gateway"]
    required_edges = {(gateway.service_id, snapshot.service_id), (snapshot.service_id, user.service_id)}
    edges = set((await db.execute(select(
        ServiceDependency.source_service_id, ServiceDependency.target_service_id,
    ).where(
        ServiceDependency.source_service_id.in_((gateway.service_id, snapshot.service_id)),
        ServiceDependency.target_service_id.in_((snapshot.service_id, user.service_id)),
    ))).tuples().all())
    if not required_edges <= edges:
        return None
    return await record_metric_incident(
        db, snapshot, dedup_seconds, rule=CASCADE_RULE, metric=CASCADE_EVIDENCE, value=rate,
        title="User service failure propagated through checkout",
        description="User lookups failed while order dependencies and gateway requests reported errors.",
        recovered=or_(
            MetricSnapshot.metric_labels[USER_DEPENDENCY_RATE].as_float() <= 0.05,
            (MetricSnapshot.collection_status == "ok")
            & MetricSnapshot.metric_labels[USER_DEPENDENCY_RATE].as_string().is_(None),
        ),
        related_evidence=((user, user.error_rate or 0), (gateway, gateway.error_rate or 0)),
    )


async def detect_memory_pressure(db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int) -> UUID | None:
    resident_bytes = (snapshot.metric_labels or {}).get(MEMORY_EVIDENCE)
    if (not isinstance(resident_bytes, int) or resident_bytes <= RSS_THRESHOLD
            or latency_severity(snapshot) is None):
        return None
    return await record_metric_incident(
        db, snapshot, dedup_seconds, rule=MEMORY_RULE, metric=MEMORY_EVIDENCE, value=resident_bytes,
        title="Order service memory pressure",
        description="Order-service resident memory exceeded 500 MB alongside elevated request latency.",
        recovered=MetricSnapshot.metric_labels[MEMORY_EVIDENCE].as_float() <= RSS_THRESHOLD,
        severity=Severity.MEDIUM,
    )


async def record_metric_incident(
    db: AsyncSession, snapshot: MetricSnapshot, dedup_seconds: int, *, rule: str,
    metric: str, value: float, title: str, description: str, recovered: ColumnElement[bool],
    related_evidence: tuple[tuple[MetricSnapshot, float], ...] = (),
    severity: Severity = Severity.HIGH,
) -> UUID | None:
    await db.execute(select(Service.id).where(Service.id == snapshot.service_id).with_for_update())
    mode = DetectionMode.THRESHOLD_ONLY
    incident = await active_incident(db, snapshot, rule, mode, dedup_seconds)
    if incident is None:
        latest_resolution = await db.scalar(select(func.max(Incident.resolved_at)).where(
            Incident.created_by_rule == rule,
            Incident.metric_snapshots.any(MetricSnapshot.service_id == snapshot.service_id),
        ))
        if latest_resolution is not None:
            recovered_poll = await db.scalar(select(MetricSnapshot.id).where(
                MetricSnapshot.service_id == snapshot.service_id,
                MetricSnapshot.metric_name == snapshot.metric_name,
                MetricSnapshot.timestamp > latest_resolution, MetricSnapshot.timestamp < snapshot.timestamp,
                recovered,
            ).limit(1))
            if recovered_poll is None:
                return None
        incident = Incident(
            title=title, description=description,
            severity=severity.value, detection_mode=mode.value, created_by_rule=rule,
            detected_at=snapshot.timestamp,
        )
        db.add(incident)
        await db.flush()
        db.add(IncidentEvent(
            incident_id=incident.id, event_type="DETECTED", message=title,
            actor="system", occurred_at=snapshot.timestamp.replace(tzinfo=UTC),
        ))

    for source, reading in (*related_evidence, (snapshot, value)):
        source_id = str(source.id)
        evidence_id = await db.scalar(select(MetricSnapshot.id).where(
            MetricSnapshot.incident_id == incident.id, MetricSnapshot.metric_name == metric,
            MetricSnapshot.metric_labels["source_snapshot_id"].as_string() == source_id,
        ).limit(1))
        if evidence_id is None:
            db.add(MetricSnapshot(
                service_id=source.service_id, incident_id=incident.id, timestamp=source.timestamp,
                metric_name=metric, metric_labels={"source_snapshot_id": source_id},
                value=reading, collection_status=source.collection_status, error_message=source.error_message,
                p99_ms=source.p99_ms if metric in (DB_LATENCY_EVIDENCE, MEMORY_EVIDENCE) else None,
            ))
            await db.flush()
    return incident.id


async def correlate_http_violation(
    db: AsyncSession, current: MetricSnapshot,
) -> tuple[float, int, dict[str, object]]:
    known_ids = set(await db.scalars(select(Service.id).where(
        Service.is_active.is_(True), Service.prometheus_job.is_not(None),
    ))) | {current.service_id}
    edges = (await db.scalars(select(ServiceDependency))).all()
    rank = func.row_number().over(
        partition_by=MetricSnapshot.service_id,
        order_by=(MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()),
    ).label("poll_rank")
    ranked = select(MetricSnapshot, rank).where(
        MetricSnapshot.service_id.in_(known_ids),
        MetricSnapshot.metric_name == current.metric_name,
        MetricSnapshot.collection_status == "ok",
        MetricSnapshot.timestamp <= current.timestamp,
        MetricSnapshot.timestamp >= current.timestamp - timedelta(seconds=settings.correlation_window_seconds),
    ).subquery()
    latest = await db.scalars(select(aliased(MetricSnapshot, ranked)).where(ranked.c.poll_rank == 1))
    by_service = {row.service_id: row for row in latest if crosses_error_threshold(row)}
    by_service[current.service_id] = current
    correlated, critical = connected_violations(current.service_id, set(by_service), edges)
    signals = []
    anomalies = 0
    for service_id in sorted(correlated):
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
        anomalous = row.error_rate is not None and is_anomalous(row.error_rate, history)
        anomalies += int(anomalous)
        signals.append({
            "service_id": str(service_id), "snapshot_id": str(row.id),
            "timestamp": row.timestamp.replace(tzinfo=UTC).isoformat(),
            "error_rate": row.error_rate, "request_count": row.request_count, "anomalous": anomalous,
        })
    metadata: dict[str, object] = {
        "contributing_signals": signals, "critical_dependency": critical, "monitored_services": len(known_ids),
    }
    return score_correlation(0.75, len(correlated), len(known_ids), anomalies, critical), len(correlated), metadata
