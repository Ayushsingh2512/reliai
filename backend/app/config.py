from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    environment: str = "development"
    demo_enabled: bool = False
    automatic_detection_enabled: bool = False
    detection_mode: Literal["THRESHOLD_ONLY", "HYBRID_CORRELATION"] = "THRESHOLD_ONLY"
    formal_detection_study: bool = False
    correlation_threshold: float = Field(default=0.5, ge=0, le=1)
    
    # Database
    database_url: str = "postgresql+asyncpg://reliai:password@localhost:5433/reliai"
    database_echo: bool = False
    redis_url: str = ""
    redis_connect_timeout_seconds: float = Field(default=5, gt=0)
    redis_read_timeout_seconds: float = Field(default=8, gt=0)
    
    # Authentication
    jwt_secret_key: str = "dev-secret-do-not-use-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    
    # Timing variables from ADR-014
    detection_interval: int = 10
    prometheus_scrape_interval: str = "10s"
    correlation_window_seconds: int = 90
    dedup_window_seconds: int = 300
    experiment_reset_wait_seconds: int = 30
    experiment_observation_window: int = 600
    experiment_baseline_window: int = 60
    experiment_results_directory: str = ""

    # Signal ingestion (Phase 4)
    prometheus_url: str = "http://localhost:9090"
    ingest_api_key_hash: str = ""
    # Host default; docker-compose points this at http://order-service:8000.
    order_service_url: str = "http://localhost:8082"
    # Shared secret for the order-service /logs reader (same token as /chaos).
    chaos_token: str = ""
    user_service_url: str = ""
    gateway_service_url: str = ""
    signal_collector_enabled: bool = True
    collector_interval_seconds: int = 10
    collector_log_limit: int = 200
    celery_signal_collection: bool = False
    celery_broker_url: str = "redis://localhost:6380/1"
    celery_result_backend: str = "redis://localhost:6380/2"
    slow_request_threshold_ms: int = 500
    snapshot_retention_hours: int = 24
    retention_sweep_seconds: int = 600
    
    # LLM Provider (ADR-005)
    llm_provider: str = "gemini"
    llm_model: str = "gemini-2.0-flash"
    llm_api_key: str = ""
    llm_timeout_seconds: int = 30
    rca_agent_max_tool_calls: int = Field(default=5, ge=0, le=5)
    rca_agent_max_iterations: int = Field(default=6, ge=1, le=20)
    ai_mock_mode: bool = False

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
