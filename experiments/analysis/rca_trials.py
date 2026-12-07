"""Evaluate the five RCA conditions against one frozen evidence package per trial."""

import argparse
import asyncio
import hashlib
import json
import os
import random
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel

from app.config import settings
from app.core.diagnosis_provider import Evidence, ProviderUnavailable, request_live_provider
from app.core.study_rca import (
    AgentReply,
    AlertContext,
    StudyDiagnosis,
    StudyRcaMode,
    run_study_rca,
)


def mock_provider(alert, evidence, mode):
    calls = 0

    async def generate(_prompt: str, output: type[BaseModel]) -> BaseModel:
        nonlocal calls
        calls += 1
        if output is AgentReply and calls == 1:
            return AgentReply(read="metrics")
        visible_metrics = [row.id for row in evidence if row.kind.casefold() == "metric"]
        result = StudyDiagnosis(
            root_cause_summary="The mock provider reports an unknown cause.",
            affected_component=alert.affected_service, failure_type="UNKNOWN", confidence=0.3,
            citation_ids=[] if mode is StudyRcaMode.NO_EVIDENCE else visible_metrics[:1],
            suggested_investigation=["Review the service's observed metrics."],
        )
        return AgentReply(diagnosis=result) if output is AgentReply else result

    return generate


async def evaluate(context, mode, provider):
    if not context:
        return {"status": "blocked", "failure": "No frozen threshold evidence package"}
    if mode is not StudyRcaMode.BASELINE and provider == "none":
        return {"status": "blocked", "failure": "A comparative provider was not selected"}
    alert = AlertContext.model_validate(context["alert"])
    evidence = [Evidence.model_validate(row) for row in context["evidence"]]
    generate = mock_provider(alert, evidence, mode) if provider == "mock" else request_live_provider
    started_at = datetime.now(UTC)
    started = perf_counter()
    try:
        diagnosis, citations, calls = await run_study_rca(
            mode, alert, evidence, generate, timeout_seconds=settings.llm_timeout_seconds,
            max_tool_calls=settings.rca_agent_max_tool_calls, max_iterations=settings.rca_agent_max_iterations,
        )
    except ProviderUnavailable as exc:
        return {"status": "blocked", "failure": str(exc)}
    is_mock = provider == "mock" and mode is not StudyRcaMode.BASELINE
    return {
        "status": "completed", "incident_id": context["incident_id"], "is_mock": is_mock,
        "model_used": None if mode is StudyRcaMode.BASELINE else "mock" if is_mock else settings.llm_model,
        "diagnosis": diagnosis.model_dump(mode="json"),
        "evidence_used": [item.model_dump(mode="json") for item in citations], "tool_calls": calls,
        "started_at": started_at.isoformat(), "completed_at": datetime.now(UTC).isoformat(),
        "analysis_duration_ms": round((perf_counter() - started) * 1000),
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("detection_results", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=("none", "mock", "live"), default="none")
    parser.add_argument("--resume", action="store_true", help="Skip completed evaluations in the same study")
    args = parser.parse_args()
    records = [json.loads(line) for line in args.detection_results.read_text(encoding="utf-8-sig").splitlines()
               if line.strip()]
    plan = records[0]
    if not plan.get("formal_study"):
        parser.error("A formal study result file is required")
    threshold = {(row["scenario"], row["repetition"]): row for row in records[1:]
                 if row.get("type") == "detection" and row.get("mode") == "THRESHOLD_ONLY"}
    manifest = {
        "type": "rca_plan", "detection_plan": plan, "provider": args.provider,
        "model": settings.llm_model if args.provider == "live" else None,
        "temperature": 0, "timeout_seconds": settings.llm_timeout_seconds,
        "max_tool_calls": settings.rca_agent_max_tool_calls, "max_iterations": settings.rca_agent_max_iterations,
    }
    completed = {}
    resuming = args.resume and args.output.exists()
    if resuming:
        previous = [json.loads(line) for line in args.output.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not previous or previous[0] != manifest:
            parser.error("The output belongs to different detection settings or an RCA provider configuration")
        completed = {(row["scenario"], row["repetition"], row["mode"]): row["context_sha256"]
                     for row in previous[1:] if row["status"] == "completed"}
    randomized = random.Random(plan["seed"] + 1)
    with args.output.open("a" if resuming else "x", encoding="utf-8") as stream:
        def write(row):
            print(json.dumps(row), file=stream, flush=True)
            os.fsync(stream.fileno())

        if not resuming:
            write(manifest)
        for repetition in range(1, plan["requested_repetitions"] + 1):
            for scenario in plan["selected_scenarios"]:
                modes = list(StudyRcaMode)
                randomized.shuffle(modes)
                row = threshold.get((scenario, repetition), {})
                context = row.get("rca_context") if row.get("status") == "completed" else None
                context_hash = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
                for mode in modes:
                    key = (scenario, repetition, mode.value)
                    if key in completed:
                        if completed[key] != context_hash:
                            parser.error("The evidence changed for an evaluation already marked complete")
                        continue
                    result = await evaluate(context, mode, args.provider)
                    write({"type": "rca", "scenario": scenario, "repetition": repetition,
                           "mode": mode.value, "context_sha256": context_hash, **result})


if __name__ == "__main__":
    asyncio.run(main())
