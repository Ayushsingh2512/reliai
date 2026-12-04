from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.detection import POOL_EVIDENCE, POOL_RULE, detect_db_pool_pressure
from app.core.ingestion.collector import METRIC_NAME
from app.models.incident import Incident
from app.models.signal import MetricSnapshot
from app.models.topology import Service, ServiceType


@pytest.mark.asyncio
async def test_pool_exhaustion_opens_immediately_and_uses_same_incident_on_next_poll(db_session):
    service = Service(name=f"pool-{uuid4()}", service_type=ServiceType.API.value)
    db_session.add(service)
    await db_session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)

    async def poll(index, slots):
        metric = MetricSnapshot(
            service_id=service.id,
            timestamp=now + timedelta(seconds=10 * index),
            metric_name=METRIC_NAME,
            metric_labels={POOL_EVIDENCE: slots},
            collection_status="ok",
        )
        db_session.add(metric)
        await db_session.flush()
        return await detect_db_pool_pressure(db_session, metric, 300)

    assert await poll(0, 3) is None
    incident_id = await poll(1, 2)
    assert incident_id is not None
    incident = await db_session.get(Incident, incident_id)
    assert incident is not None and incident.created_by_rule == POOL_RULE and incident.severity == "HIGH"
    assert await poll(2, 0) == incident_id
    evidence = (await db_session.scalars(select(MetricSnapshot).where(
        MetricSnapshot.incident_id == incident_id,
    ).order_by(MetricSnapshot.timestamp))).all()
    assert [(row.metric_name, row.value) for row in evidence] == [(POOL_EVIDENCE, 2), (POOL_EVIDENCE, 0)]
    await db_session.rollback()
