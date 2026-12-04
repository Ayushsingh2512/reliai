"""Read APIs for ingested signals (Phase 4)."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.core.detection import DERIVED_METRICS, POOL_EVIDENCE
from app.database import get_db
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service
from app.models.user import User
from app.schemas.signal import (
    LogSnapshotListResponse,
    LogSnapshotResponse,
    MetricSnapshotListResponse,
    MetricSnapshotResponse,
)

router = APIRouter(prefix="/services", tags=["signals"])


def _as_naive_utc(value: datetime) -> datetime:
    """Match the naive-UTC convention used by the signal tables."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


async def resolve_service(db: AsyncSession, identifier: str) -> Service:
    """Resolve a service by UUID or by name, so demos can use either."""
    service: Service | None = None
    try:
        service = await db.get(Service, UUID(identifier))
    except ValueError:
        service = None

    if service is None:
        service = (
            await db.execute(select(Service).where(Service.name == identifier))
        ).scalar_one_or_none()

    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Service not found"
        )
    return service


@router.get("/{service_id}/metrics", response_model=MetricSnapshotListResponse)
async def list_service_metrics(
    service_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> MetricSnapshotListResponse:
    """Recent metric snapshots for a service, newest first."""
    service = await resolve_service(db, service_id)

    stmt = select(MetricSnapshot).where(
        MetricSnapshot.service_id == service.id, MetricSnapshot.metric_name.not_in(DERIVED_METRICS),
    )
    if since is not None:
        stmt = stmt.where(MetricSnapshot.timestamp >= _as_naive_utc(since))
    stmt = stmt.order_by(
        MetricSnapshot.timestamp.desc(), MetricSnapshot.id.desc()
    ).limit(limit)

    rows = (await db.execute(stmt)).scalars().all()
    return MetricSnapshotListResponse(
        service_id=service.id,
        service=service.name,
        count=len(rows),
        limit=limit,
        items=[
            MetricSnapshotResponse(
                id=row.id,
                service_id=row.service_id,
                collected_at=row.timestamp,
                window_seconds=row.window_seconds,
                request_count=row.request_count,
                error_count=row.error_count,
                error_rate=row.error_rate,
                p50_ms=row.p50_ms,
                p95_ms=row.p95_ms,
                p99_ms=row.p99_ms,
                db_connection_pool_available=_available_pool(row),
                collection_status=row.collection_status,
                error_message=row.error_message,
            )
            for row in rows
        ],
    )


def _available_pool(row: MetricSnapshot) -> int | None:
    available = (row.metric_labels or {}).get(POOL_EVIDENCE)
    return available if type(available) is int else None


@router.get("/{service_id}/logs", response_model=LogSnapshotListResponse)
async def list_service_logs(
    service_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: Annotated[User, Depends(get_current_active_user)],
    since: Annotated[datetime | None, Query()] = None,
    level: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> LogSnapshotListResponse:
    """Recent stored log lines for a service, newest first."""
    service = await resolve_service(db, service_id)

    stmt = select(LogSnapshot).where(LogSnapshot.service_id == service.id)
    if since is not None:
        stmt = stmt.where(LogSnapshot.window_start >= _as_naive_utc(since))
    if level is not None:
        stmt = stmt.where(LogSnapshot.level == level.upper())
    stmt = stmt.order_by(
        LogSnapshot.window_start.desc(), LogSnapshot.id.desc()
    ).limit(limit)

    rows = (await db.execute(stmt)).scalars().all()
    items: list[LogSnapshotResponse] = []
    for row in rows:
        entry = row.entries[0] if row.entries else {}
        items.append(
            LogSnapshotResponse(
                id=row.id,
                service_id=row.service_id,
                timestamp=row.window_start,
                level=row.level,
                message=row.message,
                is_slow=bool(entry.get("slow")),
                entry=entry,
            )
        )

    return LogSnapshotListResponse(
        service_id=service.id,
        service=service.name,
        count=len(items),
        limit=limit,
        items=items,
    )
