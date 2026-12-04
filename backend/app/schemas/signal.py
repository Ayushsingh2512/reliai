from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class MetricSnapshotResponse(BaseModel):
    """One collector poll of a service's rolling metrics window."""

    id: UUID
    service_id: UUID
    collected_at: datetime
    window_seconds: int | None
    request_count: int | None
    error_count: int | None
    error_rate: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    db_connection_pool_available: int | None
    collection_status: str
    error_message: str | None


class MetricSnapshotListResponse(BaseModel):
    service_id: UUID
    service: str
    count: int
    limit: int
    items: list[MetricSnapshotResponse]


class LogSnapshotResponse(BaseModel):
    """A single stored log line."""

    id: UUID
    service_id: UUID
    timestamp: datetime
    level: str | None
    message: str | None
    is_slow: bool
    entry: dict[str, Any]


class LogSnapshotListResponse(BaseModel):
    service_id: UUID
    service: str
    count: int
    limit: int
    items: list[LogSnapshotResponse]
