from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.deps import RoleChecker, get_current_active_user
from app.database import get_db
from app.models.incident import Incident, IncidentStatus, Severity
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


@router.post("", response_model=IncidentResponse, status_code=status.HTTP_201_CREATED)
async def create_incident(
    incident_in: IncidentCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(require_engineer)],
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
    await db.commit()
    await db.refresh(incident)
    return incident


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
    status_filter: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    severity: Annotated[Severity | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    """List incidents newest-first with optional status/severity filters."""
    filters: list[ColumnElement[bool]] = []
    if status_filter is not None:
        filters.append(Incident.status == status_filter.value)
    if severity is not None:
        filters.append(Incident.severity == severity.value)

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
    _user: Annotated[User, Depends(get_current_active_user)],
) -> Incident:
    """
    Update mutable incident fields.

    Moving an incident to RESOLVED stamps ``resolved_at``; any other status
    clears it so reopened incidents do not keep a stale resolution time.
    """
    incident = await _get_incident_or_404(db, incident_id)
    updates = incident_in.model_dump(exclude_unset=True)

    if "description" in updates:
        incident.description = updates["description"]

    new_severity = updates.get("severity")
    if isinstance(new_severity, Severity):
        incident.severity = new_severity.value

    new_status = updates.get("status")
    if isinstance(new_status, IncidentStatus):
        incident.status = new_status.value
        if new_status is IncidentStatus.RESOLVED:
            incident.resolved_at = datetime.now(UTC).replace(tzinfo=None)
        else:
            incident.resolved_at = None

    await db.commit()
    await db.refresh(incident)
    return incident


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
