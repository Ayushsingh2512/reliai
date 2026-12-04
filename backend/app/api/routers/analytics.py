from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import extract, func, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.database import get_db
from app.models.incident import Incident, IncidentStatus, Severity
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service

router = APIRouter(prefix="/analytics", tags=["analytics"], dependencies=[Depends(get_current_active_user)])
Database = Annotated[AsyncSession, Depends(get_db)]
Days = Annotated[int, Query(ge=1, le=365)]


class DailyIncidents(BaseModel):
    day: date
    count: int


class ServiceResolution(BaseModel):
    service_id: UUID
    service: str
    resolved_incidents: int
    mean_seconds: float


class ServiceIncidentDay(DailyIncidents):
    service_id: UUID
    high_or_critical: int


class SloCompliance(BaseModel):
    service_id: UUID
    service: str
    observed_windows: int
    compliant_windows: int
    success_target: float = 0.999
    p99_target_ms: int = 500


@router.get("/slo")
async def slo_compliance(db: Database, days: Days = 7) -> list[SloCompliance]:
    eligible = select(MetricSnapshot).where(
        MetricSnapshot.timestamp >= start_of_period(days),
        MetricSnapshot.metric_name == "http_metrics_window", MetricSnapshot.collection_status == "ok",
        MetricSnapshot.metric_labels["collector"].as_string() == "signal",
        MetricSnapshot.request_count > 0, MetricSnapshot.error_rate.is_not(None), MetricSnapshot.p99_ms.is_not(None),
    ).subquery()
    statement = select(
        Service.id, Service.name, func.count(eligible.c.id),
        func.count(eligible.c.id).filter(eligible.c.error_rate <= 0.001, eligible.c.p99_ms <= 500),
    ).outerjoin(eligible, eligible.c.service_id == Service.id).where(Service.is_active.is_(True)).group_by(
        Service.id, Service.name,
    ).order_by(Service.name)
    return [SloCompliance(service_id=service_id, service=name, observed_windows=count, compliant_windows=good)
            for service_id, name, count, good in await db.execute(statement)]


def start_of_period(days: int) -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)


@router.get("/incidents")
async def incident_frequency(db: Database, days: Days = 30) -> list[DailyIncidents]:
    start = start_of_period(days)
    day = func.date_trunc("day", Incident.detected_at)
    result = await db.execute(select(day, func.count()).where(
        Incident.detected_at >= start, Incident.detected_at < start + timedelta(days=days),
    ).group_by(day))
    counts = {bucket.date(): count for bucket, count in result}
    return [DailyIncidents(day=start.date() + timedelta(days=index),
                           count=counts.get(start.date() + timedelta(days=index), 0)) for index in range(days)]


@router.get("/mttr")
async def service_resolution_times(db: Database, days: Days = 30) -> list[ServiceResolution]:
    evidence = union(select(MetricSnapshot.incident_id, MetricSnapshot.service_id),
                     select(LogSnapshot.incident_id, LogSnapshot.service_id)).subquery()
    resolved = Incident.resolved_at - Incident.detected_at
    statement = select(Service.id, Service.name, func.count(), func.avg(extract("epoch", resolved))).join(
        evidence, evidence.c.service_id == Service.id,
    ).join(Incident, Incident.id == evidence.c.incident_id).where(
        Incident.status == IncidentStatus.RESOLVED.value,
        Incident.resolved_at >= start_of_period(days),
        Incident.resolved_at >= Incident.detected_at,
    ).group_by(Service.id, Service.name).order_by(Service.name)
    return [ServiceResolution(service_id=service_id, service=name, resolved_incidents=count, mean_seconds=float(mean))
            for service_id, name, count, mean in await db.execute(statement)]


@router.get("/service-incidents")
async def service_incident_frequency(db: Database, days: Days = 7) -> list[ServiceIncidentDay]:
    evidence = union(select(MetricSnapshot.incident_id, MetricSnapshot.service_id),
                     select(LogSnapshot.incident_id, LogSnapshot.service_id)).subquery()
    start = start_of_period(days)
    day = func.date_trunc("day", Incident.detected_at)
    statement = select(
        evidence.c.service_id, day, func.count(),
        func.count().filter(Incident.severity.in_((Severity.HIGH.value, Severity.CRITICAL.value))),
    ).select_from(evidence).join(Incident, Incident.id == evidence.c.incident_id).where(
        Incident.detected_at >= start, Incident.detected_at < start + timedelta(days=days),
        Incident.status != IncidentStatus.FALSE_POSITIVE.value,
    ).group_by(evidence.c.service_id, day).order_by(day, evidence.c.service_id)
    return [ServiceIncidentDay(service_id=service_id, day=bucket.date(), count=count, high_or_critical=high)
            for service_id, bucket, count, high in await db.execute(statement)]
