from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import DateTime, Float, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.rca import RCAResult
    from app.models.signal import LogSnapshot, MetricSnapshot


class Severity(str, enum.Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class IncidentStatus(str, enum.Enum):
    OPEN = "OPEN"
    INVESTIGATING = "INVESTIGATING"
    ANALYSED = "ANALYSED"
    RESOLVED = "RESOLVED"
    FALSE_POSITIVE = "FALSE_POSITIVE"


class DetectionMode(str, enum.Enum):
    THRESHOLD_ONLY = "THRESHOLD_ONLY"
    HYBRID_CORRELATION = "HYBRID_CORRELATION"


class Incident(Base):
    """
    A detected or manually reported reliability incident.

    Signals (metric and log snapshots) and the RCA result attach to an
    incident and are removed with it.
    """

    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incidents_status", "status"),
        Index("ix_incidents_severity", "severity"),
        Index("ix_incidents_detected_at", "detected_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    severity: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=IncidentStatus.OPEN.value,
        server_default=sa.text("'OPEN'"),
    )
    detection_mode: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=DetectionMode.HYBRID_CORRELATION.value,
        server_default=sa.text("'HYBRID_CORRELATION'"),
    )
    detected_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by_rule: Mapped[str | None] = mapped_column(String(100), nullable=True)
    correlation_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    blast_radius: Mapped[int | None] = mapped_column(Integer, nullable=True)

    metric_snapshots: Mapped[list[MetricSnapshot]] = relationship(
        "MetricSnapshot",
        back_populates="incident",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    log_snapshots: Mapped[list[LogSnapshot]] = relationship(
        "LogSnapshot",
        back_populates="incident",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    rca_result: Mapped[RCAResult | None] = relationship(
        "RCAResult",
        back_populates="incident",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )


class IncidentEvent(Base):
    __tablename__ = "incident_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("incidents.id", ondelete="CASCADE"), index=True,
    )
    event_type: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(sa.Text)
    actor: Mapped[str] = mapped_column(String(255))
    event_metadata: Mapped[dict[str, object] | None] = mapped_column("metadata", JSONB)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
