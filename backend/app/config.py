from os import environ
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"
HOSTED_DATABASES = {"hosted-demo": "reliai_viva", "hosted-app": "reliai_app"}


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
    registration_enabled: bool = True
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:15173",
        "http://127.0.0.1:15173",
    ]
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_engineer_email: str = ""
    bootstrap_engineer_password: str = ""
    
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
    llm_model: str = "gemini-3.5-flash-lite"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_timeout_seconds: int = 30
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    rca_agent_max_tool_calls: int = Field(default=5, ge=0, le=5)
    rca_agent_max_iterations: int = Field(default=6, ge=1, le=20)
    ai_mock_mode: bool = False

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV), ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    @property
    def database_engine_url(self) -> URL:
        database_name = HOSTED_DATABASES.get(self.environment)
        if database_name is None:
            return make_url(self.database_url)

        try:
            url = make_url(self.database_url.strip())
        except ArgumentError:
            raise RuntimeError("DATABASE_URL must be a Neon PostgreSQL connection URL") from None
        if url.drivername not in {"postgresql", "postgresql+asyncpg"}:
            raise RuntimeError("DATABASE_URL must use postgresql:// or postgresql+asyncpg://")
        if url.database != database_name:
            raise RuntimeError(f"DATABASE_URL must target the dedicated {database_name} database")
        host = url.host or ""
        if not host.endswith(".neon.tech") or "-pooler." in host:
            raise RuntimeError("DATABASE_URL must use the direct Neon host with pooling off")

        # Use the authority from the copied URL. TLS policy comes from connect_args.
        return url.set(drivername="postgresql+asyncpg").difference_update_query(url.query)

    @property
    def database_connect_args(self) -> dict[str, bool]:
        # asyncpg verifies the hostname against the system CA store when ssl=True.
        if self.environment in HOSTED_DATABASES:
            return {"ssl": True}
        return {}


settings = Settings(_env_file=None) if environ.get("ENVIRONMENT") in HOSTED_DATABASES else Settings()
