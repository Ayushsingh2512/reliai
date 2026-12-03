import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_current_active_user
from app.config import settings
from app.core.ingestion.metric_scraper import (
    PrometheusUnavailable,
    TargetHealth,
    scrape_target_health,
)

router = APIRouter(
    prefix="/metrics", tags=["metrics"], dependencies=[Depends(get_current_active_user)],
)


@router.get("/summary")
async def read_metrics_summary() -> list[TargetHealth]:
    async with httpx.AsyncClient(base_url=settings.prometheus_url, timeout=3) as client:
        try:
            return await scrape_target_health(client)
        except PrometheusUnavailable as exc:
            raise HTTPException(status_code=503, detail="Prometheus unavailable") from exc
