"""Shared investigation and root-cause-analysis persistence service."""

from __future__ import annotations

from datetime import datetime
from time import perf_counter
from typing import NamedTuple
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.detection import (
    CASCADE_EVIDENCE,
    CASCADE_RULE,
    DB_LATENCY_EVIDENCE,
    DB_LATENCY_SERVICES,
    HEALTH_EVIDENCE,
    HTTP_5XX_RULE,
    LATENCY_EVIDENCE,
    LATENCY_RULE,
    MEMORY_EVIDENCE,
    MEMORY_RULE,
    POOL_EVIDENCE,
    POOL_RULE,
    REDIS_EVIDENCE,
    REDIS_RULE,
    USER_UNAVAILABLE_RULE,
)
from app.core.diagnosis_provider import (
    Evidence,
    FailureType,
    ProviderMode,
    ProviderUnavailable,
    run_provider,
    validate_citations,
)
from app.core.study_rca import AlertContext, baseline_diagnosis
from app.models.incident import Incident, IncidentEvent, IncidentStatus
from app.models.rca import RCAResult
from app.models.remediation import Recommendation
from app.models.signal import INCIDENT_RESOLUTION_LOG, LogSnapshot, MetricSnapshot
from app.models.topology import Service

SAMPLE_RULE = "demo_s1_http_5xx"
SAMPLE_SERVICE = "demo-s1-order-service"


class MetricBaseline(NamedTuple):
    component: str
    failure_type: FailureType
    confidence: float
    summary: str
    next_step: str
    minimum_evidence: int = 1


METRIC_BASELINES = {
    LATENCY_RULE: MetricBaseline(
        "order-service",
        "UNKNOWN",
        0.30,
        "Order-service p99 increased across consecutive polls. The cause is undetermined.",
        "Inspect slow request traces and compare gateway and order-service latencies.",
        2,
    ),
    POOL_RULE: MetricBaseline(
        "postgresql",
        "RESOURCE_EXHAUSTION",
        0.88,
        "The order service exhausted its PostgreSQL connection pool while requests were failing.",
        "Inspect checked-out database connections and identify requests holding them.",
    ),
    REDIS_RULE: MetricBaseline(
        "redis",
        "DEPENDENCY_FAILURE",
        0.85,
        "Redis cache operations failed alongside order-service requests.",
        "Check Redis reachability and correlate cache failures with failed order requests.",
    ),
    USER_UNAVAILABLE_RULE: MetricBaseline(
        "user-service",
        "SERVICE_UNAVAILABLE",
        0.90,
        "The user service was unavailable across two consecutive health checks.",
        "Inspect user-service process health and its route through the gateway.",
        2,
    ),
    CASCADE_RULE: MetricBaseline(
        "user-service",
        "CASCADING",
        0.75,
        "User lookups failed upstream of the order service and the gateway.",
        "Trace failing checkout requests from the gateway through orders to user lookups.",
        3,
    ),
    MEMORY_RULE: MetricBaseline(
        "order-service",
        "RESOURCE_EXHAUSTION",
        0.80,
        "Order-service resident memory exceeded 500 MB while requests slowed.",
        "Inspect allocations and compare resident memory with order request latency.",
    ),
}
METRIC_RULES = (*METRIC_BASELINES, *DB_LATENCY_SERVICES)

_RECOMMENDATION_BY_FAILURE: dict[str, tuple[str, str, str]] = {
    "RESOURCE_EXHAUSTION": (
        "MEDIUM",
        "Inspect database pool limits, slow queries, and process memory usage on the affected service.",
        "The diagnosis identified resource saturation driving service degradation.",
    ),
    "DEPENDENCY_FAILURE": (
        "MEDIUM",
        "Verify reachability, timeouts, and error logs for the failing upstream dependency.",
        "The diagnosis linked request failures to an external cache or upstream dependency.",
    ),
    "SERVICE_UNAVAILABLE": (
        "HIGH",
        "Check container health, restart events, and startup logs for the unavailable service.",
        "The target service failed consecutive health checks.",
    ),
    "CASCADING": (
        "MEDIUM",
        "Trace failing downstream calls and apply circuit-breaker or upstream capacity mitigations.",
        "Upstream failures propagated along critical service dependencies.",
    ),
    "PERFORMANCE_DEGRADATION": (
        "LOW",
        "Compare recent trace durations and database query plans against healthy baseline windows.",
        "Latency increased significantly without an identified crash error.",
    ),
}


def _recommendation_for(diagnosis: Diagnosis) -> tuple[str, str, str] | None:
    if diagnosis.failure_type == "CODE_ERROR":
        if diagnosis.affected_component == "order-service":
            return (
                "LOW",
                "Review the recent order-service deployment and reproduce the error in a test environment.",
                "The diagnosis linked application errors to failed order-service requests.",
            )
        component = diagnosis.affected_component or "the service"
        return (
            "LOW",
            f"Inspect recent deployments and exception stack traces on {component}.",
            "The diagnosis linked application errors to failed HTTP 5xx responses.",
        )
    if diagnosis.failure_type is None:
        return None
    return _RECOMMENDATION_BY_FAILURE.get(diagnosis.failure_type)


class Diagnosis(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rca_mode: str
    is_mock: bool
    root_cause_summary: str
    affected_component: str | None
    failure_type: str | None
    adjusted_confidence: float | None
    evidence_used: list[Evidence]
    suggested_investigation: list[str]
    analysis_duration_ms: int


class Investigation(BaseModel):
    evidence: list[Evidence]
    diagnosis: Diagnosis | None
    linked_poll_count: int | None = None
    latest_poll_at: datetime | None = None


class DiagnosisRequest(BaseModel):
    mode: ProviderMode = ProviderMode.OFFLINE


def sample_incidents() -> Select[Incident]:
    return select(Incident).where(
        Incident.created_by_rule == SAMPLE_RULE,
        Incident.metric_snapshots.any(
            MetricSnapshot.service_id.in_(
                select(Service.id).where(Service.name == SAMPLE_SERVICE)
            )
        ),
    )


def detected_incidents() -> Select[Incident]:
    return select(Incident).where(
        Incident.created_by_rule == HTTP_5XX_RULE,
        Incident.metric_snapshots.any(
            MetricSnapshot.service_id.in_(
                select(Service.id).where(Service.name == "order-service")
            )
        ),
    )


async def find_diagnosis(db: AsyncSession, incident_id: UUID) -> RCAResult | None:
    return (
        await db.execute(select(RCAResult).where(RCAResult.incident_id == incident_id))
    ).scalar_one_or_none()


async def collect_sample_evidence(
    db: AsyncSession, incident_id: UUID,
) -> tuple[MetricSnapshot, LogSnapshot, list[Evidence]]:
    metric = (
        await db.execute(
            select(MetricSnapshot)
            .where(MetricSnapshot.incident_id == incident_id)
            .order_by(MetricSnapshot.timestamp, MetricSnapshot.id)
            .limit(1)
        )
    ).scalars().first()
    log = (
        await db.execute(
            select(LogSnapshot)
            .where(
                LogSnapshot.incident_id == incident_id,
                LogSnapshot.entries[0]["event"].as_string().is_distinct_from(
                    INCIDENT_RESOLUTION_LOG
                ),
            )
            .order_by(LogSnapshot.window_start, LogSnapshot.id)
            .limit(1)
        )
    ).scalars().first()
    if metric is None or log is None:
        raise HTTPException(status_code=409, detail="Linked investigation evidence is incomplete")
    return metric, log, [
        Evidence(
            id=metric.id,
            kind="Metric",
            service="order-service",
            observation=f"{metric.error_count} of {metric.request_count} requests failed "
                        f"in {metric.window_seconds}s",
        ),
        Evidence(
            id=log.id,
            kind="Log",
            service="order-service",
            observation=log.message or "No log message",
        ),
    ]


async def collect_generic_evidence(db: AsyncSession, incident_id: UUID) -> list[Evidence]:
    metrics = await db.execute(
        select(MetricSnapshot, Service.name)
        .join(Service)
        .where(MetricSnapshot.incident_id == incident_id)
        .order_by(MetricSnapshot.timestamp, MetricSnapshot.id)
        .limit(20)
    )
    logs = await db.execute(
        select(LogSnapshot, Service.name)
        .join(Service)
        .where(
            LogSnapshot.incident_id == incident_id,
            LogSnapshot.entries[0]["event"].as_string().is_distinct_from(INCIDENT_RESOLUTION_LOG),
        )
        .order_by(LogSnapshot.window_start, LogSnapshot.id)
        .limit(20)
    )
    evidence: list[Evidence] = []
    for row, service in metrics:
        if row.metric_name == "http_metrics_window":
            if row.error_rate is not None and row.error_rate > 0.05:
                observation = f"{row.timestamp.isoformat()}Z · http_error_rate = {row.error_rate}"
            elif row.p99_ms is not None:
                observation = f"{row.timestamp.isoformat()}Z · http_request_p99_ms = {row.p99_ms}"
            else:
                observation = f"{row.timestamp.isoformat()}Z · http_error_rate = {row.value}"
        else:
            observation = f"{row.timestamp.isoformat()}Z · {row.metric_name} = {row.value}"
        evidence.append(
            Evidence(
                id=row.id,
                kind="Metric",
                service=service,
                observation=observation,
            )
        )
    evidence.extend(
        Evidence(
            id=row.id,
            kind="Log",
            service=service,
            observation=f"{row.window_start.isoformat()}Z · {row.message or 'No log message'}",
        )
        for row, service in logs
    )
    return evidence


async def metric_investigation(
    db: AsyncSession, incident_id: UUID, *, rule: str,
) -> list[Evidence]:
    database_service = DB_LATENCY_SERVICES.get(rule)
    if rule == CASCADE_RULE:
        cascade = await db.execute(
            select(MetricSnapshot, Service.name)
            .join(Service)
            .where(
                MetricSnapshot.incident_id == incident_id,
                MetricSnapshot.metric_name == CASCADE_EVIDENCE,
            )
            .order_by(MetricSnapshot.timestamp, Service.name)
            .limit(3)
        )
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service=service,
                observation=f"{row.timestamp.isoformat()}Z · {service} error rate {row.value:.1%}.",
            )
            for row, service in cascade
            if row.value is not None
        ]
    metric_name = {
        REDIS_RULE: REDIS_EVIDENCE,
        USER_UNAVAILABLE_RULE: HEALTH_EVIDENCE,
        MEMORY_RULE: MEMORY_EVIDENCE,
        POOL_RULE: POOL_EVIDENCE,
    }.get(rule, DB_LATENCY_EVIDENCE if database_service else LATENCY_EVIDENCE)
    metrics = await db.scalars(
        select(MetricSnapshot)
        .where(
            MetricSnapshot.incident_id == incident_id,
            MetricSnapshot.metric_name == metric_name,
        )
        .order_by(MetricSnapshot.timestamp, MetricSnapshot.id)
        .limit(2)
    )
    if rule == POOL_RULE:
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service="postgresql",
                observation=f"{row.timestamp.isoformat()}Z · {row.value:.0f} available PostgreSQL pool slots.",
            )
            for row in metrics
            if row.value is not None
        ]
    if rule == MEMORY_RULE:
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service="order-service",
                observation=f"{row.timestamp.isoformat()}Z · Resident memory {row.value:,.0f} bytes "
                            f"alongside request p99 {row.p99_ms} ms.",
            )
            for row in metrics
            if row.value is not None
        ]
    if rule == USER_UNAVAILABLE_RULE:
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service="user-service",
                observation=f"{row.timestamp.isoformat()}Z · User-service health check failed.",
            )
            for row in metrics
        ]
    if rule == REDIS_RULE:
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service="redis",
                observation=f"{row.timestamp.isoformat()}Z · Redis operation error rate {row.value:.1%} on order-service",
            )
            for row in metrics
            if row.value is not None
        ]
    if database_service:
        return [
            Evidence(
                id=row.id,
                kind="Metric",
                service="postgresql",
                observation=f"{row.timestamp.isoformat()}Z · PostgreSQL query p99 {row.value} ms "
                            f"alongside {database_service} request p99 {row.p99_ms} ms",
            )
            for row in metrics
        ]
    return [
        Evidence(
            id=row.id,
            kind="Metric",
            service="order-service",
            observation=f"{row.timestamp.isoformat()}Z · p99 latency {row.p99_ms} ms over "
                        f"{row.request_count} requests in {row.window_seconds}s",
        )
        for row in metrics
    ]


def _is_s1_http_5xx_entry(entry: dict[str, object], *, detected: bool) -> bool:
    if detected:
        return entry.get("status") == 500 and entry.get("error") == "injected crash"
    return entry.get("status_code") == 500


async def investigation_evidence(
    db: AsyncSession, incident_id: UUID, *, detected: bool,
) -> tuple[MetricSnapshot, LogSnapshot, list[Evidence]]:
    if detected:
        metrics = await db.scalars(
            select(MetricSnapshot)
            .where(MetricSnapshot.incident_id == incident_id)
            .order_by(MetricSnapshot.timestamp, MetricSnapshot.id)
            .limit(2)
        )
        logs = await db.scalars(
            select(LogSnapshot)
            .where(
                LogSnapshot.incident_id == incident_id,
                LogSnapshot.entries[0]["event"].as_string().is_distinct_from(
                    INCIDENT_RESOLUTION_LOG
                ),
            )
            .order_by(LogSnapshot.window_start, LogSnapshot.id)
            .limit(10)
        )
        metric_rows = list(metrics)
        log_rows = [row for row in logs if row.entries]
        if not metric_rows or not log_rows:
            raise HTTPException(status_code=409, detail="Linked investigation evidence is incomplete")
        evidence = [
            Evidence(
                id=row.id,
                kind="Metric",
                service="order-service",
                observation=f"{row.timestamp.isoformat()}Z · "
                            f"{row.error_count} of {row.request_count} requests failed "
                            f"in {row.window_seconds}s",
            )
            for row in metric_rows
        ]
        evidence.extend(
            Evidence(
                id=row.id,
                kind="Log",
                service="order-service",
                observation=f"{row.window_start.isoformat()}Z · HTTP "
                            f"{row.entries[0].get('status')} "
                            f"{row.entries[0].get('path', '')} · "
                            f"{row.entries[0].get('error') or row.message}",
            )
            for row in log_rows
        )
        matched_log = next(
            (row for row in log_rows if any(_is_s1_http_5xx_entry(entry, detected=True) for entry in row.entries)),
            log_rows[0],
        )
        return metric_rows[-1], matched_log, evidence
    return await collect_sample_evidence(db, incident_id)


def run_s1_baseline(
    metric: MetricSnapshot,
    log: LogSnapshot,
    evidence: list[Evidence],
    started: float,
    *,
    detected: bool = False,
) -> Diagnosis | None:
    matches = any(_is_s1_http_5xx_entry(entry, detected=detected) for entry in log.entries)
    if (metric.error_rate or 0) <= 0.05 or not matches:
        return None
    return Diagnosis(
        rca_mode="RCA_BASELINE",
        is_mock=False,
        root_cause_summary="Application-level HTTP 5xx spike on order-service.",
        affected_component="order-service",
        failure_type="CODE_ERROR",
        adjusted_confidence=0.70,
        evidence_used=evidence,
        suggested_investigation=[
            "Inspect order-service application errors for the failed requests.",
            "Check recent order-service deployments and compare with gateway errors.",
        ],
        analysis_duration_ms=round((perf_counter() - started) * 1000),
    )


async def get_incident_investigation(
    incident_id: UUID, db: AsyncSession, *, demo_only: bool = False,
) -> Investigation:
    detected = await db.scalar(detected_incidents().where(Incident.id == incident_id))
    latency = await db.scalar(
        select(Incident).where(
            Incident.id == incident_id, Incident.created_by_rule.in_(METRIC_RULES)
        )
    )
    sample = await db.scalar(sample_incidents().where(Incident.id == incident_id))
    if latency is not None:
        evidence = await metric_investigation(db, incident_id, rule=latency.created_by_rule or "")
    elif detected is not None or sample is not None:
        _, _, evidence = await investigation_evidence(
            db, incident_id, detected=detected is not None
        )
    else:
        if demo_only:
            raise HTTPException(status_code=404, detail="Sample incident not found")
        incident = await db.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        evidence = await collect_generic_evidence(db, incident_id)

    result = await find_diagnosis(db, incident_id)
    linked_poll_count: int | None = None
    latest_poll_at: datetime | None = None
    if detected is not None or latency is not None:
        linked_poll_count, latest_poll_at = (
            await db.execute(
                select(func.count(), func.max(MetricSnapshot.timestamp)).where(
                    MetricSnapshot.incident_id == incident_id
                )
            )
        ).one()
    return Investigation(
        evidence=evidence,
        diagnosis=Diagnosis.model_validate(result) if result else None,
        linked_poll_count=linked_poll_count,
        latest_poll_at=latest_poll_at,
    )


async def analyse_incident(
    incident_id: UUID,
    db: AsyncSession,
    request: DiagnosisRequest | None = None,
    *,
    demo_only: bool = False,
) -> Diagnosis:
    mode = request.mode if request else ProviderMode.OFFLINE
    detected = await db.scalar(
        detected_incidents().where(Incident.id == incident_id).with_for_update()
    )
    latency = (
        await db.scalar(
            select(Incident)
            .where(Incident.id == incident_id, Incident.created_by_rule.in_(METRIC_RULES))
            .with_for_update()
        )
        if detected is None
        else None
    )
    sample = (
        await db.scalar(sample_incidents().where(Incident.id == incident_id).with_for_update())
        if detected is None and latency is None
        else None
    )
    incident = detected or latency or sample
    if incident is None:
        if demo_only:
            raise HTTPException(status_code=404, detail="Sample incident not found")
        incident = await db.scalar(
            select(Incident).where(Incident.id == incident_id).with_for_update()
        )
        if incident is None:
            raise HTTPException(status_code=404, detail="Incident not found")

    result = await find_diagnosis(db, incident_id)
    if result is not None:
        saved_mode = (
            ProviderMode.MOCK
            if result.is_mock
            else ProviderMode.LIVE
            if result.rca_mode == "RCA_AI"
            else ProviderMode.OFFLINE
        )
        if saved_mode != mode:
            raise HTTPException(
                status_code=409, detail=f"Incident already has a {saved_mode} diagnosis"
            )
        return Diagnosis.model_validate(result)

    started = perf_counter()
    diagnosis: Diagnosis | None = None
    if latency is not None:
        rule = latency.created_by_rule or ""
        evidence = await metric_investigation(db, incident_id, rule=rule)
        database_service = DB_LATENCY_SERVICES.get(rule)
        baseline = METRIC_BASELINES.get(rule)
        if database_service:
            baseline = MetricBaseline(
                "postgresql",
                "RESOURCE_EXHAUSTION",
                0.82,
                f"PostgreSQL query latency is contributing to elevated {database_service} request latency.",
                f"Inspect slow {database_service} requests and compare application and database time.",
            )
        if baseline is None or len(evidence) < baseline.minimum_evidence:
            raise HTTPException(status_code=409, detail="Linked measurements are incomplete")
        if rule == CASCADE_RULE and {item.service for item in evidence} != {
            "user-service",
            "order-service",
            "api-gateway",
        }:
            raise HTTPException(status_code=409, detail="Linked cascade measurements are incomplete")
        diagnosis = Diagnosis(
            rca_mode="RCA_BASELINE",
            is_mock=False,
            root_cause_summary=baseline.summary,
            affected_component=baseline.component,
            failure_type=baseline.failure_type,
            adjusted_confidence=baseline.confidence,
            evidence_used=evidence,
            suggested_investigation=[baseline.next_step],
            analysis_duration_ms=round((perf_counter() - started) * 1000),
        )
    elif detected is not None or sample is not None:
        metric, log, evidence = await investigation_evidence(
            db, incident_id, detected=detected is not None
        )
        diagnosis = run_s1_baseline(metric, log, evidence, started, detected=detected is not None)
    else:
        evidence = await collect_generic_evidence(db, incident_id)
        if not evidence:
            raise HTTPException(
                status_code=409, detail="Linked investigation evidence is incomplete"
            )
        if mode is ProviderMode.OFFLINE:
            baseline_out = baseline_diagnosis(
                AlertContext(
                    title=incident.title,
                    alert_summary=incident.description or incident.severity,
                    affected_service=evidence[0].service,
                ),
                evidence,
            )
            by_id = {item.id: item for item in evidence}
            cited = [by_id[item_id] for item_id in baseline_out.citation_ids if item_id in by_id]
            diagnosis = Diagnosis(
                rca_mode="RCA_BASELINE",
                is_mock=False,
                root_cause_summary=baseline_out.root_cause_summary,
                affected_component=baseline_out.affected_component,
                failure_type=baseline_out.failure_type,
                adjusted_confidence=baseline_out.confidence,
                evidence_used=cited,
                suggested_investigation=baseline_out.suggested_investigation,
                analysis_duration_ms=round((perf_counter() - started) * 1000),
            )

    model_used: str | None = None
    raw_confidence: float | None = None
    if mode is not ProviderMode.OFFLINE:
        # Release DB row lock and connection while waiting on external live LLM HTTP retries.
        incident_title = incident.title
        if mode is ProviderMode.LIVE:
            await db.rollback()
        try:
            provider_result, model_used = await run_provider(mode, incident_title, evidence)
            cited = validate_citations(provider_result, evidence)
        except ProviderUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if mode is ProviderMode.LIVE:
            incident = await db.scalar(
                select(Incident).where(Incident.id == incident_id).with_for_update()
            )
            if incident is None:
                raise HTTPException(status_code=404, detail="Incident not found")
            existing = await find_diagnosis(db, incident_id)
            if existing is not None:
                saved_mode = (
                    ProviderMode.MOCK
                    if existing.is_mock
                    else ProviderMode.LIVE
                    if existing.rca_mode == "RCA_AI"
                    else ProviderMode.OFFLINE
                )
                if saved_mode != mode:
                    raise HTTPException(
                        status_code=409, detail=f"Incident already has a {saved_mode} diagnosis"
                    )
                return Diagnosis.model_validate(existing)
        raw_confidence = provider_result.confidence
        diagnosis = Diagnosis(
            rca_mode="RCA_AI",
            is_mock=mode is ProviderMode.MOCK,
            root_cause_summary=provider_result.root_cause_summary,
            affected_component=provider_result.affected_component,
            failure_type=provider_result.failure_type,
            adjusted_confidence=min(raw_confidence, 0.6) if len(cited) < 2 else raw_confidence,
            evidence_used=cited,
            suggested_investigation=provider_result.suggested_investigation,
            analysis_duration_ms=round((perf_counter() - started) * 1000),
        )
    if diagnosis is None:
        raise HTTPException(status_code=422, detail="S1 evidence did not match the baseline rule")

    output = diagnosis.model_dump(mode="json")
    analysis = RCAResult(
        incident_id=incident.id,
        **output,
        full_output=output,
        evidence_count=len(diagnosis.evidence_used),
        model_used=model_used,
        llm_confidence=raw_confidence,
    )
    db.add(analysis)
    recommendation = _recommendation_for(diagnosis)
    if recommendation is not None:
        risk, action, reason = recommendation
        await db.flush()
        db.add(
            Recommendation(
                incident_id=incident.id,
                ai_analysis_id=analysis.id,
                risk=risk,
                action=action,
                reason=reason,
            )
        )
    if incident.status in {IncidentStatus.OPEN.value, IncidentStatus.INVESTIGATING.value}:
        incident.status = IncidentStatus.ANALYSED.value
    db.add(
        IncidentEvent(
            incident_id=incident.id,
            event_type="AI_ANALYSIS_COMPLETE",
            message=f"Saved {mode.value} diagnosis",
            actor="system",
        )
    )
    await db.commit()
    return diagnosis
