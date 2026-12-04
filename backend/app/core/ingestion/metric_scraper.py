"""Read the current health of monitored targets from Prometheus."""

from math import isfinite
from typing import Final

import httpx
from pydantic import BaseModel, ValidationError


class PrometheusUnavailable(Exception):
    pass


class TargetHealth(BaseModel):
    job: str
    instance: str
    observed_at: float
    up: bool


class _Sample(BaseModel):
    metric: dict[str, str]
    value: tuple[float, float]


class _Result(BaseModel):
    resultType: str
    result: list[_Sample]


class _Response(BaseModel):
    status: str
    data: _Result


async def _instant_vector(client: httpx.AsyncClient, query: str) -> list[_Sample]:
    try:
        response = await client.get("/api/v1/query", params={"query": query})
        response.raise_for_status()
        payload = _Response.model_validate_json(response.content)
    except (httpx.HTTPError, ValidationError) as exc:
        raise PrometheusUnavailable from exc
    if payload.status != "success" or payload.data.resultType != "vector":
        raise PrometheusUnavailable
    return payload.data.result


async def scrape_target_health(client: httpx.AsyncClient) -> list[TargetHealth]:
    samples = await _instant_vector(client, "up")
    return sorted((
        TargetHealth(job=job, instance=instance, observed_at=timestamp, up=value == 1)
        for sample in samples
        if (job := sample.metric.get("job")) and (instance := sample.metric.get("instance"))
        and isfinite(timestamp := sample.value[0]) and (value := sample.value[1]) in (0, 1)
    ), key=lambda target: (target.job, target.instance))


HTTP_WINDOW_SECONDS: Final = 60


async def scrape_http_counts(client: httpx.AsyncClient) -> dict[str, tuple[int, int]]:
    samples = await _instant_vector(client, (
        'sum by (job,status) (increase(http_requests_total{job=~"api-gateway|user-service",'
        'handler!~"/health|/metrics|none"}[1m]))'
    ))
    totals: dict[str, tuple[float, float]] = {}
    for sample in samples:
        job = sample.metric.get("job")
        count = sample.value[1]
        status = sample.metric.get("status", "")
        if not job or not status or not isfinite(count) or count < 0:
            continue
        requests, errors = totals.get(job, (0, 0))
        totals[job] = (requests + count, errors + count if status.startswith("5") else errors)
    return {job: (round(requests), round(errors)) for job, (requests, errors) in totals.items()}


async def scrape_gateway_p99_ms(client: httpx.AsyncClient) -> float | None:
    samples = await _instant_vector(client, (
        'histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket'
        '{job="api-gateway"}[1m])))'
    ))
    return next((sample.value[1] * 1000 for sample in samples
                 if isfinite(sample.value[1]) and sample.value[1] >= 0), None)
