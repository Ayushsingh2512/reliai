import pytest

from app.core.detection import crosses_error_threshold
from app.models.signal import MetricSnapshot


@pytest.mark.parametrize(
    ("rate", "count", "status", "expected"),
    [
        (0.05, 100, "ok", False),
        (0.06, 100, "ok", True),
        (1.0, 0, "ok", False),
        (0.5, 100, "error", False),
        (None, 100, "ok", False),
        (1.1, 100, "ok", False),
    ],
)
def test_error_rate_threshold(
    rate: float | None, count: int, status: str, expected: bool,
) -> None:
    snapshot = MetricSnapshot(error_rate=rate, request_count=count, collection_status=status)
    assert crosses_error_threshold(snapshot) is expected
