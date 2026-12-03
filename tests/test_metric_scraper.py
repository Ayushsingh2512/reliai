import httpx
import pytest

from app.core.ingestion.metric_scraper import PrometheusUnavailable, scrape_target_health


@pytest.mark.asyncio
async def test_metrics_scraper_reports_available_and_unavailable_targets():
    def prom(request):
        assert request.url.path == "/api/v1/query"
        assert request.url.params["query"] == "up"
        return httpx.Response(200, json={"status": "success", "data": {
            "resultType": "vector", "result": [
                {"metric": {"job": "order-service", "instance": "order-service:8000"},
                 "value": [123.0, "1"]},
                {"metric": {"job": "api-gateway", "instance": "api-gateway:8000"},
                 "value": [123.0, "0"]},
            ],
        }})

    async with httpx.AsyncClient(base_url="http://prometheus", transport=httpx.MockTransport(prom)) as client:
        assert [(row.job, row.up) for row in await scrape_target_health(client)] == [
            ("api-gateway", False), ("order-service", True),
        ]


@pytest.mark.asyncio
async def test_metrics_scraper_distinguishes_an_invalid_response_from_no_targets():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text="not JSON"))
    async with httpx.AsyncClient(base_url="http://prometheus", transport=transport) as client:
        with pytest.raises(PrometheusUnavailable):
            await scrape_target_health(client)
