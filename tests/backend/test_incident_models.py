import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal
from app.models.incident import Incident
from app.models.rca import RCAResult
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import Service, ServiceType

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def incident_graph(
    db_session: AsyncSession,
) -> AsyncGenerator[tuple[Service, Incident, AsyncSession], None]:
    """Seed a service and incident, and remove them (and their children) afterwards."""
    service = Service(
        name=f"pytest-service-{uuid.uuid4()}",
        service_type=ServiceType.API.value,
    )
    incident = Incident(
        title=f"pytest-incident-{uuid.uuid4()}",
        severity="HIGH",
        detection_mode="HYBRID_CORRELATION",
    )
    db_session.add_all([service, incident])
    await db_session.commit()
    await db_session.refresh(service)
    await db_session.refresh(incident)

    # Capture IDs now: rollback/expire inside a test would otherwise force a
    # lazy load of an expired instance during teardown.
    service_id = service.id
    incident_id = incident.id

    yield service, incident, db_session

    async with AsyncSessionLocal() as session:
        await session.execute(delete(Incident).where(Incident.id == incident_id))
        await session.execute(delete(Service).where(Service.id == service_id))
        await session.commit()


def _metric_snapshot(service: Service, incident: Incident) -> MetricSnapshot:
    return MetricSnapshot(
        service_id=service.id,
        incident_id=incident.id,
        metric_name="http_request_duration_seconds",
        metric_labels={"route": "/orders", "method": "POST"},
        value=1.25,
        timestamp=datetime.now(),
    )


def _log_snapshot(service: Service, incident: Incident) -> LogSnapshot:
    window_start = datetime.now()
    return LogSnapshot(
        incident_id=incident.id,
        service_id=service.id,
        window_start=window_start,
        window_end=window_start + timedelta(seconds=90),
        entries=[{"level": "ERROR", "message": "order commit failed"}],
        entry_count=1,
    )


def _rca_result(incident: Incident, summary: str = "Order database pool exhausted") -> RCAResult:
    return RCAResult(
        incident_id=incident.id,
        rca_mode="RCA_BASELINE",
        model_used=None,
        is_mock=True,
        root_cause_summary=summary,
        evidence_used=[{"type": "metric", "name": "db_pool_in_use"}],
        full_output={"root_cause": summary, "confidence": 0.7},
    )


async def test_signals_and_rca_attach_to_incident(
    incident_graph: tuple[Service, Incident, AsyncSession],
) -> None:
    service, incident, db_session = incident_graph

    db_session.add_all(
        [
            _metric_snapshot(service, incident),
            _log_snapshot(service, incident),
            _rca_result(incident),
        ]
    )
    await db_session.commit()

    stmt = (
        select(Incident)
        .where(Incident.id == incident.id)
        .options(
            selectinload(Incident.metric_snapshots),
            selectinload(Incident.log_snapshots),
            selectinload(Incident.rca_result),
        )
    )
    loaded = (await db_session.execute(stmt)).scalar_one()

    assert len(loaded.metric_snapshots) == 1
    assert loaded.metric_snapshots[0].metric_name == "http_request_duration_seconds"
    assert loaded.metric_snapshots[0].value == pytest.approx(1.25)
    assert len(loaded.log_snapshots) == 1
    assert loaded.log_snapshots[0].entry_count == 1
    assert loaded.rca_result is not None
    assert loaded.rca_result.root_cause_summary == "Order database pool exhausted"
    assert loaded.rca_result.is_mock is True


async def test_metric_snapshot_may_exist_without_incident(
    incident_graph: tuple[Service, Incident, AsyncSession],
) -> None:
    service, _incident, db_session = incident_graph

    db_session.add(
        MetricSnapshot(
            service_id=service.id,
            incident_id=None,
            metric_name="http_requests_total",
            metric_labels={"status": "200"},
            value=42.0,
            timestamp=datetime.now(),
        )
    )
    await db_session.commit()

    stmt = select(MetricSnapshot).where(
        MetricSnapshot.service_id == service.id,
        MetricSnapshot.incident_id.is_(None),
    )
    assert (await db_session.execute(stmt)).scalars().all()


async def test_only_one_rca_result_per_incident(
    incident_graph: tuple[Service, Incident, AsyncSession],
) -> None:
    _service, incident, db_session = incident_graph

    db_session.add(_rca_result(incident))
    await db_session.commit()

    db_session.add(_rca_result(incident, summary="Duplicate analysis"))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_deleting_incident_cascades_to_signals_and_rca(
    incident_graph: tuple[Service, Incident, AsyncSession],
) -> None:
    service, incident, db_session = incident_graph

    metric = _metric_snapshot(service, incident)
    log = _log_snapshot(service, incident)
    rca = _rca_result(incident)
    db_session.add_all([metric, log, rca])
    await db_session.commit()
    metric_id, log_id, rca_id = metric.id, log.id, rca.id

    await db_session.execute(delete(Incident).where(Incident.id == incident.id))
    await db_session.commit()
    db_session.expire_all()

    async def count(model: type, row_id: uuid.UUID) -> int:
        stmt = select(func.count()).select_from(model).where(model.id == row_id)
        return (await db_session.execute(stmt)).scalar_one()

    assert await count(MetricSnapshot, metric_id) == 0
    assert await count(LogSnapshot, log_id) == 0
    assert await count(RCAResult, rca_id) == 0
