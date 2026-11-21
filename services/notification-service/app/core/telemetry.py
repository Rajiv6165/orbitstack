import logging
import os
from typing import Optional

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

try:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
except ImportError:
    HTTPXClientInstrumentor = None

try:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
except ImportError:
    SQLAlchemyInstrumentor = None

logger = logging.getLogger(__name__)

_telemetry_initialized = False


def setup_telemetry(
    service_name: str,
    app: Optional[FastAPI] = None,
    engine=None,
) -> None:
    """
    Configures OpenTelemetry distributed tracing:
    - TracerProvider with service name resource
    - OTLP gRPC SpanExporter pointing to Jaeger (or OpenTelemetry collector)
    - Auto-instrumentation for FastAPI (with X-Request-ID hook), HTTPX, and SQLAlchemy
    """
    global _telemetry_initialized
    if _telemetry_initialized:
        return

    # Check if OpenTelemetry SDK is disabled explicitly
    if os.getenv("OTEL_SDK_DISABLED", "false").lower() in ("true", "1", "yes"):
        logger.info("OpenTelemetry tracing is disabled (OTEL_SDK_DISABLED=true)")
        return

    resolved_service_name = os.getenv("OTEL_SERVICE_NAME", service_name)
    otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://jaeger:4317")
    traces_exporter = os.getenv("OTEL_TRACES_EXPORTER", "").lower()

    resource = Resource.create({
        SERVICE_NAME: resolved_service_name,
        "service.name": resolved_service_name,
    })

    provider = TracerProvider(resource=resource)

    if traces_exporter != "none" and otlp_endpoint and otlp_endpoint.lower() != "none":
        insecure = not otlp_endpoint.startswith("https://")
        clean_endpoint = otlp_endpoint.replace("http://", "").replace("https://", "")
        try:
            exporter = OTLPSpanExporter(endpoint=clean_endpoint, insecure=insecure)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except Exception as exc:
            logger.warning("Could not initialize OTLP SpanExporter (%s): %s", clean_endpoint, exc)

    trace.set_tracer_provider(provider)

    # 1. Instrument outbound HTTP client (httpx)
    if HTTPXClientInstrumentor is not None:
        try:
            HTTPXClientInstrumentor().instrument()
        except Exception as exc:
            logger.warning("Could not instrument HTTPX: %s", exc)

    # 2. Instrument database ORM (SQLAlchemy / SQLModel)
    if SQLAlchemyInstrumentor is not None:
        if engine is not None:
            try:
                SQLAlchemyInstrumentor().instrument(engine=engine)
            except Exception as exc:
                logger.warning("Could not instrument SQLAlchemy engine: %s", exc)
        else:
            try:
                SQLAlchemyInstrumentor().instrument()
            except Exception as exc:
                logger.warning("Could not instrument SQLAlchemy: %s", exc)

    # 3. Instrument inbound web framework (FastAPI)
    if app is not None:
        def server_request_hook(span, scope):
            if span and span.is_recording():
                headers = dict(scope.get("headers", []))
                req_id = headers.get(b"x-request-id", b"").decode("latin1")
                if req_id:
                    span.set_attribute("request_id", req_id)
                    span.set_attribute("x_request_id", req_id)
                    span.set_attribute("http.request_id", req_id)

        try:
            FastAPIInstrumentor.instrument_app(
                app,
                server_request_hook=server_request_hook,
            )
        except Exception as exc:
            logger.warning("Could not instrument FastAPI app: %s", exc)

    _telemetry_initialized = True
    logger.info(
        "OpenTelemetry tracing initialized for service '%s' -> %s",
        resolved_service_name,
        otlp_endpoint,
    )
