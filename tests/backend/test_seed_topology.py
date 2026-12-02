import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.topology import Service

SEED_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed_topology.py"


def _load_seed_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_topology", SEED_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SEED_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["seed_topology"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_seed_topology_is_idempotent(db_session: AsyncSession) -> None:
    module = _load_seed_module()

    first = await module.seed_topology()
    second = await module.seed_topology()

    assert second == first
    assert first[0] >= 5
    assert first[1] >= 4

    order_service = (
        await db_session.execute(select(Service).where(Service.name == "order-service"))
    ).scalar_one_or_none()
    assert order_service is not None
    assert order_service.prometheus_job == "order-service"
