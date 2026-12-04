from contextlib import suppress
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest
from redis.exceptions import RedisError

from app.config import settings
from app.core.ingestion.log_buffer import BufferedLog, append_logs, open_log_buffer, recent_logs
from app.models.signal import LogSnapshot
from app.models.topology import Service, ServiceType


@pytest.mark.asyncio
async def test_redis_ingestion_and_historical_query(client, db_session, viewer_headers, monkeypatch):
    if not settings.redis_url:
        pytest.skip("Verification Redis URL is required")
    service = Service(name=f"redis-test-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    timestamp = datetime.now(UTC).replace(tzinfo=None)
    db_session.add(LogSnapshot(service_id=service.id, window_start=timestamp, window_end=timestamp,
                               entries=[{"message": "Historical checkout failure"}], entry_count=1,
                               level="ERROR", message="Historical checkout failure"))
    await db_session.commit()
    key = "test-key-for-log-ingestion"
    monkeypatch.setattr(settings, "ingest_api_key_hash", sha256(key.encode()).hexdigest())
    payload = {"service": service.name, "entries": [
        {"level": "ERROR", "message": "Live checkout failure"},
        {"level": "INFO", "message": "Live checkout request"},
    ]}
    try:
        assert (await client.post("/ingest/v1/logs", json=payload)).status_code == 401
        added = await client.post("/ingest/v1/logs", json=payload, headers={"X-API-Key": key})
        assert added.status_code == 202, added.text
        assert added.json() == {"accepted": 2}
        response = await client.get("/api/v1/logs", headers=viewer_headers,
                                    params={"service": service.name, "level": "error", "query": "CHECKOUT"})
        assert response.status_code == 200, response.text
        assert response.json()["buffer_available"] is True
        assert [item["source"] for item in response.json()["items"]] == ["redis", "postgresql"]
    finally:
        with suppress(RedisError):
            async with open_log_buffer(settings.redis_url) as cache:
                await cache.delete(f"reliai:logs:{service.id}")
        await db_session.delete(service)
        await db_session.commit()


@pytest.mark.asyncio
async def test_redis_log_buffer_trims_oldest_entries_and_expires():
    if not settings.redis_url:
        pytest.skip("Verification Redis URL is required")
    service_id = uuid4()
    redis_key = f"reliai:logs:{service_id}"
    async with open_log_buffer(settings.redis_url) as cache:
        try:
            entries = [BufferedLog(level="INFO", message=f"line {index}") for index in range(1001)]
            await append_logs(cache, service_id, entries)
            rows = await recent_logs(cache, service_id)
            assert len(rows) == 1000
            assert rows[0].message == "line 1000"
            assert rows[-1].message == "line 1"
            assert 0 < await cache.ttl(redis_key) <= 3600
        finally:
            await cache.delete(redis_key)
