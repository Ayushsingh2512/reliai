from collections.abc import Iterable, Sequence
from math import isfinite
from statistics import mean, pstdev
from uuid import UUID

from app.models.topology import ServiceDependency

_ZERO_SPREAD_ABS_FLOOR = 0.01
_ZERO_SPREAD_REL_FLOOR = 0.05


def is_anomalous(value: float, previous: Sequence[float]) -> bool:
    if not isfinite(value) or len(previous) < 10:
        return False
    window = previous[-10:]
    center = mean(window)
    spread = pstdev(window)
    if spread:
        return abs(value - center) / spread > 3
    minimum_delta = max(_ZERO_SPREAD_ABS_FLOOR, abs(center) * _ZERO_SPREAD_REL_FLOOR)
    return abs(value - center) > minimum_delta


def connected_violations(
    root: UUID, violating_services: set[UUID], edges: Iterable[ServiceDependency],
) -> tuple[set[UUID], bool]:
    network: dict[UUID, list[tuple[UUID, bool]]] = {service: [] for service in violating_services}
    for edge in edges:
        source, target = edge.source_service_id, edge.target_service_id
        if source in network and target in network:
            network[source].append((target, edge.is_critical))
            network[target].append((source, edge.is_critical))

    visited = {root}
    queue = [root]
    critical = False
    while queue:
        for neighbour, critical_edge in network.get(queue.pop(), []):
            critical |= critical_edge
            if neighbour not in visited:
                visited.add(neighbour)
                queue.append(neighbour)
    return visited, critical


def score_correlation(
    severity_weight: float, affected: int, total_services: int, anomalies: int, critical: bool,
) -> float:
    service_count = max(total_services, 1)
    return (
        0.4 * severity_weight
        + 0.3 * affected / service_count
        + 0.2 * min(anomalies / 3, 1)
        + 0.1 * critical
    )
