"""Summarize observed paired detection trials without counting failed setup as a miss."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import median


def summarize(trials: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    final_conditions = {}
    pending_projects = {}
    outcomes = defaultdict(Counter)
    for trial in trials:
        if trial["type"] == "attempt":
            pending_projects[trial["project"]] = trial
        elif trial["type"] == "detection":
            key = (trial["scenario"], trial["mode"], trial.get("repetition", id(trial)))
            final_conditions[key] = trial
            pending_projects.pop(trial.get("project"), None)
            outcomes[key[:2]][trial["status"]] += 1
    for trial in pending_projects.values():
        condition = trial["scenario"], trial["mode"]
        outcomes[condition]["interrupted"] += 1
        groups.setdefault(condition, [])
    for trial in final_conditions.values():
        groups[trial["scenario"], trial["mode"]].append(trial)
    results = []
    for (scenario, mode), runs in sorted(groups.items()):
        status = Counter(run["status"] for run in runs)
        usable = status["completed"] + status["not_detected"]
        detection_times = []
        formal_windows = true_alerts = false_alerts = window_alerts = injected_failures = 0
        for run in runs:
            measurement = run.get("measurement") or {}
            samples = measurement.get("branches") or [measurement]
            if run.get("formal_study") and run["status"] in {"completed", "not_detected"}:
                formal_windows += 1
                baseline_ids = {alert for sample in samples for alert in sample.get("baseline_alert_ids", [])}
                grouped_alerts = defaultdict(bool)
                for sample in samples:
                    for alert in sample.get("alerts", []):
                        grouped_alerts[alert["id"]] |= alert["attributable"]
                true_alerts += sum(grouped_alerts.values())
                false_alerts += len(baseline_ids) + sum(not value for value in grouped_alerts.values())
                window_alerts += len(grouped_alerts)
                injected_failures += len(samples)
            if run["status"] != "completed":
                continue
            measurements = [sample["detection_ms"] for sample in samples if sample.get("detection_ms") is not None]
            if measurements:
                detection_times.append(max(measurements))
        detection_times.sort()
        results.append({
            "scenario": scenario, "mode": mode, "completed": status["completed"],
            "not_detected": status["not_detected"], "failed": status["failed"], "blocked": status["blocked"],
            "failed_attempts": outcomes[scenario, mode]["failed"],
            "interrupted_attempts": outcomes[scenario, mode]["interrupted"],
            "detection_rate": status["completed"] / usable if usable else None,
            "miss_rate": status["not_detected"] / usable if usable else None,
            "timing_samples": len(detection_times),
            "median_detection_ms": median(detection_times) if detection_times else None,
            "p75_detection_ms": detection_times[ceil(0.75 * len(detection_times)) - 1] if detection_times else None,
            "p95_detection_ms": detection_times[ceil(0.95 * len(detection_times)) - 1] if detection_times else None,
            "min_detection_ms": detection_times[0] if detection_times else None,
            "max_detection_ms": detection_times[-1] if detection_times else None,
            "formal_windows": formal_windows,
            "true_alerts": true_alerts if formal_windows else None,
            "false_alerts": false_alerts if formal_windows else None,
            "false_alarm_ratio": false_alerts / (false_alerts + true_alerts) if false_alerts + true_alerts else None,
            "alert_consolidation_ratio": (window_alerts / injected_failures
                                          if injected_failures and mode == "HYBRID_CORRELATION" else None),
        })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    with args.input.open(encoding="utf-8-sig") as source:
        results = summarize([json.loads(line) for line in source if line.strip()])
    print(json.dumps(results, indent=2))
    if args.csv and results:
        with args.csv.open("x", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=results[0].keys())
            writer.writeheader()
            writer.writerows(results)


if __name__ == "__main__":
    main()
