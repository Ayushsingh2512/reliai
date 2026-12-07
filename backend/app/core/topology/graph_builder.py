from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.topology import DependencyType, Service, ServiceDependency, ServiceType


class _ServiceSpec(TypedDict):
    name: str
    service_type: ServiceType
    prometheus_job: str | None


async def build_demo_topology(db: AsyncSession) -> None:
    """
    Constructs the exact dependency graph topology for the Phase 4 demo environment.
    """
    # 1. Define services
    services_data: list[_ServiceSpec] = [
        {"name": "api-gateway", "service_type": ServiceType.GATEWAY, "prometheus_job": "api-gateway"},
        {"name": "user-service", "service_type": ServiceType.API, "prometheus_job": "user-service"},
        {"name": "order-service", "service_type": ServiceType.API, "prometheus_job": "order-service"},
        {"name": "postgres", "service_type": ServiceType.DATABASE, "prometheus_job": None},
        {"name": "redis", "service_type": ServiceType.CACHE, "prometheus_job": None},
    ]
    
    services_map: dict[str, Service] = {}
    for s_data in services_data:
        stmt = select(Service).where(Service.name == s_data["name"])
        result = await db.execute(stmt)
        svc = result.scalar_one_or_none()
        if not svc:
            svc = Service(
                name=s_data["name"],
                service_type=s_data["service_type"],
                prometheus_job=s_data["prometheus_job"]
            )
            db.add(svc)
            await db.flush()
        services_map[s_data["name"]] = svc

    # 2. Define dependencies
    dependencies_data = [
        ("api-gateway", "user-service", DependencyType.HTTP),
        ("api-gateway", "order-service", DependencyType.HTTP),
        ("order-service", "user-service", DependencyType.HTTP),
        ("order-service", "postgres", DependencyType.DATABASE),
        ("user-service", "postgres", DependencyType.DATABASE),
        ("order-service", "redis", DependencyType.CACHE),
    ]
    
    for source_name, target_name, dep_type in dependencies_data:
        source_id = services_map[source_name].id
        target_id = services_map[target_name].id
        
        dependency_stmt = select(ServiceDependency).where(
            ServiceDependency.source_service_id == source_id,
            ServiceDependency.target_service_id == target_id
        )
        result = await db.execute(dependency_stmt)
        if not result.scalar_one_or_none():
            dep = ServiceDependency(
                source_service_id=source_id,
                target_service_id=target_id,
                dependency_type=dep_type
            )
            db.add(dep)
            
    await db.commit()
