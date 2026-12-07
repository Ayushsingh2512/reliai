"""Offline unit tests for the ADR-005 LLMProvider adapters and study router edge cases."""

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.api.routers.study import list_experiments
from app.config import settings
from app.core.diagnosis_provider import (
    Evidence,
    GeminiProvider,
    MockProvider,
    OpenAICompatibleProvider,
    ProviderDiagnosis,
    ProviderMode,
    ProviderUnavailable,
    run_provider,
    validate_citations,
)
from app.core.ingestion.collector import SignalCollector
from app.core.ingestion.log_buffer import BufferedLog, recent_logs
from app.core.rca_service import Diagnosis, _recommendation_for
from fastapi.testclient import TestClient


def test_mock_provider_diagnoses_evidence_without_fixture(monkeypatch):
    monkeypatch.setattr(settings, "ai_mock_mode", True)
    metric_id = uuid4()
    log_id = uuid4()
    evidence = [
        Evidence(id=metric_id, kind="Metric", service="order-service", observation="40 of 100 requests failed in 60s"),
        Evidence(id=log_id, kind="Log", service="order-service", observation="POST /orders returned HTTP 500"),
    ]
    diagnosis, model = MockProvider(evidence).diagnose(), "mock"
    assert model == "mock"
    assert diagnosis.failure_type == "CODE_ERROR"
    assert diagnosis.affected_component == "order-service"
    assert diagnosis.citation_ids == [metric_id, log_id]
    assert validate_citations(diagnosis, evidence) == evidence


@pytest.mark.asyncio
async def test_run_provider_mock_rejects_disabled_or_empty(monkeypatch):
    monkeypatch.setattr(settings, "ai_mock_mode", False)
    evidence = [Evidence(id=uuid4(), kind="Metric", service="order-service", observation="40 of 100 requests failed")]
    with pytest.raises(ProviderUnavailable, match="disabled"):
        await run_provider(ProviderMode.MOCK, "S1", evidence)

    monkeypatch.setattr(settings, "ai_mock_mode", True)
    with pytest.raises(ProviderUnavailable, match="at least one"):
        await run_provider(ProviderMode.MOCK, "Empty", [])


def test_gemini_provider_rejects_placeholder_keys(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "your_api_key_here")
    with pytest.raises(ProviderUnavailable, match="real LLM_API_KEY"):
        import asyncio

        asyncio.run(GeminiProvider().complete("prompt", ProviderDiagnosis))


@pytest.mark.asyncio
async def test_gemini_provider_retries_transient_503_and_ignores_thought_parts(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "AIzaTestKey123")
    monkeypatch.setattr(settings, "llm_model", "gemini-2.5-flash")
    monkeypatch.setattr(settings, "llm_max_retries", 1)

    evidence_id = uuid4()
    payload = ProviderDiagnosis(
        root_cause_summary="Order handler threw unhandled exception.",
        affected_component="order-service",
        failure_type="CODE_ERROR",
        confidence=0.82,
        citation_ids=[evidence_id],
        suggested_investigation=["Inspect order-service error logs."],
    ).model_dump_json()

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"text": payload},
                            ]
                        }
                    }
                ]
            },
            request=request,
        )

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    result = await GeminiProvider().complete("diagnose", ProviderDiagnosis)
    assert attempts == 2
    assert result.affected_component == "order-service"
    assert result.citation_ids == [evidence_id]


@pytest.mark.asyncio
async def test_openai_compatible_provider_parses_structured_response(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "sk-test-123")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.invalid/v1")
    monkeypatch.setattr(settings, "llm_max_retries", 0)

    evidence_id = uuid4()
    payload = ProviderDiagnosis(
        root_cause_summary="Redis timeout during checkout.",
        affected_component="redis",
        failure_type="DEPENDENCY_FAILURE",
        confidence=0.85,
        citation_ids=[evidence_id],
        suggested_investigation=["Verify Redis connectivity."],
    ).model_dump_json()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer sk-test-123"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": payload}}]},
            request=request,
        )

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    result = await OpenAICompatibleProvider().complete("diagnose", ProviderDiagnosis)
    assert result.affected_component == "redis"
    assert result.failure_type == "DEPENDENCY_FAILURE"


def test_list_experiments_skips_malformed_jsonl_records(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "experiment_results_directory", str(tmp_path))
    rows = [
        json.dumps({"type": "detection", "status": "completed", "scenario": "S1", "mode": "THRESHOLD_ONLY"}),  # missing repetition
        json.dumps({"type": "detection", "status": "completed", "scenario": "S1", "mode": "THRESHOLD_ONLY", "repetition": 1, "measurement": {"detection_ms": 1234}}),
        "{broken-json",
    ]
    (tmp_path / "sample.jsonl").write_text("\n".join(rows), encoding="utf-8")
    parsed = list_experiments()
    assert len(parsed) == 1
    assert parsed[0].detection_ms == 1234


@pytest.mark.asyncio
async def test_recent_logs_skips_malformed_redis_entries():
    valid = BufferedLog(level="INFO", message="ok").model_dump_json()
    cache = AsyncMock()
    cache.lrange.return_value = [valid, "{not-valid-json", '{"level": "NOPE", "message": "bad"}']
    entries = await recent_logs(cache, uuid4())
    assert len(entries) == 1
    assert entries[0].message == "ok"


def test_recommendation_for_covers_non_s1_failure_types():
    pool_diag = Diagnosis(
        rca_mode="RCA_BASELINE",
        is_mock=False,
        root_cause_summary="Pool exhausted.",
        affected_component="postgresql",
        failure_type="RESOURCE_EXHAUSTION",
        adjusted_confidence=0.88,
        evidence_used=[],
        suggested_investigation=["Inspect connections."],
        analysis_duration_ms=1,
    )
    rec = _recommendation_for(pool_diag)
    assert rec is not None and rec[0] == "MEDIUM"

    unknown_diag = pool_diag.model_copy(update={"failure_type": "UNKNOWN"})
    assert _recommendation_for(unknown_diag) is None


def test_collector_rejects_non_finite_metrics_and_records_wall_slow_ts():
    collector = SignalCollector(service_name="order-service")
    service_id = uuid4()
    with pytest.raises(ValueError, match="finite"):
        collector._build_metric_snapshot(
            service_id,
            {
                "window_seconds": 60,
                "request_count": 10,
                "error_count": 0,
                "error_rate": float("nan"),
                "p50_ms": 10.0,
                "p95_ms": 20.0,
            },
        )

    snapshot = collector._build_metric_snapshot(
        service_id,
        {
            "window_seconds": 60,
            "request_count": 10,
            "error_count": 0,
            "error_rate": 0.0,
            "p50_ms": 10.0,
            "p95_ms": 20.0,
            "last_slow_request_ts": 1700000000.5,
        },
    )
    assert snapshot.metric_labels is not None
    assert snapshot.metric_labels["last_slow_request_ts"] == pytest.approx(1700000000.5)


def test_user_service_chaos_fails_closed_when_token_empty(monkeypatch):
    user_path = Path(__file__).resolve().parents[1] / "demo-services" / "user-service" / "main.py"
    shared_dir = Path(__file__).resolve().parents[1] / "demo-services"
    # Skip only when optional demo-service OTel/structlog deps aren't installed in backend env.
    pytest.importorskip("structlog")
    pytest.importorskip("opentelemetry")
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    added = str(shared_dir) not in sys.path
    if added:
        sys.path.insert(0, str(shared_dir))
    try:
        spec = importlib.util.spec_from_file_location("user_service_audit_check", user_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        monkeypatch.setenv("CHAOS_TOKEN", "")
        with TestClient(mod.app) as client:
            assert client.post("/chaos", json={"mode": "lookup_failure"}).status_code == 503
    finally:
        if added and str(shared_dir) in sys.path:
            sys.path.remove(str(shared_dir))


def test_generic_metric_observation_triggers_study_baseline():
    from app.core.study_rca import AlertContext, baseline_diagnosis

    metric_id = uuid4()
    evidence = [
        Evidence(
            id=metric_id,
            kind="Metric",
            service="postgresql",
            observation="2026-12-05T12:00:00Z · db_connection_pool_available = 0.0",
        )
    ]
    result = baseline_diagnosis(
        AlertContext(title="Pool exhaustion", alert_summary="HIGH", affected_service="postgresql"),
        evidence,
    )
    assert result.matched_rule == "R3"
    assert result.failure_type == "RESOURCE_EXHAUSTION"
    assert result.citation_ids == [metric_id]


def test_user_create_validates_email_shape_and_bcrypt_limit():
    from pydantic import ValidationError
    from app.schemas.user import UserCreate

    with pytest.raises(ValidationError):
        UserCreate(email="not-an-email", password="ValidPassword123")
    with pytest.raises(ValidationError):
        UserCreate(email="a@example.com", password="x" * 73)
    user = UserCreate(email="  Alice@Example.com ", password="ValidPassword123")
    assert user.email == "alice@example.com"


def test_health_ready_reports_degraded_without_db(monkeypatch):
    from app.database import get_db
    from app.main import app

    class _UnavailableSession:
        async def execute(self, *_args, **_kwargs):
            raise OSError("database unavailable")

    async def _broken_db():
        yield _UnavailableSession()

    monkeypatch.setattr(settings, "signal_collector_enabled", False)
    monkeypatch.setattr(settings, "redis_url", "")
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _broken_db
    try:
        with TestClient(app) as client:
            res = client.get("/health/ready")
            assert res.status_code == 503
            body = res.json()
            assert body["status"] == "degraded"
            assert body["database"] == "unavailable"
            assert body["redis"] == "disabled"
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous


def test_production_refuses_default_jwt_secret(monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret_key", "dev-secret-do-not-use-in-production")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"), TestClient(app):
        pass


def test_openai_strict_schema_disables_strict_when_defaults_exist():
    from app.core.diagnosis_provider import _is_strict_schema
    from app.core.study_rca import AgentReply, StudyDiagnosis

    assert _is_strict_schema(ProviderDiagnosis.model_json_schema()) is True
    assert _is_strict_schema(StudyDiagnosis.model_json_schema()) is False
    assert _is_strict_schema(AgentReply.model_json_schema()) is False
