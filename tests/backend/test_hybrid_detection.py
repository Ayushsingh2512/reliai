from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.detection import detect_http_5xx
from app.models.incident import DetectionMode, Incident, IncidentEvent
from app.models.signal import LogSnapshot, MetricSnapshot
from app.models.topology import DependencyType, Service, ServiceDependency, ServiceType


@pytest.mark.asyncio
async def test_hybrid_mode_creates_one_incident_for_correlated_http_spikes(db_session):
    cutoff = datetime.now(UTC).replace(tzinfo=None)
    caller = Service(name=f"hybrid-gateway-{uuid4()}", service_type=ServiceType.GATEWAY.value,
                     prometheus_job=f"job-{uuid4()}")
    upstream = Service(name=f"hybrid-upstream-{uuid4()}", service_type=ServiceType.API.value,
                       prometheus_job=f"job-{uuid4()}")
    db_session.add_all([caller, upstream])
    await db_session.flush()
    db_session.add(ServiceDependency(source_service_id=caller.id, target_service_id=upstream.id,
                                     dependency_type=DependencyType.HTTP.value, is_critical=True))

    def poll(service, timestamp, error_count):
        return MetricSnapshot(service_id=service.id, timestamp=timestamp, metric_name="http_metrics_window",
                              request_count=100, error_count=error_count, error_rate=error_count / 100,
                              window_seconds=60, collection_status="ok")

    for index in range(1, 11):
        timestamp = cutoff - timedelta(seconds=index * 10)
        db_session.add_all([poll(caller, timestamp, 0), poll(upstream, timestamp, 0)])
    first = poll(upstream, cutoff, 40)
    log = LogSnapshot(service_id=upstream.id, window_start=cutoff, window_end=cutoff,
                      level="ERROR", message="Failed request", entries=[{"status": 500}], entry_count=1)
    db_session.add_all([first, log])
    await db_session.flush()
    assert await detect_http_5xx(db_session, first, 10, 300, DetectionMode.HYBRID_CORRELATION) is None

    timestamp = cutoff + timedelta(seconds=10)
    second = poll(upstream, timestamp, 40)
    db_session.add_all([second, poll(caller, timestamp, 40)])
    await db_session.flush()
    incident_id = await detect_http_5xx(db_session, second, 10, 300, DetectionMode.HYBRID_CORRELATION)
    assert incident_id is not None
    incident = await db_session.get(Incident, incident_id)
    assert incident is not None and incident.detection_mode == "HYBRID_CORRELATION"
    assert incident.blast_radius == 2 and incident.correlation_score > .5
    assert first.incident_id == second.incident_id == log.incident_id == incident_id

    third = poll(upstream, timestamp + timedelta(seconds=10), 40)
    db_session.add(third)
    await db_session.flush()
    assert await detect_http_5xx(db_session, third, 10, 300, DetectionMode.HYBRID_CORRELATION) == incident_id
    assert third.incident_id == incident_id
    event = await db_session.scalar(select(IncidentEvent).where(
        IncidentEvent.incident_id == incident_id, IncidentEvent.event_type == "DETECTED",
    ))
    assert event is not None and event.event_metadata is not None
    assert event.event_metadata["critical_dependency"] is True
    signals = event.event_metadata["contributing_signals"]
    assert {signal["service_id"] for signal in signals} == {str(caller.id), str(upstream.id)}
    assert {signal["error_rate"] for signal in signals} == {0.4}
    await db_session.rollback()
