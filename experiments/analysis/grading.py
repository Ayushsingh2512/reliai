"""Create blind grading packets and calculate agreement from paired reviewer scores."""

import argparse
import json
import random
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import mean, median

DIMENSIONS = ("actionability", "impact", "risk")


def make_packet(rows, seed):
    eligible = [row for row in rows if row.get("type") == "rca" and row.get("status") == "completed"
                and not row.get("is_mock", False) and isinstance(row.get("diagnosis"), dict)]
    random.Random(seed).shuffle(eligible)
    packet, key = [], []
    for index, row in enumerate(eligible, start=1):
        identifier = f"R{index:04d}"
        # Explicit selection excludes mode, provider, confidence timing and original identifiers.
        payload = row["diagnosis"]
        citations = [{name: item[name] for name in ("kind", "service", "observation") if name in item}
                     for item in row.get("evidence_used", [])]
        packet.append({
            "review_id": identifier,
            "scenario": row["scenario"],
            "diagnosis": {field: payload[field] for field in (
                "root_cause_summary", "affected_component", "failure_type", "suggested_investigation",
            ) if field in payload},
            "evidence_used": citations,
            "rca_correct": None,
            "affected_component_correct": None,
            "evidence_relevance_scores": [None for item in citations],
            "remediation_recommendations": payload.get("remediation_recommendations", []),
            "scores": dict.fromkeys(DIMENSIONS),
        })
        key.append({"review_id": identifier, "scenario": row["scenario"], "repetition": row["repetition"],
                    "mode": row["mode"], "is_mock": row.get("is_mock", False),
                    "confidence": payload.get("confidence"), "analysis_duration_ms": row.get("analysis_duration_ms"),
                    "citation_count": len(citations)})
    return packet, key


def kappa(first, second):
    if not first or len(first) != len(second):
        return None
    left, right = Counter(first), Counter(second)
    count = len(first)
    expected = sum(left[score] * right[score] for score in (1, 2, 3)) / count ** 2
    observed = sum(a == b for a, b in zip(first, second, strict=True)) / count
    return (observed - expected) / (1 - expected) if expected < 1 else None


def agreement(first, second):
    if len({row["review_id"] for row in first}) != len(first) or len({row["review_id"] for row in second}) != len(second):
        raise ValueError("Each reviewer must submit one row per review ID")
    if {row["review_id"] for row in first} != {row["review_id"] for row in second}:
        raise ValueError("Reviewers must score the same blind packet")
    right = {row["review_id"]: row["scores"] for row in second}
    results = {}
    for dimension in DIMENSIONS:
        scores = [(row["scores"][dimension], right[row["review_id"]][dimension]) for row in first]
        paired = [(a, b) for a, b in scores if type(a) is int and type(b) is int and a in (1, 2, 3) and b in (1, 2, 3)]
        results[dimension] = {"paired": len(paired), "unscored": len(scores) - len(paired),
                              "kappa": kappa([a for a, _ in paired], [b for _, b in paired])}
    return results


def accuracy_summary(reviews, key):
    by_id = {row["review_id"]: row for row in reviews}
    if len(by_id) != len(reviews) or len({row["review_id"] for row in key}) != len(key):
        raise ValueError("Review and key IDs must occur once")
    if set(by_id) != {row["review_id"] for row in key}:
        raise ValueError("Review IDs must match the coordinator key")
    modes = defaultdict(list)
    for condition in key:
        review = by_id[condition["review_id"]]
        if len(review["evidence_relevance_scores"]) != condition["citation_count"]:
            raise ValueError("Review must include one evidence score slot for every cited item")
        modes[condition["mode"]].append((review, condition))
    output = {}
    for mode, cases in sorted(modes.items()):
        correct = [review["rca_correct"] for review, _ in cases if type(review["rca_correct"]) is bool]
        components = [review["affected_component_correct"] for review, _ in cases
                      if type(review["affected_component_correct"]) is bool]
        brier = [(condition["confidence"] - int(review["rca_correct"])) ** 2 for review, condition in cases
                 if condition["confidence"] is not None and type(review["rca_correct"]) is bool]
        relevance = [score for review, _ in cases for score in review["evidence_relevance_scores"]
                     if type(score) is int and score in (0, 1)]
        timings = sorted(condition["analysis_duration_ms"] for _, condition in cases
                         if condition["analysis_duration_ms"] is not None)
        remediation = {}
        for dimension in DIMENSIONS:
            ratings = [review["scores"][dimension] for review, _ in cases
                       if type(review["scores"][dimension]) is int and review["scores"][dimension] in (1, 2, 3)]
            remediation[dimension] = {"grades": len(ratings), "mean": mean(ratings) if ratings else None}
        output[mode] = {
            "outputs": len(cases),
            "root_cause_identification_rate": mean(correct) if correct else None,
            "root_cause_grades": len(correct),
            "affected_component_accuracy": mean(components) if components else None,
            "component_grades": len(components),
            "brier_score": mean(brier) if brier else None,
            "calibration_samples": len(brier),
            "evidence_relevance_rate": mean(relevance) if relevance else None,
            "evidence_items_graded": len(relevance),
            "remediation": remediation,
            "timing_samples": len(timings),
            "median_analysis_ms": median(timings) if timings else None,
            "p95_analysis_ms": timings[ceil(0.95 * len(timings)) - 1] if timings else None,
            "max_analysis_ms": timings[-1] if timings else None,
        }
    return output


def write_new(path, data):
    with path.open("x", encoding="utf-8") as destination:
        json.dump(data, destination, indent=2)
        destination.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    packet = subcommands.add_parser("packet")
    packet.add_argument("results", type=Path)
    packet.add_argument("--packet", required=True, type=Path)
    packet.add_argument("--answer-key", required=True, type=Path)
    packet.add_argument("--seed", type=int, default=20261204)
    compare = subcommands.add_parser("agreement")
    compare.add_argument("first", type=Path)
    compare.add_argument("second", type=Path)
    results = subcommands.add_parser("accuracy", help="Score a submitted or adjudicated reviewer packet")
    results.add_argument("review", type=Path)
    results.add_argument("answer_key", type=Path)
    args = parser.parse_args()
    if args.command == "packet":
        rows = [json.loads(line) for line in args.results.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        reviews, key = make_packet(rows, args.seed)
        if not reviews:
            parser.error("The selected results contain no completed RCA evaluations")
        if args.packet.resolve() == args.answer_key.resolve() or args.packet.exists() or args.answer_key.exists():
            parser.error("Choose two different output paths that do not exist")
        write_new(args.packet, reviews)
        write_new(args.answer_key, key)
    elif args.command == "agreement":
        first = json.loads(args.first.read_text(encoding="utf-8-sig"))
        second = json.loads(args.second.read_text(encoding="utf-8-sig"))
        print(json.dumps(agreement(first, second), indent=2))
    else:
        review = json.loads(args.review.read_text(encoding="utf-8-sig"))
        key = json.loads(args.answer_key.read_text(encoding="utf-8-sig"))
        print(json.dumps(accuracy_summary(review, key), indent=2))


if __name__ == "__main__":
    main()
