"""Read-only experimentation endpoints for authenticated local studies."""

import json
from datetime import UTC, timedelta
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.config import settings
from app.models.user import User, UserRole
from app.core.detection import (
    DB_LATENCY_EVIDENCE,
    POOL_EVIDENCE,
    REDIS_EVIDENCE,
    USER_DEPENDENCY_RATE,
)
from app.core.diagnosis_provider import Evidence, ProviderUnavailable, request_live_provider
from app.core.study_detection import STUDY_METRICS, metric_value
from app.core.study_rca import AgentReply, AlertContext, StudyDiagnosis, StudyRcaMode, run_study_rca
from app.database import get_db
from app.models.incident import Incident, IncidentEvent
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceDependency
from app.models.trace import TraceSpan

router = APIRouter(prefix="/experiments", tags=["experiments"], dependencies=[Depends(get_current_active_user)])
Database = Annotated[AsyncSession, Depends(get_db)]


class StudyRequest(BaseModel):
    mode: StudyRcaMode
    provider: Literal["mock", "live"] = "mock"


class ExperimentResult(BaseModel):
    file: str
    status: str
    scenario: str
    mode: str
    repetition: int
    formal_study: bool
    detection_ms: int | None = None


@router.get("")
def list_experiments() -> list[ExperimentResult]:
    if not settings.experiment_results_directory:
        return []
    directory = Path(settings.experiment_results_directory)
    if not directory.is_dir():
        return []
    results = []
    for path in sorted(directory.glob("*.jsonl")):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open(encoding="utf-8-sig") as source:
            for line in source:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "detection":
                    continue
                status = row.get("status")
                scenario = row.get("scenario")
                mode = row.get("mode")
                repetition = row.get("repetition")
                if not (
                    isinstance(status, str)
                    and isinstance(scenario, str)
                    and isinstance(mode, str)
                    and type(repetition) is int
                ):
                    continue
                measurement = row.get("measurement")
                detection_ms = (
                    measurement.get("detection_ms") if isinstance(measurement, dict) else None
                )
                results.append(ExperimentResult(
                    file=path.name, status=status, scenario=scenario, mode=mode,
                    repetition=repetition, formal_study=bool(row.get("formal_study", False)),
                    detection_ms=detection_ms if type(detection_ms) is int else None,
                ))
    return results[-200:]


async def study_evidence(db: AsyncSession, incident: Incident) -> tuple[AlertContext, list[Evidence]]:
    rows = (await db.execute(select(MetricSnapshot, Service).join(Service).where(
        MetricSnapshot.incident_id == incident.id,
    ).order_by(MetricSnapshot.timestamp, MetricSnapshot.id).limit(30))).all()
    if not rows:
        raise HTTPException(status_code=409, detail="Study incident has no measured service")
    services = {service.id: service.name for _, service in rows}
    alert = AlertContext(title=incident.title, alert_summary=incident.description or incident.severity,
                         affected_service=rows[0][1].name)
    supporting_metrics = {
        DB_LATENCY_EVIDENCE: "postgresql", POOL_EVIDENCE: "postgresql", REDIS_EVIDENCE: "redis",
        USER_DEPENDENCY_RATE: "user-service",
    }
    evidence: list[Evidence] = []
    source_ids = {
        UUID(value) for row, _ in rows
        if isinstance(value := (row.metric_labels or {}).get("source_snapshot_id"), str)
    }
    start = incident.detected_at - timedelta(seconds=settings.correlation_window_seconds)
    # Capture adjacent or concurrently affected services at the same cutoff for every RCA condition.
    observed = (await db.scalars(select(MetricSnapshot).where(
        MetricSnapshot.timestamp.between(start, incident.detected_at),
        MetricSnapshot.incident_id.is_(None),
        MetricSnapshot.metric_labels["collector"].as_string().in_(("signal", "study-peer")),
    ).distinct(MetricSnapshot.service_id).order_by(
        MetricSnapshot.service_id, MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc(),
    ))).all()
    observed_names = {service.id: service.name for service in await db.scalars(
        select(Service).where(Service.id.in_([row.service_id for row in observed]))
    )}
    services.update(observed_names)
    source_ids.update(row.id for row in observed)
    # Place linked and supporting metrics before generic observed series so bounded agent views retain causal signals.
    evidence.extend(
        Evidence(id=row.id, kind="Metric", service=supporting_metrics.get(row.metric_name, service.name),
                 observation=f"{row.timestamp.isoformat()} {row.metric_name} = {row.value}")
        for row, service in rows
    )
    if source_ids:
        for source in await db.scalars(select(MetricSnapshot).where(
            MetricSnapshot.id.in_(source_ids), MetricSnapshot.service_id.in_(services),
        ).order_by(MetricSnapshot.timestamp, MetricSnapshot.id)):
            for metric, component in supporting_metrics.items():
                value = (source.metric_labels or {}).get(metric)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    evidence.append(Evidence(
                        id=uuid5(NAMESPACE_URL, f"{source.id}/{metric}"), kind="Metric", service=component,
                        observation=f"{source.timestamp.isoformat()} {metric} = {value}",
                    ))
    linked_metrics = {(service.id, row.metric_name) for row, service in rows}
    for snapshot in observed:
        for metric in STUDY_METRICS:
            value = metric_value(snapshot, metric)
            if metric in supporting_metrics or (snapshot.service_id, metric) in linked_metrics or value is None:
                continue
            evidence.append(Evidence(
                id=uuid5(NAMESPACE_URL, f"{snapshot.id}/{metric}"), kind="Metric",
                service=services[snapshot.service_id], observation=f"{snapshot.timestamp.isoformat()} {metric} = {value}",
            ))
    logs = (await db.scalars(select(LogSnapshot).where(
        LogSnapshot.service_id.in_(services), LogSnapshot.window_start.between(start, incident.detected_at),
        LogSnapshot.level == "ERROR",
    ).order_by(LogSnapshot.window_start.desc(), LogSnapshot.id).limit(12))).all()
    evidence.extend(Evidence(id=row.id, kind="Log", service=services[row.service_id],
                             observation=str(row.entries[:1])[:1000]) for row in logs)
    traces = (await db.scalars(select(TraceSpan).where(
        TraceSpan.service.in_(services.values()),
        TraceSpan.started_at.between(start.replace(tzinfo=UTC), incident.detected_at.replace(tzinfo=UTC)),
    ).order_by(TraceSpan.duration_ms.desc(), TraceSpan.span_id).limit(12))).all()
    evidence.extend(Evidence(id=uuid5(NAMESPACE_URL, f"{row.trace_id}/{row.span_id}"), kind="Trace", service=row.service,
                             observation=f"{row.operation} took {row.duration_ms} ms") for row in traces)
    events = (await db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == incident.id)
                              .order_by(IncidentEvent.occurred_at, IncidentEvent.id).limit(12))).all()
    evidence.extend(Evidence(id=row.id, kind="Timeline", service=alert.affected_service,
                             observation=f"{row.occurred_at.isoformat()} {row.event_type}") for row in events)
    edges = (await db.scalars(select(ServiceDependency).where(or_(
        ServiceDependency.source_service_id.in_(services), ServiceDependency.target_service_id.in_(services),
    )).order_by(ServiceDependency.id).limit(12))).all()
    neighbours = {service.id: service.name for service in await db.scalars(select(Service).where(Service.id.in_({
        service_id for edge in edges for service_id in (edge.source_service_id, edge.target_service_id)
    })))}
    evidence.extend(Evidence(
        id=edge.id, kind="Dependency", service=neighbours[edge.source_service_id],
        observation=f"{neighbours[edge.source_service_id]} depends on {neighbours[edge.target_service_id]}",
    ) for edge in edges)
    return alert, evidence


@router.get("/incidents/{incident_id}/context")
async def read_study_context(incident_id: UUID, db: Database) -> dict[str, object]:
    if not settings.formal_detection_study:
        raise HTTPException(status_code=404, detail="Comparative study is disabled")
    incident = await db.get(Incident, incident_id)
    if incident is None or not (incident.created_by_rule or "").startswith("study_"):
        raise HTTPException(status_code=404, detail="Study incident not found")
    alert, evidence = await study_evidence(db, incident)
    return {"alert": alert, "evidence": evidence}


@router.post("/incidents/{incident_id}/analysis")
async def evaluate_study_diagnosis(
    incident_id: UUID,
    request: StudyRequest,
    db: Database,
    user: Annotated[User, Depends(get_current_active_user)],
) -> dict[str, object]:
    if request.provider == "live" and user.role not in {UserRole.ADMIN.value, UserRole.ENGINEER.value}:
        raise HTTPException(
            status_code=403,
            detail="Engineer or admin role required for live AI study evaluation",
        )
    if not settings.formal_detection_study:
        raise HTTPException(status_code=404, detail="Comparative study is disabled")
    incident = await db.get(Incident, incident_id)
    if incident is None or not (incident.created_by_rule or "").startswith("study_"):
        raise HTTPException(status_code=404, detail="Study incident not found")
    is_mock = request.provider == "mock" and request.mode is not StudyRcaMode.BASELINE
    if is_mock and not settings.ai_mock_mode:
        raise HTTPException(status_code=503, detail="Mock provider is disabled")

    alert, evidence = await study_evidence(db, incident)
    calls = 0

    async def mock(_prompt: str, output: type[BaseModel]) -> BaseModel:
        nonlocal calls
        calls += 1
        if output is AgentReply and calls == 1:
            return AgentReply(read="metrics")
        citations = [] if request.mode is StudyRcaMode.NO_EVIDENCE else [evidence[0].id]
        result = StudyDiagnosis(
            affected_component=alert.affected_service, root_cause_summary="The mock provider reports an unknown cause.",
            failure_type="UNKNOWN", confidence=0.3, citation_ids=citations,
            suggested_investigation=["Inspect the affected service and record corroborating measurements."],
        )
        return AgentReply(diagnosis=result) if output is AgentReply else result

    started = perf_counter()
    total_budget = (
        settings.rca_agent_max_iterations * settings.llm_timeout_seconds
        if request.mode is StudyRcaMode.AGENT
        else settings.llm_timeout_seconds
    )
    try:
        result, citations, tool_calls = await run_study_rca(
            request.mode, alert, evidence, mock if request.provider == "mock" else request_live_provider,
            timeout_seconds=total_budget, max_tool_calls=settings.rca_agent_max_tool_calls,
            max_iterations=settings.rca_agent_max_iterations,
        )
    except ProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"incident_id": incident.id, "rca_mode": request.mode, "is_mock": is_mock,
            "model_used": None if request.mode is StudyRcaMode.BASELINE else "mock" if is_mock else settings.llm_model,
            "diagnosis": result, "evidence_used": citations, "tool_calls": tool_calls,
            "analysis_duration_ms": round((perf_counter() - started) * 1000)}
