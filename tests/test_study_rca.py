import json
from uuid import uuid4

import pytest
from app.core.diagnosis_provider import Evidence, ProviderUnavailable
from app.core.study_rca import (
    AgentReply,
    AlertContext,
    StudyDiagnosis,
    StudyRcaMode,
    baseline_diagnosis,
    run_study_rca,
)


def context():
    alert = AlertContext(title="Checkout alerts", alert_summary="Requests exceeded the latency threshold",
                         affected_service="order-service")
    evidence = [
        Evidence(id=uuid4(), kind="Metric", service="order-service", observation="p99 was 2100 ms"),
        Evidence(id=uuid4(), kind="Dependency", service="postgresql", observation="Orders depends on PostgreSQL"),
    ]
    return alert, evidence


def diagnosis(alert, citation_ids=None):
    return StudyDiagnosis(
        root_cause_summary="Insufficient evidence to determine a cause.", affected_component=alert.affected_service,
        failure_type="UNKNOWN", confidence=0.3, citation_ids=citation_ids or [], suggested_investigation=["Review logs."],
    )


def test_rule_baseline_links_slow_postgresql_evidence_to_root_cause():
    alert, evidence = context()
    query_metric = Evidence(id=uuid4(), kind="Metric", service="postgresql", observation="db_query_p99_ms = 2120")
    result = baseline_diagnosis(alert, [*evidence, query_metric])
    assert result.matched_rule == "R4"
    assert result.affected_component == "postgresql"
    assert result.citation_ids == [query_metric.id]
    assert all(item.requires_human_approval for item in result.remediation_recommendations)


def test_rule_baseline_attributes_three_service_cascade_to_the_upstream_dependency():
    alert, _ = context()
    failures = [Evidence(id=uuid4(), kind="Metric", service=service, observation="http_error_rate = 0.6")
                for service in ("api-gateway", "order-service", "user-service")]
    edges = [
        Evidence(id=uuid4(), kind="Dependency", service="api-gateway", observation="api-gateway depends on order-service"),
        Evidence(id=uuid4(), kind="Dependency", service="order-service", observation="order-service depends on user-service"),
    ]
    result = baseline_diagnosis(alert, [*failures, *edges])
    assert result.matched_rule == "R8"
    assert result.affected_component == "user-service"
    assert failures[2].id in result.citation_ids


@pytest.mark.asyncio
async def test_evidence_free_mode_sends_only_alert_fields():
    alert, evidence = context()

    async def generate(prompt, schema):
        assert json.loads(prompt.split("\n", 1)[1]) == {"alert": alert.model_dump()}
        assert str(evidence[0].id) not in prompt
        return diagnosis(alert).model_copy(update={"affected_component": "postgresql"})

    result, citations, _ = await run_study_rca(StudyRcaMode.NO_EVIDENCE, alert, evidence, generate)
    assert result.affected_component == "postgresql" and not citations


@pytest.mark.asyncio
async def test_graph_ablation_keeps_metrics_and_rejects_hidden_citations():
    alert, evidence = context()

    async def generate(prompt, schema):
        assert str(evidence[0].id) in prompt
        assert str(evidence[1].id) not in prompt
        return diagnosis(alert, [evidence[1].id])

    with pytest.raises(ProviderUnavailable, match="outside the investigation"):
        await run_study_rca(StudyRcaMode.NO_GRAPH, alert, evidence, generate)


@pytest.mark.asyncio
async def test_agent_reads_only_a_selected_tool_and_cites_its_result():
    alert, evidence = context()
    calls = []

    async def generate(prompt, schema):
        payload = json.loads(prompt.split("\n", 1)[1])
        calls.append(payload)
        assert str(evidence[1].id) not in prompt
        if not payload["observations"]:
            assert str(evidence[0].id) not in prompt
            return AgentReply(read="metrics")
        assert str(evidence[0].id) in prompt
        return AgentReply(diagnosis=diagnosis(alert, [evidence[0].id]))

    _, citations, steps = await run_study_rca(StudyRcaMode.AGENT, alert, evidence, generate)
    assert len(calls) == 2 and steps == 1 and citations == evidence[:1]


@pytest.mark.asyncio
async def test_agent_respects_independent_read_and_iteration_limits():
    alert, evidence = context()

    async def generate(prompt, schema):
        return AgentReply(read="metrics")

    with pytest.raises(ProviderUnavailable, match="tool budget"):
        await run_study_rca(StudyRcaMode.AGENT, alert, evidence, generate, max_tool_calls=0)
    with pytest.raises(ProviderUnavailable, match="iteration budget"):
        await run_study_rca(StudyRcaMode.AGENT, alert, evidence, generate, max_iterations=1)


def test_rule_baseline_detects_generic_http_500_log_without_crash_marker():
    alert, _ = context()
    log_item = Evidence(id=uuid4(), kind="Log", service="order-service", observation="POST /orders returned HTTP 500")
    result = baseline_diagnosis(alert, [log_item])
    assert result.matched_rule == "R7"
    assert result.failure_type == "CODE_ERROR"
    assert result.affected_component == "order-service"
    assert result.citation_ids == [log_item.id]
