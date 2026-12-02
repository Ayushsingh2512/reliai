from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import Boolean, Float, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.incident import Incident


class RCAResult(Base):
    """
    Structured root cause analysis output for a single incident.

    Stored in the ``ai_analyses`` table defined by the approved data model.
    One analysis per incident; ``rca_mode`` records which RCA strategy produced
    the result so baseline and AI modes can be compared.
    """

    __tablename__ = "ai_analyses"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    rca_mode: Mapped[str | None] = mapped_column(String(50), nullable=True)
    model_used: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_mock: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.text("false")
    )
    root_cause_summary: Mapped[str] = mapped_column(sa.Text, nullable=False)
    affected_component: Mapped[str | None] = mapped_column(String(100), nullable=True)
    failure_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    llm_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    adjusted_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_used: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    alternative_hypotheses: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSONB, nullable=True
    )
    suggested_investigation: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    full_output: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    evidence_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    incident: Mapped[Incident] = relationship("Incident", back_populates="rca_result")
