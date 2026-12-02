import logging
import os
import uuid
from typing import Callable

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
    processor = BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True))
    provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    
    FastAPIInstrumentor.instrument_app(app)
    HTTPXClientInstrumentor().instrument()
    if RedisInstrumentor:
        RedisInstrumentor().instrument()
    if SQLAlchemyInstrumentor:
        SQLAlchemyInstrumentor().instrument()

def setup_prometheus(app: FastAPI):
    Instrumentator().instrument(app).expose(app)

class RequestContextMiddleware:
    def __init__(self, service_name: str):
        self.service_name = service_name
        
    async def __call__(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            path=request.url.path,
            method=request.method,
            service=self.service_name,
        )
        
        # Capture current trace_id to correlate logs with traces
        current_span = trace.get_current_span()
        if current_span and current_span.is_recording():
            trace_id = format(current_span.get_span_context().trace_id, "032x")
            structlog.contextvars.bind_contextvars(trace_id=trace_id)

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

def setup_observability(app: FastAPI, service_name: str):
    setup_structured_logging()
    setup_opentelemetry(app, service_name)
    setup_prometheus(app)
    app.middleware("http")(RequestContextMiddleware(service_name))
