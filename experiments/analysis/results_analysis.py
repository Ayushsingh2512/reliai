"""Summarize observed paired detection trials without counting failed setup as a miss."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def summarize(trials: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for trial in trials:
        if trial["type"] == "detection":
            groups[trial["scenario"], trial["mode"]].append(trial)
    results = []
    for (scenario, mode), runs in sorted(groups.items()):
        status = Counter(run["status"] for run in runs)
        usable = status["completed"] + status["not_detected"]
        detection_times = []
        for run in runs:
            if run["status"] != "completed":
                continue
            samples = run["measurement"].get("branches") or [run["measurement"]]
            measurements = [sample["detection_ms"] for sample in samples if "detection_ms" in sample]
            if measurements:
                detection_times.append(min(measurements))
        results.append({
            "scenario": scenario, "mode": mode, "completed": status["completed"],
            "not_detected": status["not_detected"], "failed": status["failed"], "blocked": status["blocked"],
            "detection_rate": status["completed"] / usable if usable else None,
            "miss_rate": status["not_detected"] / usable if usable else None,
            "timing_samples": len(detection_times),
            "median_detection_ms": median(detection_times) if detection_times else None,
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
