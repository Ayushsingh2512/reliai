"""Run reproducible paired detection trials on fresh local Compose projects."""

import argparse
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = tuple(f"S{number}" for number in range(1, 9))
DETECTION_MODES = ("THRESHOLD_ONLY", "HYBRID_CORRELATION")
RCA_MODES = ("RCA_BASELINE", "RCA_AI", "RCA_AI_NO_EVIDENCE", "RCA_AI_NO_GRAPH", "RCA_AGENT")
BUILT_SERVICES = ("backend", "user-service", "order-service", "api-gateway")
PORT_VARIABLES = ("API", "WORKBENCH", "GATEWAY", "ORDER", "PROMETHEUS")
DOCKER = ("docker", "--context", "desktop-linux")


def source_fingerprint() -> str:
    roots = ("backend/app", "backend/alembic", "demo-services", "observability")
    paths = [ROOT / name for name in (
        "docker-compose.yml", "docker-compose.verify.yml", "experiments/s1_smoke.py", "experiments/runner.py",
    )]
    for name in roots:
        paths.extend(path for path in (ROOT / name).rglob("*")
                     if path.is_file() and path.suffix in (".py", ".txt", ".yml", ".yaml"))
    fingerprint = hashlib.sha256()
    for path in sorted(paths):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
        fingerprint.update(b"\0")
        fingerprint.update(hashlib.sha256(path.read_bytes()).digest())
    return fingerprint.hexdigest()


def compose(project: str) -> tuple[str, ...]:
    return (*DOCKER, "compose", "--env-file", ".env.example", "-f", "docker-compose.yml",
            "-f", "docker-compose.verify.yml", "-p", project)


def available_ports() -> dict[str, str]:
    listeners = []
    try:
        for name in PORT_VARIABLES:
            listener = socket.socket()
            listeners.append((name, listener))
            listener.bind(("127.0.0.1", 0))
        return {name: str(listener.getsockname()[1]) for name, listener in listeners}
    finally:
        for _, listener in listeners:
            listener.close()


def trial_order(seed: int, repetitions: int):
    randomizer = random.Random(seed)
    for repetition in range(1, repetitions + 1):
        scenarios = list(SCENARIOS)
        randomizer.shuffle(scenarios)
        for scenario in scenarios:
            modes = list(DETECTION_MODES)
            randomizer.shuffle(modes)
            for mode in modes:
                yield repetition, scenario, mode


def wait_healthy(ports: dict[str, str], timeout: int) -> None:
    urls = {
        "database": f"http://127.0.0.1:{ports['API']}/health/db",
        "orders": f"http://127.0.0.1:{ports['GATEWAY']}/api/orders/A100",
        "users": f"http://127.0.0.1:{ports['GATEWAY']}/api/users/1",
        "prometheus": f"http://127.0.0.1:{ports['PROMETHEUS']}/api/v1/targets",
    }
    deadline = monotonic() + timeout
    last_check = "startup"
    with httpx.Client(timeout=5, trust_env=False) as client:
        while monotonic() < deadline:
            try:
                for last_check, url in urls.items():
                    response = client.get(url).raise_for_status()
                targets = response.json()["data"]["activeTargets"]
                if len(targets) == 4 and all(target["health"] == "up" for target in targets):
                    return
            except httpx.HTTPError:
                pass
            sleep(3)
    raise RuntimeError(f"Readiness deadline exceeded during {last_check}")


def run_trial(args: argparse.Namespace, repetition: int, scenario: str, mode: str) -> dict:
    project = f"reliai-verify-eval-{scenario.lower()}-{repetition}-{uuid4().hex[:10]}"
    ports = available_ports()
    env = {**os.environ, **{f"RELIAI_VERIFY_{name}_PORT": port for name, port in ports.items()},
           "RELIAI_VERIFY_ENV_FILE": ".env.example", "RELIAI_VERIFY_DETECTION_MODE": mode,
           "RELIAI_VERIFY_COLLECTOR_INTERVAL_SECONDS": str(args.collector_interval)}
    report = {
        "repetition": repetition, "scenario": scenario, "mode": mode, "project": project, "ports": ports,
        "started_at": datetime.now(UTC).isoformat(), "image_ids": args.image_ids,
        "collector_interval_seconds": args.collector_interval, "baseline_seconds": args.baseline_seconds,
        "observation_seconds": args.observation_seconds,
        "workload": "Sequential gateway requests, two-second pause between requests before detection",
    }
    command = compose(project)
    try:
        for service, image in args.image_ids.items():
            subprocess.run((*DOCKER, "image", "tag", image, f"{project}-{service}:latest"),
                           cwd=ROOT, check=True, timeout=60, stdout=sys.stderr)
        subprocess.run((*command, "up", "-d", "--no-build", "backend", "api-gateway", "prometheus",
                        "otel-collector"), cwd=ROOT, env=env, check=True, timeout=180, stdout=sys.stderr)
        wait_healthy(ports, args.startup_timeout)
        smoke = (
            "--scenario", scenario, "--mode", mode, "--baseline-seconds", str(args.baseline_seconds),
            "--observation-seconds", str(args.observation_seconds), "--require-clean",
        )
        if scenario == "S4":
            smoke += ("--s4-service", "both")
        if scenario in ("S5", "S6"):
            invocation = (
                sys.executable, "experiments/s1_smoke.py", *smoke, "--compose-project", project,
                "--api", f"http://127.0.0.1:{ports['API']}", "--gateway", f"http://127.0.0.1:{ports['GATEWAY']}",
                "--order", f"http://127.0.0.1:{ports['ORDER']}",
            )
            source = None
        else:
            invocation = (*command, "exec", "-T", "backend", "python", "-", *smoke,
                          "--api", "http://backend:8000", "--gateway", "http://api-gateway:8000",
                          "--order", "http://order-service:8000", "--user", "http://user-service:8000")
            source = (ROOT / "experiments/s1_smoke.py").read_text(encoding="utf-8")
        result = subprocess.run(invocation, cwd=ROOT, env=env, input=source, text=True, encoding="utf-8",
                                check=False, capture_output=True,
                                timeout=args.baseline_seconds + args.observation_seconds + 240)
        report["observations"] = [
            json.loads(line.removeprefix("SMOKE_EVENT "))
            for line in result.stderr.splitlines() if line.startswith("SMOKE_EVENT ")
        ]
        if result.stdout.strip():
            report["measurement"] = json.loads(result.stdout)
        if result.returncode and report.get("measurement") and report["measurement"]["observed_detection_ms"] is None:
            report["status"] = "not_detected"
        elif result.returncode:
            report["status"] = "failed"
            report["failure"] = result.stderr.strip().splitlines()[-1:] or ["Smoke exited without a result"]
        else:
            report["status"] = "completed"
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        report["status"] = "failed"
        report["failure"] = [str(exc)]
    finally:
        try:
            stop = subprocess.run((*command, "stop"), cwd=ROOT, env=env, timeout=90, check=False, stdout=sys.stderr)
            if stop.returncode:
                report["cleanup"] = f"Compose stop exited with {stop.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            report["cleanup"] = type(exc).__name__
        report["finished_at"] = datetime.now(UTC).isoformat()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-project", required=True, help="Project containing the current built source images")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=5)
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=SCENARIOS)
    parser.add_argument("--collector-interval", type=int, default=10)
    parser.add_argument("--baseline-seconds", type=int, default=110)
    parser.add_argument("--observation-seconds", type=int, default=600)
    parser.add_argument("--startup-timeout", type=int, default=420)
    args = parser.parse_args()
    args.image_ids = {
        service: subprocess.check_output(
            (*DOCKER, "image", "inspect", f"{args.image_project}-{service}:latest", "--format", "{{.Id}}"),
            cwd=ROOT, text=True, timeout=45,
        ).strip() for service in BUILT_SERVICES
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as results:
        def write(record: dict) -> None:
            print(json.dumps(record), file=results, flush=True)

        write({"type": "plan", "seed": args.seed, "planned_detection_runs": 80, "planned_rca_runs": 200,
               "selected_scenarios": args.scenarios, "requested_repetitions": args.repetitions,
               "source_sha256": source_fingerprint(),
               "rca_modes": RCA_MODES,
               "rca_status": "study pending: identical experiment inputs, live provider, and blind grading"})
        for repetition, scenario, mode in trial_order(args.seed, args.repetitions):
            if scenario not in args.scenarios:
                continue
            print(f"{scenario} repetition {repetition} {mode}", file=sys.stderr, flush=True)
            if scenario != "S1" and mode == "HYBRID_CORRELATION":
                write({"type": "detection", "repetition": repetition, "scenario": scenario, "mode": mode,
                       "status": "blocked", "failure": ["Scenario has no verified hybrid configuration"]})
                continue
            write({"type": "detection", **run_trial(args, repetition, scenario, mode)})
        rca_randomizer = random.Random(args.seed + 1)
        for repetition in range(1, args.repetitions + 1):
            for scenario in args.scenarios:
                modes = list(RCA_MODES)
                rca_randomizer.shuffle(modes)
                for mode in modes:
                    reason = (
                        "Comparative RCA inputs and grading workflow are pending" if mode == "RCA_BASELINE"
                        else "Live-provider comparative RCA and grading are pending"
                    )
                    write({"type": "rca", "repetition": repetition, "scenario": scenario, "mode": mode,
                           "status": "blocked", "failure": [reason]})


if __name__ == "__main__":
    main()
