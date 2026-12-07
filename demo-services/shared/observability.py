import json
import logging
import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.request import Request as URLRequest
from urllib.request import urlopen

from fastapi import FastAPI, Request, Response
import structlog
from prometheus_fastapi_instrumentator import Instrumentator
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
try:
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
except ImportError:
    RedisInstrumentor = None
    SQLAlchemyInstrumentor = None

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from starlette.background import BackgroundTasks


def send_log(url: str, key: str, service: str, entry: dict) -> None:
    request = URLRequest(url, headers={"Content-Type": "application/json", "X-API-Key": key},
                         data=json.dumps({"service": service, "entries": [entry]}).encode())
    try:
        with urlopen(request, timeout=2):
            pass
    except OSError as exc:
        logging.getLogger(__name__).debug("ReliAI log ingestion unavailable: %s", type(exc).__name__)

def setup_structured_logging():
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer()
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(level=logging.INFO, format="%(message)s")

def setup_opentelemetry(app: FastAPI, service_name: str):
    otlp_endpoint = os.getenv("OTLP_ENDPOINT", "http://otel-collector:4317")
    
    resource = Resource.create(attributes={
        "service.name": service_name
    })
    provider = TracerProvider(resource=resource)
    if os.getenv("OTEL_TRACES_EXPORTER", "otlp") != "none":
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True)))
    trace.set_tracer_provider(provider)
    
    FastAPIInstrumentor.instrument_app(app, excluded_urls=r".*/(?:health|metrics)$")
    HTTPXClientInstrumentor().instrument()
    if RedisInstrumentor:
        RedisInstrumentor().instrument()
    if SQLAlchemyInstrumentor:
        SQLAlchemyInstrumentor().instrument()

def setup_prometheus(app: FastAPI):
    Instrumentator(excluded_handlers=["/health", "/metrics"]).instrument(app).expose(app)

class RequestContextMiddleware:
    def __init__(self, service_name: str):
        self.service_name = service_name
        self.ingest_url = os.getenv("RELIAI_LOG_INGEST_URL", "")
        self.ingest_key = os.getenv("INGEST_API_KEY", "")
        
    async def __call__(self, request: Request, call_next: Callable) -> Response:
        raw_request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request_id = re.sub(r"[\r\n\t\x00-\x1f\x7f]", "", raw_request_id)[:100] or str(uuid.uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            path=request.url.path,
            method=request.method,
            service=self.service_name,
        )

        # Capture current trace_id to correlate logs with traces (OTel middleware runs outermost).
        current_span = trace.get_current_span()
        trace_id = None
        if current_span and current_span.is_recording():
            trace_id = format(current_span.get_span_context().trace_id, "032x")
            structlog.contextvars.bind_contextvars(trace_id=trace_id)

        try:
            response = await call_next(request)
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers["X-Request-ID"] = request_id
        if self.ingest_url and self.ingest_key and request.url.path not in {"/health", "/metrics"}:
            tasks = BackgroundTasks([response.background] if response.background is not None else None)
            level = "ERROR" if response.status_code >= 500 else "WARNING" if response.status_code >= 400 else "INFO"
            entry = {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": level,
                "message": f"{request.method} {request.url.path} returned HTTP {response.status_code}"[:4000],
                "request_id": request_id,
                "trace_id": trace_id,
            }
            tasks.add_task(send_log, self.ingest_url, self.ingest_key, self.service_name, entry)
            response.background = tasks
        return response

def setup_observability(app: FastAPI, service_name: str):
    setup_structured_logging()
    # Register RequestContextMiddleware before FastAPIInstrumentor (LIFO -> OTel wraps outer).
    app.middleware("http")(RequestContextMiddleware(service_name))
    setup_opentelemetry(app, service_name)
    setup_prometheus(app)
