from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.incident import Incident


class MetricSnapshot(Base):
    """
    A point-in-time metric reading for a service.

    ``incident_id`` is NULL for the periodic snapshots collected by the
    ingestion pipeline and set when a snapshot is captured as incident evidence.

    The ingestion collector stores one row per poll of the service's rolling
    metrics window (``metric_name = "http_metrics_window"``), filling the
    explicit ``request_count`` ... ``p95_ms`` columns. ``value`` carries
    ``error_rate`` for those rows so generic series queries still get a scalar.
    A poll that could not reach the service is stored with
    ``collection_status = "error"`` and NULL measurements.
    """

    __tablename__ = "metric_snapshots"
    __table_args__ = (
        Index("ix_metric_snapshots_service_timestamp", "service_id", "timestamp"),
        Index("ix_metric_snapshots_incident_id", "incident_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=True,
    )
    metric_name: Mapped[str] = mapped_column(String(100), nullable=False)
    metric_labels: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )

    # Rolling-window metrics captured by the ingestion collector.
    window_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    p50_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    p95_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    p99_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    collection_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ok", server_default=text("'ok'")
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    incident: Mapped[Incident | None] = relationship(
        "Incident", back_populates="metric_snapshots"
    )


INCIDENT_RESOLUTION_LOG = "INCIDENT_RESOLVED"


class LogSnapshot(Base):
    """
    A log line captured from a service, or a bounded window of lines attached
    to an incident.

    Rows written by the ingestion collector hold exactly one original line:
    ``entries`` has a single element, ``entry_count`` is 1, ``window_start`` and
    ``window_end`` are the entry time, and ``level``/``message``/``fingerprint``
    are denormalised for filtering and deduplication. Incident evidence rows
    keep ``incident_id`` set and may span a real window.
    """

    __tablename__ = "log_snapshots"
    __table_args__ = (
        Index("ix_log_snapshots_incident_id", "incident_id"),
        Index("ix_log_snapshots_service_window_start", "service_id", "window_start"),
        UniqueConstraint(
            "service_id", "fingerprint", name="uq_log_snapshots_service_fingerprint"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=True,
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
    )
    window_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    entries: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False)

    # Denormalised single-line fields used by the ingestion collector.
    level: Mapped[str | None] = mapped_column(String(20), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)

    incident: Mapped[Incident | None] = relationship(
        "Incident", back_populates="log_snapshots"
    )
