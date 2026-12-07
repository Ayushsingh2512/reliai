import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, require_ingest_key
from app.api.routers.signals import resolve_service
from app.config import settings
from app.core.ingestion.log_buffer import BufferedLog, append_logs, open_log_buffer, recent_logs
from app.database import get_db
from app.models.signal import LogSnapshot

router = APIRouter(tags=["logs"])
Database = Annotated[AsyncSession, Depends(get_db)]
logger = logging.getLogger(__name__)


class LogBatch(BaseModel):
    service: str = Field(min_length=1, max_length=100)
    entries: list[BufferedLog] = Field(min_length=1, max_length=200)


class LogLine(BaseModel):
    id: UUID
    timestamp: datetime
    level: str | None
    message: str | None
    source: str


class LogQueryResponse(BaseModel):
    items: list[LogLine]
    buffer_available: bool


@router.post("/ingest/v1/logs", status_code=202, dependencies=[Depends(require_ingest_key)])
async def ingest_logs(payload: LogBatch, db: Database) -> dict[str, int]:
    service = await resolve_service(db, payload.service)
    if not settings.redis_url:
        raise HTTPException(status_code=503, detail="Redis log ingestion is disabled")
    try:
        async with open_log_buffer(settings.redis_url) as cache:
            return {"accepted": await append_logs(cache, service.id, payload.entries)}
    except RedisError as exc:
        logger.warning("Redis log ingestion failed for %s (%s)", service.name, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Redis log buffer unavailable") from exc


@router.get("/api/v1/logs", dependencies=[Depends(get_current_active_user)])
async def query_logs(
    db: Database,
    service: str,
    level: str | None = None,
    since: AwareDatetime | None = None,
    query: Annotated[str, Query(max_length=150)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> LogQueryResponse:
    node = await resolve_service(db, service)
    statement = select(LogSnapshot).where(LogSnapshot.service_id == node.id)
    if level:
        statement = statement.where(LogSnapshot.level == level.upper())
    if since:
        statement = statement.where(LogSnapshot.window_start >= since.astimezone(UTC).replace(tzinfo=None))
    if query:
        statement = statement.where(LogSnapshot.message.icontains(query, autoescape=True))
    snapshots = await db.scalars(statement.order_by(LogSnapshot.window_start.desc(), LogSnapshot.id).limit(limit))
    lines = {row.id: LogLine(id=row.id, timestamp=row.window_start.replace(tzinfo=UTC), level=row.level,
                             message=row.message, source="postgresql") for row in snapshots}
    seen_fingerprints = {(line.timestamp, line.level or "", line.message or "") for line in lines.values()}
    available = False
    if settings.redis_url:
        try:
            async with open_log_buffer(settings.redis_url) as cache:
                for entry in await recent_logs(cache, node.id):
                    fingerprint = (entry.timestamp, entry.level, entry.message)
                    if ((not level or entry.level == level.upper()) and (not since or entry.timestamp >= since)
                            and query.casefold() in entry.message.casefold()
                            and fingerprint not in seen_fingerprints):
                        lines.setdefault(entry.id, LogLine(id=entry.id, timestamp=entry.timestamp,
                                                           level=entry.level, message=entry.message, source="redis"))
                        seen_fingerprints.add(fingerprint)
                available = True
        except RedisError as exc:
            logger.warning("Redis logs unavailable for %s (%s)", node.name, type(exc).__name__)
    return LogQueryResponse(items=sorted(lines.values(), key=lambda line: (line.timestamp, line.id), reverse=True)[:limit],
                            buffer_available=available)
