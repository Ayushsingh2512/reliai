import pytest

from app.core.detection import DB_LATENCY_EVIDENCE, crosses_db_latency_threshold
from app.models.signal import MetricSnapshot


@pytest.mark.parametrize(
    ("request_ms", "query_ms", "count", "status", "detected"),
    [
        (1400, 1200, 5, "ok", True),
        (1400, 1000, 5, "ok", False),
        (500, 1200, 5, "ok", False),
        (1400, 1200, 0, "ok", False),
        (1400, 1200, 5, "error", False),
        (1400, None, 5, "ok", False),
        (1400, float("inf"), 5, "ok", False),
    ],
)
def test_query_latency_requires_database_and_request_evidence(request_ms, query_ms, count, status, detected):
    snapshot = MetricSnapshot(
        p99_ms=request_ms, request_count=count, collection_status=status,
        metric_labels={DB_LATENCY_EVIDENCE: query_ms},
    )
    assert crosses_db_latency_threshold(snapshot) is detected
