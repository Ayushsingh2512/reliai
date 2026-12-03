"""Local investigation workflow using synthetic signals and the S1 baseline rule."""

from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.config import settings
from app.core.detection import HTTP_5XX_RULE
from app.core.diagnosis_provider import (
    Evidence,
    ProviderDiagnosis,
    ProviderMode,
    ProviderUnavailable,
    run_provider,
    validate_citations,
)
from app.database import get_db
from app.models.incident import DetectionMode, Incident, IncidentEvent, IncidentStatus, Severity
from app.models.rca import RCAResult
from app.models.remediation import Recommendation
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType
from app.schemas.incident import IncidentResponse

SAMPLE_RULE = "demo_s1_http_5xx"
SAMPLE_SERVICE = "demo-s1-order-service"


def require_demo() -> None:
    if settings.environment != "development" or not settings.demo_enabled:
        raise HTTPException(status_code=404, detail="Local demo mode is disabled")


router = APIRouter(
    prefix="/demo", tags=["demo"],
    dependencies=[Depends(require_demo), Depends(get_current_active_user)],
)
Database = Annotated[AsyncSession, Depends(get_db)]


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


class SampleIncident(BaseModel):
    id: UUID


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


@router.get("/incidents", response_model=list[IncidentResponse])
async def list_samples(db: Database) -> list[IncidentResponse]:
    query = sample_incidents().order_by(Incident.detected_at.desc(), Incident.id).limit(100)
    return [IncidentResponse.model_validate(row) for row in (await db.scalars(query)).all()]


def detected_incidents() -> Select[Incident]:
    return select(Incident).where(
        Incident.created_by_rule == HTTP_5XX_RULE,
        Incident.metric_snapshots.any(
            MetricSnapshot.service_id.in_(select(Service.id).where(Service.name == "order-service"))
        ),
    )


@router.get("/detected-incidents", response_model=list[IncidentResponse])
async def list_detected(db: Database) -> list[IncidentResponse]:
    query = detected_incidents().order_by(Incident.detected_at.desc(), Incident.id).limit(100)
    return [IncidentResponse.model_validate(row) for row in (await db.scalars(query)).all()]


@router.post("/incidents", response_model=SampleIncident, status_code=201)
async def create_sample(db: Database) -> SampleIncident:
    # Keep the synthetic service separate from the live collector's service.
    await db.execute(
        insert(Service).values(name=SAMPLE_SERVICE, service_type=ServiceType.API.value)
        .on_conflict_do_nothing(index_elements=[Service.name])
    )
    service_id = (await db.execute(
        select(Service.id).where(Service.name == SAMPLE_SERVICE)
    )).scalar_one()
    timestamp = datetime.now(UTC).replace(tzinfo=None)
    incident = Incident(
        title="S1 · Order service HTTP 500 spike",
        description="Synthetic checkout traffic shows a surge in order-service failures.",
        severity=Severity.HIGH.value,
        detection_mode=DetectionMode.THRESHOLD_ONLY.value,
        created_by_rule=SAMPLE_RULE,
        detected_at=timestamp,
    )
    incident.metric_snapshots.append(MetricSnapshot(
        service_id=service_id, timestamp=timestamp, metric_name="http_metrics_window",
        value=0.4, error_rate=0.4, request_count=100, error_count=40, window_seconds=60,
    ))
    message = "POST /orders returned HTTP 500: order processing failed"
    incident.log_snapshots.append(LogSnapshot(
        service_id=service_id, window_start=timestamp, window_end=timestamp,
        entries=[{"message": message, "status_code": 500}], entry_count=1,
        level="ERROR", message=message,
    ))
    db.add(incident)
    await db.flush()
    db.add(IncidentEvent(incident_id=incident.id, event_type="DETECTED", message="Synthetic S1 sample created",
                         actor="system", occurred_at=timestamp.replace(tzinfo=UTC)))
    await db.commit()
    return SampleIncident(id=incident.id)


async def load_sample(db: Database, incident_id: UUID, *, lock: bool = False) -> Incident:
    statement = sample_incidents().where(Incident.id == incident_id)
    if lock:
        statement = statement.with_for_update()
    incident = (await db.execute(statement)).scalar_one_or_none()
    if incident is None:
        raise HTTPException(status_code=404, detail="Sample incident not found")
    return incident


async def collect_evidence(
    db: Database, incident_id: UUID,
) -> tuple[MetricSnapshot, LogSnapshot, list[Evidence]]:
    metric = (await db.execute(
        select(MetricSnapshot).where(MetricSnapshot.incident_id == incident_id)
    )).scalar_one()
    log = (await db.execute(
        select(LogSnapshot).where(LogSnapshot.incident_id == incident_id)
    )).scalar_one()
    return metric, log, [
        Evidence(
            id=metric.id, kind="Metric", service="order-service",
            observation=f"{metric.error_count} of {metric.request_count} requests failed "
                        f"in {metric.window_seconds}s",
        ),
        Evidence(
            id=log.id, kind="Log", service="order-service",
            observation=log.message or "No log message",
        ),
    ]


async def find_diagnosis(db: Database, incident_id: UUID) -> RCAResult | None:
    return (await db.execute(
        select(RCAResult).where(RCAResult.incident_id == incident_id)
    )).scalar_one_or_none()


async def investigation_evidence(
    db: Database, incident_id: UUID, *, detected: bool,
) -> tuple[MetricSnapshot, LogSnapshot, list[Evidence]]:
    if detected:
        metrics = await db.scalars(
            select(MetricSnapshot).where(MetricSnapshot.incident_id == incident_id)
            .order_by(MetricSnapshot.timestamp, MetricSnapshot.id).limit(2)
        )
        logs = await db.scalars(
            select(LogSnapshot).where(LogSnapshot.incident_id == incident_id)
            .order_by(LogSnapshot.window_start, LogSnapshot.id).limit(10)
        )
        metric_rows = list(metrics)
        log_rows = [row for row in logs if row.entries]
        if not metric_rows or not log_rows:
            raise HTTPException(status_code=409, detail="Linked investigation evidence is incomplete")
        evidence = [
            Evidence(
                id=row.id, kind="Metric", service="order-service",
                observation=f"{row.timestamp.isoformat()}Z · "
                            f"{row.error_count} of {row.request_count} requests failed "
                            f"in {row.window_seconds}s",
            ) for row in metric_rows
        ]
        evidence.extend(
            Evidence(
                id=row.id, kind="Log", service="order-service",
                observation=f"{row.window_start.isoformat()}Z · HTTP "
                            f"{row.entries[0].get('status')} "
                            f"{row.entries[0].get('path', '')} · "
                            f"{row.entries[0].get('error') or row.message}",
            ) for row in log_rows
        )
        return metric_rows[-1], log_rows[0], evidence
    return await collect_evidence(db, incident_id)


@router.get("/incidents/{incident_id}/investigation", response_model=Investigation)
async def get_investigation(incident_id: UUID, db: Database) -> Investigation:
    detected = await db.scalar(detected_incidents().where(Incident.id == incident_id))
    if detected is None:
        await load_sample(db, incident_id)
    _, _, evidence = await investigation_evidence(db, incident_id, detected=detected is not None)
    result = await find_diagnosis(db, incident_id)
    linked_poll_count, latest_poll_at = (None, None)
    if detected is not None:
        linked_poll_count, latest_poll_at = (await db.execute(
            select(func.count(), func.max(MetricSnapshot.timestamp))
            .where(MetricSnapshot.incident_id == incident_id)
        )).one()
    return Investigation(
        evidence=evidence, diagnosis=Diagnosis.model_validate(result) if result else None,
        linked_poll_count=linked_poll_count, latest_poll_at=latest_poll_at,
    )


def run_s1_baseline(
    metric: MetricSnapshot, log: LogSnapshot, evidence: list[Evidence], started: float,
    *, detected: bool = False,
) -> Diagnosis | None:
    # The controlled crash provides independent evidence of an application fault.
    # A generic 5xx can also be an infrastructure failure.
    matches = any(
        entry.get("status") == 500 and entry.get("error") == "injected crash"
        if detected else entry.get("status_code") == 500
        for entry in log.entries
    )
    if (metric.error_rate or 0) <= 0.05 or not matches:
        return None
    return Diagnosis(
        rca_mode="RCA_BASELINE", is_mock=False,
        root_cause_summary="Application-level HTTP 5xx spike on order-service.",
        affected_component="order-service", failure_type="CODE_ERROR",
        adjusted_confidence=0.70, evidence_used=evidence,
        suggested_investigation=[
            "Inspect order-service application errors for the failed requests.",
            "Check recent order-service deployments and compare with gateway errors.",
        ],
        analysis_duration_ms=round((perf_counter() - started) * 1000),
    )


@router.post("/incidents/{incident_id}/analysis", response_model=Diagnosis)
async def analyse_sample(
    incident_id: UUID, db: Database, request: DiagnosisRequest | None = None,
) -> Diagnosis:
    mode = request.mode if request else ProviderMode.OFFLINE
    detected = await db.scalar(
        detected_incidents().where(Incident.id == incident_id).with_for_update()
    )
    incident = detected if detected is not None else await load_sample(db, incident_id, lock=True)
    result = await find_diagnosis(db, incident_id)
    if result is not None:
        saved_mode = (ProviderMode.MOCK if result.is_mock else
                      ProviderMode.LIVE if result.rca_mode == "RCA_AI" else ProviderMode.OFFLINE)
        if saved_mode != mode:
            raise HTTPException(status_code=409, detail=f"Incident already has a {saved_mode} diagnosis")
        return Diagnosis.model_validate(result)

    started = perf_counter()
    metric, log, evidence = await investigation_evidence(db, incident_id, detected=detected is not None)
    diagnosis = run_s1_baseline(metric, log, evidence, started, detected=detected is not None)
    model_used = None
    raw_confidence = None
    if mode is not ProviderMode.OFFLINE:
        fixture = ProviderDiagnosis(
            root_cause_summary=diagnosis.root_cause_summary,
            affected_component="order-service",
            failure_type="CODE_ERROR",
            confidence=0.70,
            citation_ids=[item.id for item in diagnosis.evidence_used],
            suggested_investigation=diagnosis.suggested_investigation,
        ) if diagnosis else None
        try:
            provider_result, model_used = await run_provider(mode, incident.title, evidence, fixture)
            cited = validate_citations(provider_result, evidence)
        except ProviderUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        raw_confidence = provider_result.confidence
        diagnosis = Diagnosis(
            rca_mode="RCA_AI", is_mock=mode is ProviderMode.MOCK,
            root_cause_summary=provider_result.root_cause_summary,
            affected_component=provider_result.affected_component, failure_type=provider_result.failure_type,
            adjusted_confidence=min(raw_confidence, 0.6) if len(cited) < 2 else raw_confidence,
            evidence_used=cited, suggested_investigation=provider_result.suggested_investigation,
            analysis_duration_ms=round((perf_counter() - started) * 1000),
        )
    if diagnosis is None:
        raise HTTPException(status_code=422, detail="S1 evidence did not match the baseline rule")

    output = diagnosis.model_dump(mode="json")
    analysis = RCAResult(
        incident_id=incident.id, **output, full_output=output,
        evidence_count=len(diagnosis.evidence_used), model_used=model_used, llm_confidence=raw_confidence,
    )
    db.add(analysis)
    if diagnosis.failure_type == "CODE_ERROR" and diagnosis.affected_component == "order-service":
        await db.flush()
        db.add(Recommendation(
            incident_id=incident.id, ai_analysis_id=analysis.id, risk="LOW",
            action="Review the recent order-service deployment and reproduce the error in a test environment.",
            reason="The diagnosis linked application errors to failed order-service requests.",
        ))
    if incident.status in {IncidentStatus.OPEN.value, IncidentStatus.INVESTIGATING.value}:
        incident.status = IncidentStatus.ANALYSED.value
    db.add(IncidentEvent(incident_id=incident.id, event_type="AI_ANALYSIS_COMPLETE",
                         message=f"Saved {mode.value} diagnosis", actor="system"))
    await db.commit()
    return diagnosis
