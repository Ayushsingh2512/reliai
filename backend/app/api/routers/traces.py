"""Receive OTLP/HTTP JSON and expose stored trace references to signed-in users."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, require_ingest_key
from app.database import get_db
from app.models.trace import TraceSpan

router = APIRouter(tags=["traces"])
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
SpanId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
TimestampNs = Annotated[int, Field(ge=0, le=9_223_372_036_854_775_807)]
Database = Annotated[AsyncSession, Depends(get_db)]


class _Span(BaseModel):
    traceId: TraceId
    spanId: SpanId
    parentSpanId: SpanId | None = None
    name: str = Field(max_length=255)
    startTimeUnixNano: TimestampNs
    endTimeUnixNano: TimestampNs

    @field_validator("parentSpanId", mode="before")
    @classmethod
    def empty_parent_is_root(cls, value: Any) -> Any:
        return None if value == "" else value


class _Scope(BaseModel):
    spans: list[_Span] = Field(default_factory=list, max_length=5000)


class _Attribute(BaseModel):
    key: str = Field(max_length=128)
    value: dict[str, object]


class _Resource(BaseModel):
    attributes: list[_Attribute] = Field(default_factory=list, max_length=128)


class _ResourceSpans(BaseModel):
    resource: _Resource = Field(default_factory=_Resource)
    scopeSpans: list[_Scope] = Field(default_factory=list, max_length=100)


class TraceBatch(BaseModel):
    resourceSpans: list[_ResourceSpans] = Field(default_factory=list, max_length=100)


class SpanReference(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trace_id: TraceId
    span_id: SpanId
    parent_span_id: SpanId | None
    service: str
    operation: str
    started_at: datetime
    duration_ms: float


@router.post("/ingest/v1/traces", dependencies=[Depends(require_ingest_key)])
async def ingest_traces(payload: TraceBatch, db: Database) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    for resource in payload.resourceSpans:
        service = next((attribute.value.get("stringValue") for attribute in resource.resource.attributes
                        if attribute.key == "service.name"), None)
        if not isinstance(service, str) or not 0 < len(service) <= 100:
            continue
        for scope in resource.scopeSpans:
            rows.extend({
                "trace_id": span.traceId, "span_id": span.spanId,
                "parent_span_id": span.parentSpanId, "service": service, "operation": span.name,
                "started_at": datetime.fromtimestamp(span.startTimeUnixNano / 1e9, UTC),
                "duration_ms": (span.endTimeUnixNano - span.startTimeUnixNano) / 1e6,
            } for span in scope.spans if span.endTimeUnixNano >= span.startTimeUnixNano)
    if len(rows) > 5000:
        raise HTTPException(status_code=413, detail="Too many spans in a single batch")
    if rows:
        await db.execute(insert(TraceSpan).on_conflict_do_nothing(), rows)
        await db.commit()
    return {}


@router.get("/api/v1/traces/{trace_id}", dependencies=[Depends(get_current_active_user)])
async def read_trace(trace_id: Annotated[TraceId, Path()], db: Database) -> list[SpanReference]:
    rows = await db.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace_id)
                            .order_by(TraceSpan.started_at, TraceSpan.span_id).limit(500))
    return [SpanReference.model_validate(span) for span in rows]
