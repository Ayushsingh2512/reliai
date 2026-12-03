from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import RoleChecker, get_current_active_user
from app.database import get_db
from app.models.remediation import Recommendation
from app.models.user import User, UserRole

router = APIRouter(prefix="/remediation", tags=["remediation"])
Database = Annotated[AsyncSession, Depends(get_db)]
Reviewer = Annotated[User, Depends(RoleChecker([UserRole.ADMIN, UserRole.ENGINEER]))]


class RecommendationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: str
    reason: str
    risk: str
    status: str
    reviewed_by: UUID | None
    reviewed_at: datetime | None


@router.get("/{incident_id}", dependencies=[Depends(get_current_active_user)])
async def list_recommendations(incident_id: UUID, db: Database) -> list[RecommendationView]:
    rows = await db.scalars(select(Recommendation).where(Recommendation.incident_id == incident_id)
                           .order_by(Recommendation.created_at, Recommendation.id))
    return [RecommendationView.model_validate(row) for row in rows]


async def review_recommendation(
    db: AsyncSession, recommendation_id: UUID, reviewer: User, status: Literal["APPROVED", "REJECTED"],
) -> RecommendationView:
    recommendation = await db.scalar(select(Recommendation).where(Recommendation.id == recommendation_id)
                                     .with_for_update())
    if recommendation is None:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    if recommendation.status != "PENDING":
        if recommendation.status == status and recommendation.reviewed_by == reviewer.id:
            return RecommendationView.model_validate(recommendation)
        raise HTTPException(status_code=409, detail="Recommendation already reviewed")
    recommendation.status = status
    recommendation.reviewed_by = reviewer.id
    recommendation.reviewed_at = datetime.now(UTC)
    await db.commit()
    return RecommendationView.model_validate(recommendation)


@router.post("/{recommendation_id}/approve")
async def approve(recommendation_id: UUID, db: Database, user: Reviewer) -> RecommendationView:
    return await review_recommendation(db, recommendation_id, user, "APPROVED")


@router.post("/{recommendation_id}/reject")
async def reject(recommendation_id: UUID, db: Database, user: Reviewer) -> RecommendationView:
    return await review_recommendation(db, recommendation_id, user, "REJECTED")
