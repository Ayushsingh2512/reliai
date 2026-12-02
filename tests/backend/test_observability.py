import pytest
import httpx
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import FastAPI, Response

from app.models.topology import Service, ServiceDependency, ServiceType, DependencyType
from app.core.topology.graph_builder import build_demo_topology
import importlib.util
import sys
import os

spec = importlib.util.spec_from_file_location(
    "shared.observability", 
    os.path.join(os.path.dirname(__file__), "../../demo-services/shared/observability.py")
)
observability = importlib.util.module_from_spec(spec)
sys.modules["shared.observability"] = observability
spec.loader.exec_module(observability)
setup_observability = observability.setup_observability

# --- GRAPH BUILDER TESTS ---

@pytest.mark.asyncio
async def test_build_demo_topology(db_session: AsyncSession):
    await build_demo_topology(db_session)
    
    # Verify services
    result = await db_session.execute(select(Service))
    services = result.scalars().all()
    assert len(services) == 5
    
    names = {s.name for s in services}
    assert "api-gateway" in names
    assert "user-service" in names
    assert "postgres" in names
    
    # Verify dependencies
    result = await db_session.execute(select(ServiceDependency))
    deps = result.scalars().all()
    assert len(deps) == 4
    
    # Find api-gateway -> user-service
    api_gw = next(s for s in services if s.name == "api-gateway")
    user_svc = next(s for s in services if s.name == "user-service")
    
    dep = next(d for d in deps if d.source_service_id == api_gw.id and d.target_service_id == user_svc.id)
    assert dep.dependency_type == DependencyType.HTTP

# --- OBSERVABILITY MIDDLEWARE TESTS ---

app = FastAPI()
setup_observability(app, "test-service")

@app.get("/test")
async def dummy_endpoint(response: Response):
    return {"status": "ok"}

@pytest.mark.asyncio
async def test_observability_middleware_adds_request_id():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/test")
        assert response.status_code == 200
        assert "x-request-id" in response.headers
        
        # If we pass our own ID, it should be preserved
        response2 = await client.get("/test", headers={"X-Request-ID": "custom-id-123"})
        assert response2.status_code == 200
        assert response2.headers["x-request-id"] == "custom-id-123"
