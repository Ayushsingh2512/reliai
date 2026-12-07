import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis

from app.config import settings

logger = logging.getLogger(__name__)

MAX_BUFFERED_LOGS = 1000
BUFFER_TTL_SECONDS = 3600


class BufferedLog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    timestamp: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    level: str = Field(pattern=r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")
    message: str = Field(min_length=1, max_length=4000)
    request_id: str | None = Field(default=None, max_length=100)
    trace_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


def open_log_buffer(url: str) -> Redis:
    return Redis.from_url(
        url, socket_connect_timeout=settings.redis_connect_timeout_seconds,
        socket_timeout=settings.redis_read_timeout_seconds,
    )


async def append_logs(cache: Redis, service_id: UUID, entries: list[BufferedLog]) -> int:
    key = f"reliai:logs:{service_id}"
    async with cache.pipeline(transaction=True) as operations:
        operations.lpush(key, *(entry.model_dump_json() for entry in entries))
        operations.ltrim(key, 0, MAX_BUFFERED_LOGS - 1)
        operations.expire(key, BUFFER_TTL_SECONDS)
        await operations.execute()
    return len(entries)


async def recent_logs(cache: Redis, service_id: UUID) -> list[BufferedLog]:
    rows = await cache.lrange(f"reliai:logs:{service_id}", 0, MAX_BUFFERED_LOGS - 1)
    entries: list[BufferedLog] = []
    for row in rows:
        try:
            entries.append(BufferedLog.model_validate_json(row))
        except ValidationError as exc:
            logger.warning("Skipping malformed buffered log entry for %s: %s", service_id, exc)
    return entries
