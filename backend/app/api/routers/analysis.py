from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.core.diagnosis_provider import ProviderMode
from app.core.rca_service import (
    Diagnosis,
    DiagnosisRequest,
    analyse_incident,
    find_diagnosis,
)
from app.database import get_db
from app.models.incident import Incident
from app.models.rca import RCAResult
from app.models.user import User, UserRole

router = APIRouter(prefix="/analysis", tags=["analysis"], dependencies=[Depends(get_current_active_user)])
Database = Annotated[AsyncSession, Depends(get_db)]


def _require_operator_for_live(mode: ProviderMode, user: User) -> None:
    if mode is ProviderMode.LIVE and user.role not in {UserRole.ADMIN.value, UserRole.ENGINEER.value}:
        raise HTTPException(
            status_code=403,
            detail="Engineer or admin role required for live AI diagnosis",
        )


@router.post("/{incident_id}", response_model=Diagnosis)
async def run_analysis(
    incident_id: UUID,
    db: Database,
    user: Annotated[User, Depends(get_current_active_user)],
    request: DiagnosisRequest | None = None,
) -> Diagnosis:
    mode = request.mode if request else ProviderMode.OFFLINE
    _require_operator_for_live(mode, user)
    return await analyse_incident(incident_id, db, request)


@router.post("/{incident_id}/trigger", status_code=202)
async def queue_diagnosis(
    incident_id: UUID,
    db: Database,
    user: Annotated[User, Depends(get_current_active_user)],
    mode: ProviderMode = ProviderMode.OFFLINE,
) -> dict[str, str]:
    from kombu.exceptions import OperationalError

    from app.tasks import celery_app

    _require_operator_for_live(mode, user)
    if not await db.scalar(select(Incident.id).where(Incident.id == incident_id)):
        raise HTTPException(status_code=404, detail="Incident not found")
    try:
        job = await run_in_threadpool(celery_app.send_task, "reliai.run_diagnosis",
                                      args=[str(incident_id), mode.value])
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="Diagnosis queue is unavailable") from exc
    return {"incident_id": str(incident_id), "task_id": str(job.id)}


class SavedAnalysis(BaseModel):
    incident_id: UUID
    title: str
    saved_at: datetime
    rca_mode: str | None
    is_mock: bool
    adjusted_confidence: float | None
    analysis_duration_ms: int | None


class AnalysisDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rca_mode: str | None
    is_mock: bool
    root_cause_summary: str
    affected_component: str | None
    failure_type: str | None
    adjusted_confidence: float | None
    analysis_duration_ms: int | None
    evidence_used: list[dict[str, object]]
    suggested_investigation: list[str] | None


@router.get("")
async def list_analyses(db: Database, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> list[SavedAnalysis]:
    results = await db.execute(select(RCAResult, Incident.title).join(Incident, Incident.id == RCAResult.incident_id)
                               .order_by(RCAResult.created_at.desc(), RCAResult.id).limit(limit))
    return [SavedAnalysis(incident_id=row.incident_id, title=title, saved_at=row.created_at,
                          rca_mode=row.rca_mode, is_mock=row.is_mock, adjusted_confidence=row.adjusted_confidence,
                          analysis_duration_ms=row.analysis_duration_ms) for row, title in results]


@router.get("/{incident_id}")
async def read_analysis(incident_id: UUID, db: Database) -> AnalysisDetail:
    analysis = await find_diagnosis(db, incident_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Saved diagnosis not found")
    return AnalysisDetail.model_validate(analysis)


@router.get("/{incident_id}/evidence")
async def read_analysis_evidence(incident_id: UUID, db: Database) -> list[dict[str, object]]:
    return (await read_analysis(incident_id, db)).evidence_used
