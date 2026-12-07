"""Measure one controlled S1–S8 run in an isolated local stack."""

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx


def local_url(value: str) -> str:
    url = urlsplit(value)
    local_hosts = {"localhost", "127.0.0.1", "::1", "backend", "api-gateway", "order-service", "user-service"}
    if url.scheme != "http" or url.hostname not in local_hosts or url.username:
        raise argparse.ArgumentTypeError("Use an HTTP URL on loopback or a demo Compose service name")
    return value.rstrip("/")


def positive_duration(value: str) -> int:
    duration = int(value)
    if not 1 <= duration <= 1800:
        raise argparse.ArgumentTypeError("Duration must be between 1 and 1800 seconds")
    return duration


def clear_fault(client: httpx.Client, control: str, headers: dict[str, str]) -> None:
    # A lost response can follow successful cleanup. Repeating DELETE is safe.
    try:
        client.delete(control, headers=headers).raise_for_status()
    except httpx.RequestError:
        client.delete(control, headers=headers).raise_for_status()


def activate_fault(client: httpx.Client, control: str, headers: dict[str, str], payload: dict) -> dict:
    try:
        return client.post(control, headers=headers, json=payload).raise_for_status().json()
    except httpx.ReadTimeout:
        if payload["mode"] != "memory_pressure":
            raise
        deadline = monotonic() + 25
        while monotonic() < deadline:
            try:
                state = client.get(control, headers=headers).raise_for_status().json()
                if state.get("active") and state.get("mode") == payload["mode"]:
                    return state
            except httpx.RequestError:
                pass
            sleep(1)
        raise


def wait_for_user_readiness(client: httpx.Client, url: str) -> None:
    deadline = monotonic() + 90
    while monotonic() < deadline:
        try:
            if client.get(url + "/ready").is_success:
                return
        except httpx.RequestError:
            pass
        sleep(2)
    raise RuntimeError("User service did not become ready before its fault check")


def docker_compose_cmd(project: str) -> list[str]:
    context = os.getenv("RELIAI_DOCKER_CONTEXT", "").strip()
    base = ["docker", "--context", context] if context else ["docker"]
    return [
        *base, "compose", "--env-file", ".env.example",
        "-f", "docker-compose.yml", "-f", "docker-compose.verify.yml", "-p", project,
    ]


def change_service_state(project: str, action: str, service: str) -> None:
    root = Path(__file__).resolve().parents[1]
    subprocess.run([*docker_compose_cmd(project), action, service], cwd=root, check=True, timeout=60, stdout=sys.stderr)


def report_progress(event: str, **fields: object) -> None:
    print("SMOKE_EVENT " + json.dumps({"event": event, **fields}), file=sys.stderr, flush=True)


def study_incidents(get) -> list[dict]:
    offset = 0
    alerts = []
    while True:
        page = get(f"/incidents?limit=100&offset={offset}")
        items = page["items"]
        alerts.extend(item for item in items if (item["created_by_rule"] or "").startswith("study_"))
        offset += len(items)
        if not items or offset >= page["total"]:
            return alerts


def observed_fault_signal(signal: dict, expected: dict[str, set[str]]) -> bool:
    metric, value = signal["metric_name"], signal.get("value")
    if metric not in expected.get(signal["service"], set()) or type(value) not in (int, float):
        return False
    if metric == "service_health_up":
        return value == 0
    if metric == "db_connection_pool_available":
        return 0 <= value <= 2
    if metric.endswith("error_rate"):
        return 0.05 < value <= 1
    minimum = {"http_request_p99_ms": 500, "db_query_p99_ms": 1000, "process_resident_memory_bytes": 500_000_000}
    return value > minimum.get(metric, float("inf"))


def study_measurement(args, get, service, baseline_incidents, baseline_samples, injected_at, healthy_requests,
                      fault_observations):
    expected = {
        "S1": {"order-service": {"http_error_rate", "service_health_up"}, "api-gateway": {"http_error_rate"}},
        "S2": {"order-service": {"http_request_p99_ms"}, "api-gateway": {"http_request_p99_ms"}},
        "S3": {"order-service": {"db_connection_pool_available", "http_error_rate"},
               "api-gateway": {"http_error_rate"}},
        "S4": {service: {"http_request_p99_ms", "db_query_p99_ms"}},
        "S5": {"order-service": {"http_error_rate", "redis_operations_error_rate"},
               "api-gateway": {"http_error_rate"}},
        "S6": {"user-service": {"service_health_up"}, "api-gateway": {"http_error_rate"},
               "order-service": {"http_error_rate"}},
        "S7": {name: {"http_error_rate"} for name in ("user-service", "order-service", "api-gateway")},
        "S8": {"order-service": {"process_resident_memory_bytes", "http_request_p99_ms"}},
    }[args.scenario]
    if args.scenario == "S7":
        expected["order-service"].add("user_dependency_error_rate")
    all_alerts = []
    for incident in study_incidents(get):
        if incident["id"] in baseline_incidents:
            continue
        detected = datetime.fromisoformat(incident["detected_at"])
        if detected.tzinfo is None:
            detected = detected.replace(tzinfo=UTC)
        elapsed_ms = round((detected - injected_at).total_seconds() * 1000)
        if not 0 <= elapsed_ms <= args.observation_seconds * 1000:
            continue
        signals = get(f"/incidents/{incident['id']}/signals")["metrics"]
        events = get(f"/incidents/{incident['id']}/events")
        attributable = any(observed_fault_signal(row, expected) for row in signals)
        all_alerts.append({
            **incident, "latency_ms": elapsed_ms, "attributable": attributable,
            "signals": signals, "events": events,
        })
    first = min((alert["latency_ms"] for alert in all_alerts if alert["attributable"]), default=None)
    return {
        "scenario": args.scenario, "mode": args.mode, "service": service, "formal_study": True,
        "healthy_requests": healthy_requests, "baseline_samples": baseline_samples,
        "baseline_alert_ids": sorted(baseline_incidents), "expected_signals": {
            name: sorted(metrics) for name, metrics in expected.items()
        },
        "observation_seconds": args.observation_seconds, "injected_at": injected_at.isoformat(),
        "fault_observations": fault_observations,
        "alerts": all_alerts, "detection_ms": first, "observed_detection_ms": first,
    }


def authenticate_smoke_clients(client: httpx.Client, api: str) -> tuple[dict[str, str], dict[str, str]]:
    identity = {"email": f"smoke-{uuid4()}@example.com", "password": "S1-Local-Measurement-Only"}
    client.post(f"{api}/auth/register", json=identity).raise_for_status()
    viewer_token = client.post(f"{api}/auth/login", json=identity).raise_for_status().json()["access_token"]
    engineer_creds = {
        "email": os.getenv("RELIAI_ENGINEER_EMAIL", "engineer@reliai.local"),
        "password": os.getenv("RELIAI_ENGINEER_PASSWORD", "EngineerLocal123!"),
    }
    engineer_login = client.post(f"{api}/auth/login", json=engineer_creds)
    engineer_token = engineer_login.json()["access_token"] if engineer_login.is_success else viewer_token
    return {"Authorization": f"Bearer {viewer_token}"}, {"Authorization": f"Bearer {engineer_token}"}


def measure(args: argparse.Namespace, simultaneous: Barrier | None = None) -> dict[str, object]:
    with httpx.Client(timeout=15) as client:
        api = args.api + "/api/v1"
        authorization, engineer_auth = authenticate_smoke_clients(client, api)
        chaos = {"X-Chaos-Token": args.chaos_token}

        def get(path: str):
            return client.get(api + path, headers=authorization).raise_for_status().json()

        if args.require_clean and get("/incidents?status=OPEN&limit=1")["items"]:
            raise RuntimeError("The isolated trial already had an open incident before baseline traffic")

        user_unavailable = args.scenario == "S6"
        cascade = args.scenario == "S7"
        memory = args.scenario == "S8"
        user_branch = user_unavailable or (args.scenario == "S4" and args.s4_service == "user")
        service = "user-service" if user_branch else "order-service"
        order = args.gateway + ("/api/users/1" if user_branch else "/api/orders/A100")
        if cascade:
            order += "?include_user=true"
        user_checkout = args.gateway + "/api/orders/A100?include_user=true"
        control = (args.user if cascade or (user_branch and args.user) else args.order) + "/chaos"
        cache = args.scenario == "S5"
        stopped_service = "user-service" if user_unavailable else "order-cache" if cache else None
        metrics_url = args.user + "/signals" if user_branch and args.user else args.order + "/metrics"
        fault_latency_ms = 850 if memory else 2200 if user_branch else 3000

        def recover() -> None:
            if stopped_service:
                change_service_state(args.compose_project, "start", stopped_service)
            else:
                clear_fault(client, control, chaos)

        if args.user and (user_branch or cascade):
            wait_for_user_readiness(client, args.user)
        recover()
        latency = args.scenario == "S2"
        pool = args.scenario == "S3"
        db_latency = args.scenario == "S4"
        rule = {
            "S2": "order_service_latency_p99", "S3": "order_service_db_pool_exhaustion",
            "S4": service.replace("-", "_") + "_db_query_latency",
            "S5": "order_service_redis_unavailable",
            "S6": "user_service_unavailable",
            "S7": "user_order_gateway_cascade",
            "S8": "order_service_memory_pressure",
        }.get(args.scenario)

        def matching_incidents():
            if args.formal:
                return study_incidents(get)
            if rule:
                return [item for item in get("/incidents?limit=100")["items"]
                        if item["created_by_rule"] == rule]
            return get("/demo/detected-incidents")

        before = {incident["id"] for incident in matching_incidents()}
        before_all = {incident["id"] for incident in get("/incidents?limit=100")["items"]}
        healthy_until = monotonic() + args.baseline_seconds
        baseline_deadline = healthy_until + 90
        healthy_requests = 0
        last_failure = "none"
        while monotonic() < healthy_until:
            if monotonic() >= baseline_deadline:
                raise RuntimeError(f"The gateway could not sustain a healthy baseline (last failure: {last_failure})")
            try:
                response = client.get(order)
                healthy = response.is_success
                if healthy and user_unavailable:
                    response = client.get(user_checkout)
                    healthy = response.is_success
                if not healthy:
                    last_failure = f"HTTP {response.status_code}"
            except httpx.RequestError as exc:
                last_failure = type(exc).__name__
                healthy = False
            if healthy:
                healthy_requests += 1
            else:
                healthy_until = monotonic() + args.baseline_seconds
                healthy_requests = 0
            sleep(2)
        samples = get(f"/services/{service}/metrics?limit=1")["items"]
        if not samples or not samples[0]["request_count"] or samples[0]["error_rate"] != 0.0:
            raise RuntimeError(f"The collector did not record a healthy {service} baseline")
        if latency and (samples[0].get("p99_ms") is None or samples[0]["p99_ms"] > 500):
            raise RuntimeError("The collector did not record a healthy p99 latency baseline")
        if pool and (samples[0].get("db_connection_pool_available") or 0) <= 2:
            raise RuntimeError("The collector did not record a healthy database pool")
        if db_latency:
            baseline_query_p99 = client.get(metrics_url, headers=chaos).raise_for_status().json()["db_query_p99_ms"]
            if not 0 < baseline_query_p99 < 1000:
                raise RuntimeError(f"The {service} PostgreSQL query baseline was missing or already slow")
        if cache and client.get(metrics_url).raise_for_status().json().get("redis_operations_error_rate") != 0:
            raise RuntimeError("The order service did not record a healthy Redis operations baseline")
        if memory:
            baseline_rss = client.get(metrics_url).raise_for_status().json().get("process_resident_memory_bytes")
            if not baseline_rss or baseline_rss > 500_000_000:
                raise RuntimeError("The order service did not record a healthy resident memory baseline")
        baseline_incidents = {incident["id"] for incident in get("/incidents?limit=100")["items"]} - before_all
        baseline_matches = {incident["id"] for incident in matching_incidents()} - before
        if not args.formal and (baseline_matches or (args.require_clean and baseline_incidents)):
            raise RuntimeError(f"The healthy baseline produced incidents: {sorted(baseline_incidents)}")
        before_all |= baseline_incidents
        report_progress("baseline_verified", scenario=args.scenario, service=service, healthy_requests=healthy_requests,
                        additional_baseline_incident_ids=sorted(baseline_incidents))

        if simultaneous is not None:
            simultaneous.wait(timeout=100)
        started = monotonic()
        fault_needs_clear = True
        try:
            if stopped_service:
                change_service_state(args.compose_project, "stop", stopped_service)
                injected_at = datetime.now(UTC)
                started = monotonic()
            else:
                fault = activate_fault(client, control, chaos, {
                    "mode": {
                        "S1": "crash", "S2": "latency", "S3": "pool_saturation", "S4": "db_query_latency",
                        "S7": "lookup_failure",
                        "S8": "memory_pressure",
                    }[args.scenario],
                    "duration_seconds": args.observation_seconds,
                    "latency_ms": fault_latency_ms,
                })
                injected_at = datetime.fromisoformat(fault["expires_at"]) - timedelta(seconds=fault["duration_seconds"])
            report_progress("fault_injected", scenario=args.scenario, service=service, injected_at=injected_at.isoformat())
            fault_age = max(0, (datetime.now(UTC) - injected_at).total_seconds())
            deadline = monotonic() + max(0, args.observation_seconds - (fault_age if args.formal else 0))
            fault_observations: dict[str, int] = {}
            while monotonic() < deadline:
                try:
                    response = client.get(order, timeout=30) if user_unavailable else client.get(order)
                    checkout_status = client.get(user_checkout, timeout=30).status_code if user_unavailable else None
                except httpx.RequestError as exc:
                    if args.formal:
                        outcome = type(exc).__name__
                        fault_observations[outcome] = fault_observations.get(outcome, 0) + 1
                        sleep(2)
                        continue
                    if not user_unavailable:
                        raise
                    sleep(2)
                    continue
                if args.formal and monotonic() >= deadline:
                    break
                expected_status = 503 if pool or stopped_service or cascade else 500
                if args.formal:
                    if latency or db_latency or memory:
                        observed_fault = response.is_success and response.elapsed.total_seconds() >= fault_latency_ms / 1000
                    else:
                        observed_fault = response.status_code == expected_status and (
                            not user_unavailable or checkout_status == 503
                        )
                    outcome = "expected_fault" if observed_fault else f"unexpected_HTTP_{response.status_code}"
                    fault_observations[outcome] = fault_observations.get(outcome, 0) + 1
                    sleep(2)
                    continue
                if latency or db_latency or memory:
                    if not response.is_success or response.elapsed.total_seconds() < fault_latency_ms / 1000:
                        raise RuntimeError(f"The injected {service} request did not return a delayed success")
                else:
                    if response.status_code != expected_status:
                        raise RuntimeError(f"The injected order request did not return HTTP {expected_status}")
                    if user_unavailable and checkout_status != 503:
                        raise RuntimeError("The checkout did not report the unavailable user dependency")
                incidents = [item for item in matching_incidents() if item["id"] not in before]
                if incidents:
                    if len(incidents) != 1 or incidents[0]["detection_mode"] != args.mode:
                        raise RuntimeError("Unexpected incident count or configured detection mode")
                    incident = incidents[0]
                    observed_ms = round((monotonic() - started) * 1000)
                    detected_at = datetime.fromisoformat(incident["detected_at"])
                    if detected_at.tzinfo is None:
                        detected_at = detected_at.replace(tzinfo=UTC)
                    report_progress(
                        "incident_observed", scenario=args.scenario, service=service, incident_id=incident["id"],
                        detected_at=detected_at.isoformat(),
                        detection_ms=round((detected_at - injected_at).total_seconds() * 1000),
                    )
                    evidence = get(f"/incidents/{incident['id']}/signals")["metrics"]
                    if latency and (incident["severity"] != "HIGH" or len(evidence) < 2
                                    or any(row["p99_ms"] <= 2000 for row in evidence[:2])):
                        raise RuntimeError("Expected a HIGH latency incident with two violating p99 measurements")
                    if pool and (incident["severity"] != "HIGH" or not evidence
                                 or evidence[0]["metric_name"] != "db_connection_pool_available"
                                 or not 0 <= evidence[0]["value"] <= 2):
                        raise RuntimeError("Expected a HIGH exhaustion incident with observed pool pressure")
                    if db_latency and (incident["severity"] != "HIGH" or not evidence
                                       or evidence[0]["metric_name"] != "db_query_p99_ms"
                                       or evidence[0]["value"] <= 1000):
                        raise RuntimeError("Expected a HIGH incident with measured PostgreSQL query latency")
                    if cache and (incident["severity"] != "HIGH" or not evidence
                                  or evidence[0]["metric_name"] != "redis_operations_error_rate"
                                  or not 0.05 < evidence[0]["value"] <= 1):
                        raise RuntimeError("Expected a HIGH incident with measured Redis operation errors")
                    if user_unavailable and (incident["severity"] != "CRITICAL" or len(evidence) < 2 or any(
                        row["metric_name"] != "service_health_up" or row["value"] != 0 for row in evidence
                    )):
                        raise RuntimeError("Expected a CRITICAL incident with two failed user-service health checks")
                    cascade_evidence = {"user-service", "order-service", "api-gateway"}
                    if cascade and (incident["severity"] != "HIGH" or {
                        row["service"] for row in evidence if row["metric_name"] == "cascade_error_rate"
                        and row["value"] > 0.05
                    } != cascade_evidence):
                        raise RuntimeError("Expected a HIGH incident linking all three cascade measurements")
                    if memory and (incident["severity"] != "MEDIUM" or not evidence or any(
                        row["metric_name"] != "process_resident_memory_bytes" or row["value"] <= 500_000_000
                        or row["p99_ms"] <= 500 for row in evidence
                    )):
                        raise RuntimeError("Expected a MEDIUM incident linking resident memory and degraded latency")
                    details = {}
                    if pool or db_latency or stopped_service or cascade or memory:
                        original_ids = {row["id"] for row in evidence}
                        while monotonic() < deadline:
                            active = [item["id"] for item in matching_incidents() if item["id"] not in before]
                            if active != [incident["id"]]:
                                raise RuntimeError(f"The {service} fault generated another incident")
                            evidence = get(f"/incidents/{incident['id']}/signals")["metrics"]
                            evidence_ids = {row["id"] for row in evidence}
                            if not original_ids <= evidence_ids:
                                raise RuntimeError("The active incident lost its original measurements")
                            if evidence_ids > original_ids:
                                details["deduplicated"] = True
                                break
                            sleep(2)
                        if not details:
                            raise RuntimeError("No later measurement was linked before the fault expired")
                    analysis = client.post(
                        f"{api}/demo/incidents/{incident['id']}/analysis", headers=authorization,
                        json={"mode": "offline"},
                    ).raise_for_status().json()
                    expected_diagnosis = {
                        "S1": ("order-service", "CODE_ERROR"),
                        "S2": ("order-service", "UNKNOWN"),
                        "S3": ("postgresql", "RESOURCE_EXHAUSTION"),
                        "S4": ("postgresql", "RESOURCE_EXHAUSTION"),
                        "S5": ("redis", "DEPENDENCY_FAILURE"),
                        "S6": ("user-service", "SERVICE_UNAVAILABLE"),
                        "S7": ("user-service", "CASCADING"),
                        "S8": ("order-service", "RESOURCE_EXHAUSTION"),
                    }[args.scenario]
                    if (analysis["affected_component"], analysis["failure_type"]) != expected_diagnosis:
                        raise RuntimeError(f"The offline diagnosis did not return {expected_diagnosis}")
                    cited_ids = {item["id"] for item in analysis["evidence_used"]}
                    if not cited_ids or (rule and cited_ids - {row["id"] for row in evidence}):
                        raise RuntimeError("The offline diagnosis did not cite linked measurements")
                    if cascade and {item["service"] for item in analysis["evidence_used"]} != cascade_evidence:
                        raise RuntimeError("The cascade diagnosis did not cite each affected service")
                    for field, selected in (
                        ("db_connection_pool_available", pool), ("db_query_p99_ms", db_latency),
                        ("redis_operations_error_rate", cache), ("service_health_up", user_unavailable),
                        ("resident_memory_bytes", memory),
                    ):
                        if selected:
                            details[field] = [row["value"] for row in evidence]
                    if latency or db_latency or memory:
                        details["request_p99_ms"] = [row["p99_ms"] for row in evidence]
                    if cascade:
                        details["cascade_error_rate"] = [
                            {"service": row["service"], "rate": row["value"], "id": row["id"]} for row in evidence
                        ]
                    if memory:
                        details["baseline_resident_memory_bytes"] = baseline_rss
                    recover()
                    fault_needs_clear = False
                    if cache:
                        recovery_deadline = monotonic() + 90
                        while monotonic() < recovery_deadline:
                            recovered_request = client.get(order)
                            rolling_rate = client.get(metrics_url).raise_for_status().json().get(
                                "redis_operations_error_rate"
                            )
                            if recovered_request.is_success and rolling_rate == 0:
                                details["recovered_request_status"] = recovered_request.status_code
                                details["recovered_redis_operations_error_rate"] = rolling_rate
                                break
                            sleep(2)
                        else:
                            raise RuntimeError("Redis operations or order requests did not recover")
                    if user_unavailable:
                        recovery_deadline = monotonic() + 90
                        while monotonic() < recovery_deadline:
                            recovered_request = client.get(order)
                            recovered_polls = get(f"/services/{service}/metrics?limit=1")["items"]
                            if (recovered_request.is_success and recovered_polls and recovered_polls[0]["request_count"]
                                    and recovered_polls[0]["p99_ms"] is not None
                                    and client.get(user_checkout).is_success):
                                details["recovered_request_status"] = recovered_request.status_code
                                details["recovered_snapshot_id"] = recovered_polls[0]["id"]
                                break
                            sleep(2)
                        else:
                            raise RuntimeError("The user service did not recover through the gateway and collector")
                    if cascade:
                        recovered_request = client.get(order).raise_for_status()
                        if recovered_request.json().get("user", {}).get("user_id") != "1":
                            raise RuntimeError("The recovered gateway checkout did not include the upstream user")
                        details["recovered_request_status"] = recovered_request.status_code
                    if memory:
                        recovered_request = client.get(order).raise_for_status()
                        recovered_rss = client.get(metrics_url).raise_for_status().json()["process_resident_memory_bytes"]
                        if recovered_rss > 500_000_000 or recovered_request.elapsed.total_seconds() >= 0.8:
                            raise RuntimeError("Order-service memory or request latency did not return below threshold")
                        details["recovered_resident_memory_bytes"] = recovered_rss
                        details["recovered_request_ms"] = round(recovered_request.elapsed.total_seconds() * 1000)
                    if pool:
                        client.get(order).raise_for_status()
                        recovered = client.get(args.order + "/metrics").raise_for_status().json()
                        if recovered["db_connection_pool_available"] <= 2:
                            raise RuntimeError("The order connection pool did not recover after clearing the fault")
                        details["recovered_pool_slots"] = recovered["db_connection_pool_available"]
                    if db_latency:
                        recovered_request = client.get(order).raise_for_status()
                        if recovered_request.elapsed.total_seconds() >= 1:
                            raise RuntimeError(f"The {service} request remained slow after clearing PostgreSQL latency")
                        details["recovered_request_ms"] = round(recovered_request.elapsed.total_seconds() * 1000)
                    if db_latency and user_branch:
                        details["baseline_query_p99_ms"] = baseline_query_p99
                        details["recovered_query_p99_ms"] = client.get(
                            metrics_url, headers=chaos,
                        ).raise_for_status().json()["db_query_p99_ms"]
                        if not 0 < details["recovered_query_p99_ms"] < 1000:
                            raise RuntimeError("The PostgreSQL query metrics did not recover")
                    client.patch(f"{api}/incidents/{incident['id']}", headers=engineer_auth,
                                 json={"status": "RESOLVED"}).raise_for_status()
                    if get(f"/incidents/{incident['id']}")["status"] != "RESOLVED":
                        raise RuntimeError("The saved incident did not reach RESOLVED")
                    if analysis is not None:
                        saved = get(f"/demo/incidents/{incident['id']}/investigation")["diagnosis"]
                        if saved != analysis:
                            raise RuntimeError("The saved diagnosis differed after resolution")
                    incident_ids = {
                        item["id"] for item in get("/incidents?limit=100")["items"]
                    } - before_all
                    hybrid_evidence = {}
                    if args.mode == "HYBRID_CORRELATION":
                        hybrid_evidence = next(
                            (event["event_metadata"] for event in get(f"/incidents/{incident['id']}/events")
                             if event["event_type"] == "DETECTED" and event.get("event_metadata")),
                            {},
                        )
                        if not hybrid_evidence.get("contributing_signals"):
                            raise RuntimeError("Hybrid incident did not retain the contributing signals")
                    return {
                        "scenario": args.scenario, "mode": args.mode, "incident_id": incident["id"],
                        "incident_severity": incident["severity"],
                        "incident_count": len(incident_ids),
                        "additional_incident_ids": sorted(incident_ids - {incident["id"]}),
                        "acceptance_passed": len(incident_ids) == 1 or args.scenario not in {"S3", "S5", "S6", "S7", "S8"},
                        "final_status": "RESOLVED",
                        "saved_diagnosis_verified": True,
                        "healthy_requests": healthy_requests, "observed_detection_ms": observed_ms,
                        "additional_baseline_incident_ids": sorted(baseline_incidents),
                        "injected_at": injected_at.isoformat(), "detected_at": detected_at.isoformat(),
                        "detection_ms": round((detected_at - injected_at).total_seconds() * 1000),
                        "correlation_score": incident["correlation_score"],
                        "service": service,
                        "affected_component": analysis["affected_component"],
                        "failure_type": analysis["failure_type"],
                        **hybrid_evidence,
                        **details,
                        "linked_evidence": [row["id"] for row in evidence],
                        "offline_analysis_ms": analysis["analysis_duration_ms"],
                        "cited_evidence": [item["id"] for item in analysis["evidence_used"]],
                    }
                sleep(2)
            if args.formal:
                report_progress("fault_window_finished", scenario=args.scenario, service=service,
                                fault_observations=fault_observations)
                if not fault_observations.get("expected_fault"):
                    raise RuntimeError(f"The workload did not confirm the injected fault: {fault_observations}")
                return study_measurement(args, get, service, before_all, samples, injected_at, healthy_requests,
                                         fault_observations)
            return {"scenario": args.scenario, "mode": args.mode, "healthy_requests": healthy_requests,
                    "observed_detection_ms": None, "observation_seconds": args.observation_seconds}
        finally:
            if fault_needs_clear:
                original_error = sys.exception()
                try:
                    recover()
                except (httpx.HTTPError, subprocess.SubprocessError) as cleanup_error:
                    if original_error is None:
                        raise
                    original_error.add_note(f"Could not confirm fault cleanup: {type(cleanup_error).__name__}")


def measure_both_s4(args: argparse.Namespace) -> dict[str, object]:
    barrier = Barrier(2)

    def branch(service: str) -> dict[str, object]:
        try:
            return measure(argparse.Namespace(**{**vars(args), "s4_service": service}), barrier)
        except BaseException:
            barrier.abort()
            raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        reports = list(executor.map(branch, ("order", "user")))
    observed = [row["observed_detection_ms"] for row in reports]
    return {
        "scenario": "S4", "mode": args.mode, "branches": reports,
        "observed_detection_ms": max(observed) if all(value is not None for value in observed) else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", type=local_url, required=True)
    parser.add_argument("--gateway", type=local_url, required=True)
    parser.add_argument("--order", type=local_url, required=True)
    parser.add_argument("--user", type=local_url)
    parser.add_argument("--s4-service", choices=["order", "user", "both"], default="order")
    parser.add_argument("--mode", choices=["THRESHOLD_ONLY", "HYBRID_CORRELATION"], required=True)
    parser.add_argument("--scenario", choices=["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"], default="S1")
    parser.add_argument("--compose-project", help="Isolated reliai-verify-* project for S5 and S6")
    parser.add_argument("--chaos-token", default=os.getenv("RELIAI_SMOKE_CHAOS_TOKEN", "reliai-local-verification"))
    parser.add_argument("--baseline-seconds", type=positive_duration, default=60)
    parser.add_argument("--observation-seconds", type=positive_duration, default=100)
    parser.add_argument("--require-clean", action="store_true", help="Reject a trial with an open incident at startup")
    parser.add_argument("--formal", action="store_true", help="Collect study alerts over the full observation window")
    args = parser.parse_args()
    if args.s4_service != "order" and (args.scenario != "S4" or not args.user):
        parser.error("The S4 user and joint branches require --scenario S4 and --user URL")
    if args.scenario == "S7" and not args.user:
        parser.error("S7 requires --user URL")
    if args.scenario in ("S5", "S6") and not re.fullmatch(r"reliai-verify-[a-z0-9-]+", args.compose_project or ""):
        parser.error("S5 and S6 require --compose-project with an isolated reliai-verify-* project")
    if not args.formal and args.scenario != "S1" and args.mode != "THRESHOLD_ONLY":
        parser.error(f"{args.scenario} currently supports THRESHOLD_ONLY")
    report = measure_both_s4(args) if args.s4_service == "both" else measure(args)
    print(json.dumps(report, indent=2))
    if report["observed_detection_ms"] is None:
        raise SystemExit(1)
    if report.get("acceptance_passed") is False:
        raise RuntimeError("The scenario generated an additional incident")


if __name__ == "__main__":
    main()
