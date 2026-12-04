from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.deps import get_current_active_user
from app.api.routers.incidents import list_incidents
from app.api.routers.metrics import read_metrics_summary
from app.api.routers.signals import resolve_service
from app.core.ingestion.metric_scraper import TargetHealth
from app.database import get_db
from app.models.topology import Service, ServiceDependency
from app.models.trace import TraceSpan
from app.models.user import User
from app.schemas.incident import IncidentListResponse

router = APIRouter(tags=["topology"], dependencies=[Depends(get_current_active_user)])
Database = Annotated[AsyncSession, Depends(get_db)]


class ServiceNode(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    display_name: str | None
    service_type: str
    prometheus_job: str | None
    slo_availability: float | None
    slo_latency_p99_ms: int | None


class DependencyEdge(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_service_id: UUID
    target_service_id: UUID
    dependency_type: str
    is_critical: bool
    last_observed_at: datetime | None = None


class Topology(BaseModel):
    nodes: list[ServiceNode]
    edges: list[DependencyEdge]


class ServiceHealth(BaseModel):
    service_id: UUID
    status: Literal["up", "down", "unknown"]
    targets: list[TargetHealth]


async def load_topology(db: AsyncSession, center: UUID | None = None) -> Topology:
    services = (await db.scalars(select(Service).where(Service.is_active.is_(True)).order_by(Service.name))).all()
    service_by_name = {service.name: service.id for service in services}
    ids = set(service_by_name.values())
    configured = await db.scalars(select(ServiceDependency).where(
        ServiceDependency.source_service_id.in_(ids), ServiceDependency.target_service_id.in_(ids),
    ))
    edges = {(row.source_service_id, row.target_service_id): DependencyEdge.model_validate(row) for row in configured}

    caller = aliased(TraceSpan)
    callee = aliased(TraceSpan)
    observed = await db.execute(select(caller.service, callee.service, func.max(callee.started_at)).select_from(caller).join(
        callee, and_(callee.trace_id == caller.trace_id, callee.parent_span_id == caller.span_id),
    ).where(
        callee.started_at >= datetime.now(UTC) - timedelta(hours=1),
        caller.service != callee.service,
        caller.service.in_(service_by_name), callee.service.in_(service_by_name),
    ).group_by(caller.service, callee.service))
    for source, target, observed_at in observed:
        pair = (service_by_name[source], service_by_name[target])
        if pair in edges:
            edges[pair].last_observed_at = observed_at
        else:
            edges[pair] = DependencyEdge(source_service_id=pair[0], target_service_id=pair[1],
                                         dependency_type="http", is_critical=False, last_observed_at=observed_at)

    connections = list(edges.values())
    if center is not None:
        connections = [edge for edge in connections if center in (edge.source_service_id, edge.target_service_id)]
        neighbours = {node for edge in connections for node in
                      (edge.source_service_id, edge.target_service_id)}
        services = [service for service in services if service.id == center or service.id in neighbours]
    return Topology(
        nodes=[ServiceNode.model_validate(service) for service in services],
        edges=sorted(connections, key=lambda edge: (edge.source_service_id, edge.target_service_id)),
    )


@router.get("/dependencies")
async def get_topology(db: Database) -> Topology:
    return await load_topology(db)


@router.get("/services/{service_id}/dependencies")
async def get_service_topology(service_id: str, db: Database) -> Topology:
    service = await resolve_service(db, service_id)
    return await load_topology(db, service.id)


@router.get("/services/{service_id}/health")
async def get_service_health(service_id: str, db: Database) -> ServiceHealth:
    service = await resolve_service(db, service_id)
    targets = []
    if service.prometheus_job:
        targets = [row for row in await read_metrics_summary() if row.job == service.prometheus_job]
    health: Literal["up", "down", "unknown"] = "unknown"
    if targets:
        health = "up" if all(row.up for row in targets) else "down"
    return ServiceHealth(service_id=service.id, status=health, targets=targets)


@router.get("/services")
async def list_services(db: Database) -> list[ServiceNode]:
    rows = await db.scalars(select(Service).where(Service.is_active.is_(True)).order_by(Service.name))
    return [ServiceNode.model_validate(service) for service in rows]


@router.get("/services/{service_id}/incidents")
async def get_service_incidents(
    service_id: str, db: Database, user: Annotated[User, Depends(get_current_active_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    service = await resolve_service(db, service_id)
    return await list_incidents(db, user, service_id=service.id, limit=limit, offset=offset)
