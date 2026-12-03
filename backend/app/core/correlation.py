from collections.abc import Iterable, Sequence
from statistics import mean, pstdev
from uuid import UUID

from app.models.topology import ServiceDependency


def is_anomalous(value: float, previous: Sequence[float]) -> bool:
    if len(previous) < 10:
        return False
    center = mean(previous[-10:])
    spread = pstdev(previous[-10:])
    return abs(value - center) / spread > 3 if spread else value != center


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
    return (
        0.4 * severity_weight
        + 0.3 * affected / total_services
        + 0.2 * min(anomalies / 3, 1)
        + 0.1 * critical
    )
