import uuid
from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.models.incident import DetectionMode, IncidentStatus, Severity


class IncidentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    severity: Severity
    detection_mode: DetectionMode = DetectionMode.HYBRID_CORRELATION
    detected_at: datetime | None = None
    created_by_rule: str | None = Field(default=None, max_length=100)
    correlation_score: float | None = Field(default=None, ge=0.0, le=1.0)
    blast_radius: int | None = Field(default=None, ge=0, le=100_000)

    @field_validator("detected_at")
    @classmethod
    def normalize_detected_at(cls, value: datetime | None) -> datetime | None:
        """Store timestamps as naive UTC, matching the existing column convention."""
        if value is None or value.tzinfo is None:
            return value
        return value.astimezone(UTC).replace(tzinfo=None)


class IncidentUpdate(BaseModel):
    comment: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None = None
    description: str | None = Field(default=None, max_length=4000)
    severity: Severity | None = None
    status: IncidentStatus | None = None


class IncidentResponse(BaseModel):
    id: uuid.UUID
    title: str
    description: str | None
    severity: Severity
    status: IncidentStatus
    detection_mode: DetectionMode
    detected_at: datetime
    resolved_at: datetime | None
    created_by_rule: str | None
    correlation_score: float | None
    blast_radius: int | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class IncidentListResponse(BaseModel):
    items: list[IncidentResponse]
    total: int
    limit: int
    offset: int
