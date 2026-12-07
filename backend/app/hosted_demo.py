"""Standalone, read-only public viva API for a dedicated synthetic database."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from alembic.config import Config
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.api.deps import get_current_active_user, get_current_user, oauth2_scheme
from app.api.routers import analysis, auth, demo, incidents, remediation, topology
from app.config import settings
from app.core.rca_service import (
    SAMPLE_RULE,
    Investigation,
    analyse_incident,
    get_incident_investigation,
)
from app.core.security import TokenError, create_access_token, decode_access_token
from app.database import AsyncSessionLocal, engine, get_db
from app.models.incident import Incident
from app.models.user import User, UserRole

SAMPLE_ID = UUID("46c45702-2b72-4bf9-9d71-f4a46a5d7893")
VISITOR_ID = UUID("1a4d964b-d701-4d9a-b4bb-305a058696ef")


def validate_settings() -> None:
    if settings.environment != "hosted-demo":
        raise RuntimeError("The public API requires ENVIRONMENT=hosted-demo")
    url = make_url(settings.database_url)
    if (
        url.drivername != "postgresql+asyncpg"
        or url.database != "reliai_viva"
        or not (url.host or "").endswith(".neon.tech")
        or "-pooler." in (url.host or "")
        or url.query.get("ssl") != "verify-full"
    ):
        raise RuntimeError("The hosted demo requires its dedicated direct Neon database with verified TLS")
    if len(settings.jwt_secret_key) < 32 or settings.jwt_secret_key.startswith("dev-secret-"):
        raise RuntimeError("Configure a fresh JWT secret for the hosted demo")
    if not settings.cors_origins or any(
        urlsplit(origin).scheme != "https"
        or not urlsplit(origin).hostname
        or origin != f"https://{urlsplit(origin).netloc}"
        or "*" in origin
        for origin in settings.cors_origins
    ):
        raise RuntimeError("Configure the exact HTTPS frontend origin")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    validate_settings()
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT pg_advisory_xact_lock(24105, 2)"))
            incident = await db.get(Incident, SAMPLE_ID)
            if incident is None:
                incident = await demo.build_sample(db, incident_id=SAMPLE_ID)
            if incident.created_by_rule != SAMPLE_RULE:
                raise RuntimeError("The demo incident ID is already in use")
            await analyse_incident(incident.id, db, demo_only=True)
        yield
    finally:
        await engine.dispose()


app = FastAPI(
    title="ReliAI synthetic viva demo",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET"],
    allow_headers=["Authorization"],
)


async def guest_user(token: Annotated[str, Depends(oauth2_scheme)]) -> User:
    try:
        if decode_access_token(token).get("sub") == str(VISITOR_ID):
            now = datetime.now(UTC)
            return User(
                id=VISITOR_ID,
                email="examiner@example.invalid",
                role=UserRole.VIEWER.value,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
    except TokenError:
        pass
    raise HTTPException(401, "A demo session is required", headers={"WWW-Authenticate": "Bearer"})


app.dependency_overrides[get_current_user] = guest_user


@app.get("/api/v1/auth/guest")
def start_guest_session(response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": create_access_token(str(VISITOR_ID))}


@app.get("/health/ready")
async def ready(db: Annotated[AsyncSession, Depends(get_db)]) -> dict[str, str]:
    try:
        await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        raise HTTPException(503, "Demo database unavailable") from None
    return {"status": "ok", "mode": "synthetic-demo"}


@app.get("/api/v1/demo/incidents/{incident_id}/investigation")
async def investigation(
    incident_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _guest: Annotated[User, Depends(get_current_active_user)],
) -> Investigation:
    if incident_id != SAMPLE_ID:
        raise HTTPException(404, "Demo incident not found")
    return await get_incident_investigation(incident_id, db, demo_only=True)


# Opt in only the existing database reads the hosted screens need.
for source, paths in (
    (auth.router, {"/auth/me"}),
    (incidents.router, {"/incidents", "/incidents/{incident_id}", "/incidents/{incident_id}/events"}),
    (analysis.router, {"/analysis"}),
    (topology.router, {"/services"}),
    (remediation.router, {"/remediation/{incident_id}"}),
):
    reads = APIRouter()
    reads.routes.extend(
        route for route in source.routes
        if isinstance(route, APIRoute) and route.methods == {"GET"} and route.path in paths
    )
    app.include_router(reads, prefix="/api/v1", dependencies=[Depends(get_current_active_user)])


def main() -> None:
    import uvicorn

    validate_settings()
    command.upgrade(Config("alembic.ini"), "head")
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ["PORT"]))


if __name__ == "__main__":
    main()
