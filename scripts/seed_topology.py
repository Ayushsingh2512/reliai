#!/usr/bin/env python3
"""Idempotently register the demo service topology in the ReliAI database.

Reuses the existing graph builder, so running this script repeatedly leaves the
services and dependencies unchanged. Phase 4 can rely on the order-service row
existing before ingestion starts.

Usage:
    python scripts/seed_topology.py
"""

import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import func, select  # noqa: E402

from app.core.topology.graph_builder import build_demo_topology  # noqa: E402
from app.database import AsyncSessionLocal, engine  # noqa: E402
from app.models.topology import Service, ServiceDependency  # noqa: E402


async def seed_topology() -> tuple[int, int]:
    """Seed the topology and return (service_count, dependency_count)."""
    async with AsyncSessionLocal() as session:
        await build_demo_topology(session)
        service_count = (
            await session.execute(select(func.count()).select_from(Service))
        ).scalar_one()
        dependency_count = (
            await session.execute(select(func.count()).select_from(ServiceDependency))
        ).scalar_one()
    return int(service_count), int(dependency_count)


async def _run() -> tuple[int, int]:
    try:
        return await seed_topology()
    finally:
        await engine.dispose()


def main() -> int:
    services, dependencies = asyncio.run(_run())
    print(f"topology seeded: {services} services, {dependencies} dependencies")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
