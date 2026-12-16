"""Independent threshold alerts for the formal detection study."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config import settings
from app.core.correlation import connected_violations, is_anomalous, score_correlation
from app.core.detection import (
    DB_LATENCY_EVIDENCE,
    HEALTH_EVIDENCE,
    MEMORY_EVIDENCE,
    OPEN_STATUSES,
    POOL_EVIDENCE,
    REDIS_EVIDENCE,
    RSS_THRESHOLD,
    USER_DEPENDENCY_RATE,
)
from app.models.incident import DetectionMode, Incident, IncidentEvent, IncidentStatus, Severity
from app.models.signal import MetricSnapshot
from app.models.topology import Service, ServiceDependency

RULE_PREFIX = "study_threshold_"
HYBRID_RULE = "study_hybrid_correlation"
WEIGHTS = {Severity.CRITICAL: 1.0, Severity.HIGH: 0.75, Severity.MEDIUM: 0.5, Severity.LOW: 0.25}
STUDY_METRICS = (
    "http_error_rate", "http_request_p99_ms", HEALTH_EVIDENCE, POOL_EVIDENCE, MEMORY_EVIDENCE,
    DB_LATENCY_EVIDENCE, REDIS_EVIDENCE, USER_DEPENDENCY_RATE,
)


@dataclass(frozen=True)
class Violation:
    metric: str
    severity: Severity
    value: float


def threshold_violations(current: MetricSnapshot, previous: MetricSnapshot | None) -> list[Violation]:
    labels = current.metric_labels or {}
    alerts = []
    if labels.get(HEALTH_EVIDENCE) == 0:
        alerts.append(Violation(HEALTH_EVIDENCE, Severity.CRITICAL, 0))
    if current.collection_status != "ok":
        return alerts
    pool = labels.get(POOL_EVIDENCE)
    if type(pool) is int and 0 <= pool <= 2:
        alerts.append(Violation(POOL_EVIDENCE, Severity.HIGH, pool))
    memory = labels.get(MEMORY_EVIDENCE)
    if type(memory) is int and memory > RSS_THRESHOLD:
        alerts.append(Violation(MEMORY_EVIDENCE, Severity.MEDIUM, memory))
    if previous is None or previous.collection_status != "ok" or not (current.request_count and previous.request_count):
        return alerts
    if (current.error_rate is not None and previous.error_rate is not None
            and 0.05 < current.error_rate <= 1 and 0.05 < previous.error_rate <= 1):
        alerts.append(Violation("http_error_rate", Severity.HIGH, current.error_rate))
    if (current.p99_ms is not None and previous.p99_ms is not None
            and isfinite(current.p99_ms) and isfinite(previous.p99_ms)):
        sustained_p99 = min(current.p99_ms, previous.p99_ms)
        if sustained_p99 > 500:
            alerts.append(Violation("http_request_p99_ms", Severity.MEDIUM, current.p99_ms))
        if sustained_p99 > 2000:
            alerts.append(Violation("http_request_p99_ms", Severity.HIGH, current.p99_ms))
    return alerts


async def persist_threshold_alerts(
    db: AsyncSession, current: MetricSnapshot, previous: MetricSnapshot | None,
) -> list[UUID]:
    violations = threshold_violations(current, previous)
    if not violations:
        return []
    # A retry of one input is idempotent. Every distinct poll can open new alerts.
    service = await db.scalar(select(Service).where(Service.id == current.service_id).with_for_update())
    if service is None:
        return []
    ids = []
    for violation in violations:
        rule = RULE_PREFIX + violation.metric + "_" + violation.severity.value.lower()
        existing = await db.scalar(select(Incident.id).where(
            Incident.created_by_rule == rule,
            Incident.metric_snapshots.any(
                MetricSnapshot.metric_labels["source_snapshot_id"].as_string() == str(current.id)
            ),
        ).limit(1))
        if existing is not None:
            ids.append(existing)
            continue
        incident = Incident(
            title=f"{service.name} threshold breach for {violation.metric}",
            severity=violation.severity.value, detection_mode=DetectionMode.THRESHOLD_ONLY.value,
            detected_at=current.timestamp, created_by_rule=rule,
        )
        db.add(incident)
        await db.flush()
        ids.append(incident.id)
        db.add_all([
            MetricSnapshot(
                service_id=service.id, incident_id=incident.id, metric_name=violation.metric,
                timestamp=current.timestamp, collection_status=current.collection_status, value=violation.value,
                metric_labels={"source_snapshot_id": str(current.id)},
            ),
            IncidentEvent(
                incident_id=incident.id, event_type="DETECTED", actor="system",
                message="Incident detected by automated collector",
                occurred_at=current.timestamp.replace(tzinfo=UTC),
                event_metadata={"service": service.name, "metric": violation.metric, "value": violation.value},
            ),
        ])
        await db.flush()
    return ids


def metric_value(snapshot: MetricSnapshot, metric: str) -> float | None:
    value: object
    if metric == "http_error_rate":
        value = snapshot.error_rate if snapshot.request_count else None
    elif metric == "http_request_p99_ms":
        value = snapshot.p99_ms if snapshot.request_count else None
    elif metric == HEALTH_EVIDENCE:
        value = (snapshot.metric_labels or {}).get(metric, 1 if snapshot.collection_status == "ok" else None)
    else:
        value = (snapshot.metric_labels or {}).get(metric)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) else None


def hybrid_signals(
    current: MetricSnapshot, previous: MetricSnapshot | None, history: list[MetricSnapshot],
) -> list[tuple[Violation, bool]]:
    thresholds = {violation.metric: violation for violation in threshold_violations(current, previous)}
    signals = []
    for metric in STUDY_METRICS:
        value = metric_value(current, metric)
        if value is None:
            continue
        measurements = [
            reading for item in reversed(history) if (reading := metric_value(item, metric)) is not None
        ]
        anomalous = is_anomalous(value, measurements)
        if metric in thresholds or anomalous:
            signals.append((thresholds.get(metric, Violation(metric, Severity.LOW, value)), anomalous))
    return signals


async def correlate_study_alerts(
    db: AsyncSession, at: datetime, metric_name: str, interval_seconds: int,
) -> None:
    services = {service.id: service.name for service in await db.scalars(
        select(Service).where(Service.is_active.is_(True), Service.prometheus_job.is_not(None))
    )}
    if not services:
        return
    rows = select(MetricSnapshot, func.row_number().over(
        partition_by=MetricSnapshot.service_id,
        order_by=(MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()),
    ).label("position")).where(
        MetricSnapshot.service_id.in_(services), MetricSnapshot.metric_name == metric_name,
        MetricSnapshot.incident_id.is_(None), MetricSnapshot.timestamp <= at,
        MetricSnapshot.metric_labels["collector"].as_string().in_(("signal", "study-peer")),
    ).subquery()
    history: dict[UUID, list[MetricSnapshot]] = {}
    for snapshot in await db.scalars(select(aliased(MetricSnapshot, rows)).where(
        rows.c.position <= 11,
    ).order_by(rows.c.position)):
        history.setdefault(snapshot.service_id, []).append(snapshot)

    oldest = at - timedelta(seconds=settings.correlation_window_seconds)
    signals: dict[UUID, list[tuple[MetricSnapshot, Violation, bool]]] = {}
    for service_id, readings in history.items():
        current = readings[0]
        if current.timestamp < oldest:
            continue
        previous = readings[1] if len(readings) > 1 else None
        if previous is not None and current.timestamp - previous.timestamp > timedelta(seconds=2 * interval_seconds):
            previous = None
        for violation, anomalous in hybrid_signals(current, previous, readings[1:]):
            signals.setdefault(service_id, []).append((current, violation, anomalous))

    edges = (await db.scalars(select(ServiceDependency))).all()
    remaining = set(signals)
    while remaining:
        cluster, critical = connected_violations(min(remaining), set(signals), edges)
        remaining -= cluster
        contributing = [signal for service_id in sorted(cluster) for signal in signals[service_id]]
        severity = max((violation.severity for _, violation, _ in contributing), key=WEIGHTS.__getitem__)
        score = score_correlation(WEIGHTS[severity], len(cluster), len(services),
                                  sum(anomalous for _, _, anomalous in contributing), critical)
        if score <= settings.correlation_threshold:
            continue
        names = sorted(services[service_id] for service_id in cluster)
        previous_id = await db.scalar(select(Incident.id).join(IncidentEvent).where(
            Incident.created_by_rule == HYBRID_RULE, Incident.status.in_(OPEN_STATUSES),
            Incident.detected_at >= at - timedelta(seconds=settings.dedup_window_seconds),
            IncidentEvent.event_metadata["services"] == names,
        ).limit(1))
        if previous_id is not None:
            continue
        incident = Incident(
            title=f"Correlated study alerts on {', '.join(names)}", severity=severity.value,
            detection_mode=DetectionMode.HYBRID_CORRELATION.value, detected_at=at,
            created_by_rule=HYBRID_RULE, blast_radius=len(cluster), correlation_score=score,
            status=IncidentStatus.OPEN.value,
        )
        db.add(incident)
        await db.flush()
        evidence = []
        for snapshot, violation, anomalous in contributing:
            evidence.append({"service": services[snapshot.service_id], "metric": violation.metric,
                             "value": violation.value, "snapshot_id": str(snapshot.id), "anomalous": anomalous})
            db.add(MetricSnapshot(
                service_id=snapshot.service_id, incident_id=incident.id, metric_name=violation.metric,
                timestamp=snapshot.timestamp, collection_status=snapshot.collection_status, value=violation.value,
                metric_labels={"source_snapshot_id": str(snapshot.id)},
            ))
        db.add(IncidentEvent(
            incident_id=incident.id, event_type="DETECTED", message=incident.title,
            actor="system", occurred_at=at.replace(tzinfo=UTC),
            event_metadata={"services": names, "critical_dependency": critical, "contributing_signals": evidence},
        ))
