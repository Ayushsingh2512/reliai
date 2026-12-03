"""Measure one controlled S1 run in an isolated local stack."""

import argparse
import json
import os
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx


def local_url(value: str) -> str:
    url = urlsplit(value)
    local_hosts = {"localhost", "127.0.0.1", "::1", "backend", "api-gateway", "order-service"}
    if url.scheme != "http" or url.hostname not in local_hosts or url.username:
        raise argparse.ArgumentTypeError("Use an HTTP URL on loopback or a demo Compose service name")
    return value.rstrip("/")


def positive_duration(value: str) -> int:
    duration = int(value)
    if not 1 <= duration <= 1800:
        raise argparse.ArgumentTypeError("Duration must be between 1 and 1800 seconds")
    return duration


def measure(args: argparse.Namespace) -> dict[str, object]:
    with httpx.Client(timeout=15) as client:
        api = args.api + "/api/v1"
        identity = {"email": f"smoke-{uuid4()}@example.com", "password": "S1-Local-Measurement-Only"}
        client.post(f"{api}/auth/register", json=identity).raise_for_status()
        token = client.post(f"{api}/auth/login", json=identity).raise_for_status().json()["access_token"]
        authorization = {"Authorization": f"Bearer {token}"}
        chaos = {"X-Chaos-Token": args.chaos_token}

        def get(path: str):
            return client.get(api + path, headers=authorization).raise_for_status().json()

        order = args.gateway + "/api/orders/A100"
        control = args.order + "/chaos"
        client.delete(control, headers=chaos).raise_for_status()
        before = {incident["id"] for incident in get("/demo/detected-incidents")}
        healthy_until = monotonic() + args.baseline_seconds
        baseline_deadline = healthy_until + 90
        healthy_requests = 0
        while monotonic() < healthy_until:
            if monotonic() >= baseline_deadline:
                raise RuntimeError("The gateway could not sustain a healthy baseline")
            try:
                healthy = client.get(order).is_success
            except httpx.RequestError:
                healthy = False
            if healthy:
                healthy_requests += 1
            else:
                healthy_until = monotonic() + args.baseline_seconds
                healthy_requests = 0
            sleep(2)
        samples = get("/services/order-service/metrics?limit=1")["items"]
        if not samples or not samples[0]["request_count"] or samples[0]["error_rate"] != 0.0:
            raise RuntimeError("The collector did not record a healthy order-service baseline")

        started = monotonic()
        try:
            client.post(control, headers=chaos, json={
                "mode": "crash", "duration_seconds": args.observation_seconds,
            }).raise_for_status()
            while monotonic() < started + args.observation_seconds:
                if client.get(order).status_code != 500:
                    raise RuntimeError("The injected order request did not return HTTP 500")
                incidents = [item for item in get("/demo/detected-incidents") if item["id"] not in before]
                if incidents:
                    if len(incidents) != 1 or incidents[0]["detection_mode"] != args.mode:
                        raise RuntimeError("Unexpected incident count or configured detection mode")
                    incident = incidents[0]
                    observed_ms = round((monotonic() - started) * 1000)
                    analysis = client.post(f"{api}/demo/incidents/{incident['id']}/analysis", headers=authorization,
                                           json={"mode": "offline"}).raise_for_status().json()
                    client.delete(control, headers=chaos).raise_for_status()
                    client.patch(f"{api}/incidents/{incident['id']}", headers=authorization,
                                 json={"status": "RESOLVED"}).raise_for_status()
                    return {
                        "scenario": "S1", "mode": args.mode, "incident_id": incident["id"],
                        "healthy_requests": healthy_requests, "observed_detection_ms": observed_ms,
                        "correlation_score": incident["correlation_score"],
                        "offline_analysis_ms": analysis["analysis_duration_ms"],
                        "cited_evidence": [item["id"] for item in analysis["evidence_used"]],
                    }
                sleep(2)
            return {"scenario": "S1", "mode": args.mode, "healthy_requests": healthy_requests,
                    "observed_detection_ms": None, "observation_seconds": args.observation_seconds}
        finally:
            client.delete(control, headers=chaos).raise_for_status()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", type=local_url, required=True)
    parser.add_argument("--gateway", type=local_url, required=True)
    parser.add_argument("--order", type=local_url, required=True)
    parser.add_argument("--mode", choices=["THRESHOLD_ONLY", "HYBRID_CORRELATION"], required=True)
    parser.add_argument("--chaos-token", default=os.getenv("RELIAI_SMOKE_CHAOS_TOKEN", "reliai-local-verification"))
    parser.add_argument("--baseline-seconds", type=positive_duration, default=60)
    parser.add_argument("--observation-seconds", type=positive_duration, default=100)
    report = measure(parser.parse_args())
    print(json.dumps(report, indent=2))
    if report["observed_detection_ms"] is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
