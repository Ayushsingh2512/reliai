from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.deps import RoleChecker, get_current_active_user
from app.database import get_db
from app.models.incident import Incident, IncidentEvent, IncidentStatus, Severity
from app.models.signal import INCIDENT_RESOLUTION_LOG, LogSnapshot, MetricSnapshot
from app.models.topology import Service
from app.models.user import User, UserRole
from app.schemas.incident import (
    IncidentCreate,
    IncidentListResponse,
    IncidentResponse,
    IncidentUpdate,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])

require_engineer = RoleChecker([UserRole.ADMIN, UserRole.ENGINEER])


async def _get_incident_or_404(db: AsyncSession, incident_id: UUID) -> Incident:
    incident = await db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return incident


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_type: str
    message: str
    actor: str
    occurred_at: datetime
    event_metadata: dict[str, object] | None = None


@router.get("/{incident_id}/events")
async def list_events(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
) -> list[EventResponse]:
    await _get_incident_or_404(db, incident_id)
    events = await db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
                              .order_by(IncidentEvent.occurred_at, IncidentEvent.id))
    return [EventResponse.model_validate(event) for event in events]


@router.post("", response_model=IncidentResponse, status_code=status.HTTP_201_CREATED)
async def create_incident(
    incident_in: IncidentCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_engineer)],
) -> Incident:
    """Manually create an incident. Restricted to engineers and admins."""
    incident = Incident(
        title=incident_in.title,
        description=incident_in.description,
        severity=incident_in.severity.value,
        detection_mode=incident_in.detection_mode.value,
        created_by_rule=incident_in.created_by_rule,
        correlation_score=incident_in.correlation_score,
        blast_radius=incident_in.blast_radius,
    )
    if incident_in.detected_at is not None:
        incident.detected_at = incident_in.detected_at

    db.add(incident)
    await db.flush()
    db.add(IncidentEvent(incident_id=incident.id, event_type="DETECTED",
                         message="Incident recorded", actor=user.email,
                         occurred_at=incident.detected_at.replace(tzinfo=UTC)))
    await db.commit()
    await db.refresh(incident)
    return incident


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
    status_filter: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    severity: Annotated[Severity | None, Query()] = None,
    service_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    """List incidents newest-first with optional status/severity filters."""
    filters: list[ColumnElement[bool]] = []
    if status_filter is not None:
        filters.append(Incident.status == status_filter.value)
    if severity is not None:
        filters.append(Incident.severity == severity.value)
    if service_id is not None:
        filters.append(
            Incident.metric_snapshots.any(MetricSnapshot.service_id == service_id)
            | Incident.log_snapshots.any(LogSnapshot.service_id == service_id)
        )

    count_stmt = select(func.count()).select_from(Incident).where(*filters)
    total: int = (await db.execute(count_stmt)).scalar_one()

    stmt = (
        select(Incident)
        .where(*filters)
        .order_by(Incident.detected_at.desc(), Incident.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    incidents = (await db.execute(stmt)).scalars().all()

    return IncidentListResponse(
        items=[IncidentResponse.model_validate(incident) for incident in incidents],
        total=total,
        limit=limit,
        offset=offset,
    )


class IncidentSignals(BaseModel):
    metrics: list[dict[str, object]]
    logs: list[dict[str, object]]


@router.get("/{incident_id}/signals")
async def get_incident_signals(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
) -> IncidentSignals:
    await _get_incident_or_404(db, incident_id)
    metrics = await db.execute(
        select(MetricSnapshot, Service.name).join(Service).where(MetricSnapshot.incident_id == incident_id)
        .order_by(MetricSnapshot.timestamp, MetricSnapshot.id).limit(100)
    )
    logs = await db.execute(
        select(LogSnapshot, Service.name).join(Service).where(LogSnapshot.incident_id == incident_id)
        .order_by(LogSnapshot.window_start, LogSnapshot.id).limit(100)
    )
    return IncidentSignals(
        metrics=[{"id": row.id, "service_id": row.service_id, "timestamp": row.timestamp,
                  "metric_name": row.metric_name, "value": row.value, "error_rate": row.error_rate,
                  "request_count": row.request_count, "service": service, "p99_ms": row.p99_ms}
                 for row, service in metrics],
        logs=[{"id": row.id, "service_id": row.service_id, "timestamp": row.window_start,
               "level": row.level, "message": row.message, "entries": row.entries, "service": service}
              for row, service in logs],
    )


@router.get("/{incident_id}", response_model=IncidentResponse)
async def get_incident(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
) -> Incident:
    """Return a single incident."""
    return await _get_incident_or_404(db, incident_id)


@router.patch("/{incident_id}", response_model=IncidentResponse)
async def update_incident(
    incident_id: UUID,
    incident_in: IncidentUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
) -> Incident:
    """
    Update mutable incident fields.

    Comments may be posted by any authenticated user. Modifying status,
    severity, or description is restricted to engineers and admins.
    Moving an incident to RESOLVED stamps ``resolved_at``; any other status
    clears it so reopened incidents do not keep a stale resolution time.
    """
    updates = incident_in.model_dump(exclude_unset=True)
    privileged_fields = {"description", "severity", "status"}
    if privileged_fields.intersection(updates) and user.role not in {
        UserRole.ADMIN.value,
        UserRole.ENGINEER.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough privileges",
        )
    incident = await db.scalar(select(Incident).where(Incident.id == incident_id).with_for_update())
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    if "description" in updates:
        incident.description = updates["description"]

    new_severity = updates.get("severity")
    if isinstance(new_severity, Severity):
        incident.severity = new_severity.value

    new_status = updates.get("status")
    if isinstance(new_status, IncidentStatus) and new_status.value != incident.status:
        from_status = incident.status
        incident.status = new_status.value
        if new_status is IncidentStatus.RESOLVED:
            resolved_at = datetime.now(UTC).replace(tzinfo=None)
            incident.resolved_at = resolved_at
            services = await db.scalars(union(
                select(MetricSnapshot.service_id).where(MetricSnapshot.incident_id == incident.id),
                select(LogSnapshot.service_id).where(LogSnapshot.incident_id == incident.id),
            ))
            message = "Incident marked resolved"
            db.add_all([
                LogSnapshot(
                    incident_id=incident.id, service_id=service_id,
                    window_start=resolved_at, window_end=resolved_at,
                    entry_count=1, level="INFO", message=message,
                    entries=[{"event": INCIDENT_RESOLUTION_LOG, "actor": user.email, "message": message}],
                ) for service_id in services
            ])
        else:
            incident.resolved_at = None
        db.add(IncidentEvent(
            incident_id=incident.id, actor=user.email,
            event_type="RESOLVED" if new_status is IncidentStatus.RESOLVED else "STATUS_CHANGED",
            message=f"Status changed from {from_status} to {new_status.value}",
            event_metadata={"previous_status": from_status, "status": new_status.value},
        ))
    if incident_in.comment:
        db.add(IncidentEvent(incident_id=incident.id, event_type="COMMENT", message=incident_in.comment,
                             actor=user.email))

    await db.commit()
    await db.refresh(incident)
    return incident


@router.post("/{incident_id}/resolve", response_model=IncidentResponse)
async def resolve_incident(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_engineer)],
) -> Incident:
    return await update_incident(incident_id, IncidentUpdate(status=IncidentStatus.RESOLVED), db, user)


@router.delete("/{incident_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_incident(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(require_engineer)],
) -> Response:
    """Delete an incident and, via database cascade, its signals and RCA result."""
    incident = await _get_incident_or_404(db, incident_id)
    await db.delete(incident)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
