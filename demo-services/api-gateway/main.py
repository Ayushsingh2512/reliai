import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
import typing
from fastapi import FastAPI, HTTPException
from shared.observability import setup_observability

USER_SERVICE_URL = os.environ.get("USER_SERVICE_URL", "http://user-service:8000")
ORDER_SERVICE_URL = os.environ.get("ORDER_SERVICE_URL", "http://order-service:8000")
logger = logging.getLogger(__name__)

http_client = httpx.AsyncClient(timeout=float(os.environ.get("GATEWAY_DOWNSTREAM_TIMEOUT_SECONDS", "3")))

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    yield
    await http_client.aclose()

app = FastAPI(title="Demo API Gateway", lifespan=lifespan)
setup_observability(app, "api-gateway")

@app.get("/health")
async def health() -> dict[str, typing.Any]:
    return {"status": "ok", "service": "api-gateway"}

@app.get("/api/users/{user_id}")
async def get_user(user_id: str) -> dict[str, typing.Any]:
    try:
        response = await http_client.get(f"{USER_SERVICE_URL}/users/{user_id}")
        response.raise_for_status()
        return typing.cast(dict[str, typing.Any], response.json())
    except httpx.HTTPStatusError as e:
        if e.response.status_code >= 500:
            logger.warning("user-service returned HTTP %d", e.response.status_code)
        raise HTTPException(status_code=e.response.status_code, detail=e.response.text)
    except httpx.RequestError as exc:
        logger.warning("user-service request failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="User Service unavailable")

@app.get("/api/orders/{order_id}")
async def get_order(order_id: str, include_user: bool = False) -> dict[str, typing.Any]:
    try:
        url = f"{ORDER_SERVICE_URL}/orders/{order_id}"
        response = await http_client.get(f"{url}?include_user=true" if include_user else url)
        response.raise_for_status()
        return typing.cast(dict[str, typing.Any], response.json())
    except httpx.HTTPStatusError as e:
        if e.response.status_code >= 500:
            logger.warning("order-service returned HTTP %d", e.response.status_code)
        raise HTTPException(status_code=e.response.status_code, detail=e.response.text)
    except httpx.RequestError as exc:
        logger.warning("order-service request failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Order Service unavailable")
