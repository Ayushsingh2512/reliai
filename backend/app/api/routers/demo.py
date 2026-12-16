"""Local investigation workflow using synthetic signals and the S1 baseline rule."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.config import settings
from app.core.diagnosis_provider import Evidence
from app.core.rca_service import (
    SAMPLE_RULE,
    SAMPLE_SERVICE,
    Diagnosis,
    DiagnosisRequest,
    Investigation,
    analyse_incident,
    detected_incidents,
    find_diagnosis,
    get_incident_investigation,
    run_s1_baseline,
    sample_incidents,
)
from app.database import get_db
from app.models.incident import DetectionMode, Incident, IncidentEvent, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType
from app.schemas.incident import IncidentResponse

__all__ = [
    "Diagnosis",
    "DiagnosisRequest",
    "Evidence",
    "Investigation",
    "analyse_sample",
    "find_diagnosis",
    "router",
    "run_s1_baseline",
]


def require_demo() -> None:
    if settings.environment != "development" or not settings.demo_enabled:
        raise HTTPException(status_code=404, detail="Local demo mode is disabled")


router = APIRouter(
    prefix="/demo",
    tags=["demo"],
    dependencies=[Depends(require_demo), Depends(get_current_active_user)],
)
Database = Annotated[AsyncSession, Depends(get_db)]


class SampleIncident(BaseModel):
    id: UUID


@router.get("/incidents", response_model=list[IncidentResponse])
async def list_samples(db: Database) -> list[IncidentResponse]:
    query = sample_incidents().order_by(Incident.detected_at.desc(), Incident.id).limit(100)
    return [IncidentResponse.model_validate(row) for row in (await db.scalars(query)).all()]


@router.get("/detected-incidents", response_model=list[IncidentResponse])
async def list_detected(db: Database) -> list[IncidentResponse]:
    query = detected_incidents().order_by(Incident.detected_at.desc(), Incident.id).limit(100)
    return [IncidentResponse.model_validate(row) for row in (await db.scalars(query)).all()]


@router.post("/incidents", response_model=SampleIncident, status_code=201)
async def create_sample(db: Database) -> SampleIncident:
    incident = await build_sample(db)
    await db.commit()
    return SampleIncident(id=incident.id)


async def build_sample(db: AsyncSession, *, incident_id: UUID | None = None) -> Incident:
    # Keep the synthetic service separate from the live collector's service.
    await db.execute(
        insert(Service)
        .values(name=SAMPLE_SERVICE, service_type=ServiceType.API.value)
        .on_conflict_do_nothing(index_elements=[Service.name])
    )
    service_id = (
        await db.execute(select(Service.id).where(Service.name == SAMPLE_SERVICE))
    ).scalar_one()
    timestamp = datetime.now(UTC).replace(tzinfo=None)
    incident = Incident(
        id=incident_id,
        title="S1 · Order service HTTP 500 spike",
        description="Synthetic checkout traffic shows a surge in order-service failures.",
        severity=Severity.HIGH.value,
        detection_mode=DetectionMode.THRESHOLD_ONLY.value,
        created_by_rule=SAMPLE_RULE,
        detected_at=timestamp,
    )
    incident.metric_snapshots.append(
        MetricSnapshot(
            service_id=service_id,
            timestamp=timestamp,
            metric_name="http_metrics_window",
            value=0.4,
            error_rate=0.4,
            request_count=100,
            error_count=40,
            window_seconds=60,
        )
    )
    message = "POST /orders returned HTTP 500: order processing failed"
    incident.log_snapshots.append(
        LogSnapshot(
            service_id=service_id,
            window_start=timestamp,
            window_end=timestamp,
            entries=[{"message": message, "status_code": 500}],
            entry_count=1,
            level="ERROR",
            message=message,
        )
    )
    db.add(incident)
    await db.flush()
    db.add(
        IncidentEvent(
            incident_id=incident.id,
            event_type="DETECTED",
            message="Synthetic S1 sample created",
            actor="system",
            occurred_at=timestamp.replace(tzinfo=UTC),
        )
    )
    return incident


@router.get("/incidents/{incident_id}/investigation", response_model=Investigation)
async def get_investigation(incident_id: UUID, db: Database) -> Investigation:
    return await get_incident_investigation(incident_id, db, demo_only=True)


@router.post("/incidents/{incident_id}/analysis", response_model=Diagnosis)
async def analyse_sample(
    incident_id: UUID, db: Database, request: DiagnosisRequest | None = None,
) -> Diagnosis:
    return await analyse_incident(incident_id, db, request, demo_only=True)
