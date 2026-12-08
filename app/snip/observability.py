"""Stage 09 (Observability): metrics, structured logs and traces for Snip.

Three signals, each answering a different question (Topic 09, section 1.2):
  - METRICS (Prometheus): cheap, aggregated numbers. "Is it broken, and how badly?"
    RED per route (rate, errors, duration), saturation (in-flight requests), and the
    state of the circuit breaker. Labels are LOW cardinality: the route TEMPLATE
    ("/{code}"), never the short code itself.
  - LOGS (one JSON line per request): every detail of one request, including the
    high-cardinality fields that must never be metric labels (path, code, request id).
    One wide line per request is the "canonical log line" / "wide event" idea.
  - TRACES (OpenTelemetry -> Jaeger): where the time went inside one request.
    Enabled only when OTEL_EXPORTER_OTLP_ENDPOINT is set.

The request id and trace id appear in all three places, so you can jump from a
spike on a graph to the log lines of that minute to the trace of one slow request.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import socket
import time
import uuid

from opentelemetry import trace
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

HOSTNAME = socket.gethostname()
MULTIPROC_DIR = os.getenv("PROMETHEUS_MULTIPROC_DIR")
# The cardinality experiment (Topic 09 §6): label requests by their raw path instead of
# the route template, so every short code becomes a new time series. Never do this.
LABEL_BY_RAW_PATH = os.getenv("METRICS_LABEL_BY_RAW_PATH") == "1"

# --- Metrics -----------------------------------------------------------------------
# Buckets are chosen around the SLO threshold (100 ms for redirects): a histogram can
# only answer "what fraction was under X?" exactly when X is a bucket boundary.
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)

REQUESTS = Counter(
    "snip_http_requests_total", "HTTP requests handled by the API", ["method", "route", "status"]
)
LATENCY = Histogram(
    "snip_http_request_duration_seconds",
    "Time from request received to response ready, measured inside the API process",
    ["method", "route"],
    buckets=LATENCY_BUCKETS,
)
IN_FLIGHT = Gauge(
    "snip_http_requests_in_flight", "Requests being handled right now (saturation)", multiprocess_mode="livesum"
)
DB_CALLS = Histogram(
    "snip_db_call_duration_seconds",
    "Database calls by operation and outcome, as seen by the caller (includes pool and queue waits)",
    ["op", "outcome"],
    buckets=LATENCY_BUCKETS,
)
BREAKER_OPEN = Gauge(
    "snip_circuit_breaker_open",
    "Circuit breaker state per worker process: 0 closed, 0.5 half-open, 1 open",
    ["dependency"],
    multiprocess_mode="liveall",  # one series per process: each process has its own breaker
)
STALE_SERVED = Counter("snip_redirects_stale_total", "Redirects served from the stale cache (degraded mode)")

BREAKER_VALUE = {"closed": 0.0, "half_open": 0.5, "open": 1.0}


def metrics_payload() -> tuple[bytes, str]:
    """Exposition for GET /metrics.

    uvicorn runs 2 worker processes per container, and each has its own counters. In
    multiprocess mode every process writes its samples to files in PROMETHEUS_MULTIPROC_DIR,
    and the scrape (served by whichever process gets it) adds them up. Without this, each
    scrape would see one random process's numbers and rates would be nonsense.
    """
    if MULTIPROC_DIR:
        from prometheus_client import multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry), CONTENT_TYPE_LATEST
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


# --- Per-request context -----------------------------------------------------------
# contextvars follow the request through `await` and into FastAPI's threadpool. They do
# NOT follow it into a plain ThreadPoolExecutor: main.run_db copies the context by hand.
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_fields: contextvars.ContextVar[dict | None] = contextvars.ContextVar("fields", default=None)


def annotate(**fields) -> None:
    """Add fields to this request's wide log line (and to its span, if tracing)."""
    current = _fields.get()
    if current is not None:
        current.update(fields)
    span = trace.get_current_span()
    if span.is_recording():
        for k, v in fields.items():
            span.set_attribute(f"snip.{k}", v)


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


# --- Logs --------------------------------------------------------------------------
class JsonFormatter(logging.Formatter):
    """One JSON object per line: machines can query it, and every line carries the
    request id and trace id of the request that produced it."""

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
            "host": HOSTNAME,
            "pid": os.getpid(),
        }
        rid, tid = _request_id.get(), current_trace_id()
        if rid:
            out["request_id"] = rid
        if tid:
            out["trace_id"] = tid
        out.update(getattr(record, "fields", {}))
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.formatter.converter = time.gmtime
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO"))


access_log = logging.getLogger("snip.access")
SKIP_PATHS = {"/metrics", "/livez", "/healthz"}  # scraped every few seconds: noise, not signal


async def observe_request(request, call_next):
    """ASGI middleware: RED metrics, in-flight gauge, request id, one wide log line."""
    path = request.url.path
    if path in SKIP_PATHS:
        return await call_next(request)

    rid = request.headers.get("x-request-id") or uuid.uuid4().hex  # nginx sets $request_id
    rid_token, fields_token = _request_id.set(rid), _fields.set({})
    IN_FLIGHT.inc()
    start = time.perf_counter()
    status = 500  # if the handler raises, this is what the client gets
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        tid = current_trace_id()
        if tid:
            response.headers["X-Trace-ID"] = tid
        return response
    finally:
        elapsed = time.perf_counter() - start
        IN_FLIGHT.dec()
        if LABEL_BY_RAW_PATH:
            route = path  # one series per short code: the cardinality bomb
        else:
            matched = request.scope.get("route")
            route = getattr(matched, "path", "unmatched")  # "/{code}", not "/aZ3kQ9x"
        REQUESTS.labels(request.method, route, str(status)).inc()
        LATENCY.labels(request.method, route).observe(elapsed)
        access_log.info(
            "request",
            extra={
                "fields": {
                    "method": request.method,
                    "route": route,
                    "path": path,  # high cardinality is fine in a log line
                    "status": status,
                    "duration_ms": round(elapsed * 1000, 2),
                    **(_fields.get() or {}),
                }
            },
        )
        _request_id.reset(rid_token)
        _fields.reset(fields_token)


# --- Traces ------------------------------------------------------------------------
tracer = trace.get_tracer("snip")  # a no-op tracer until setup_tracing() installs a provider


def setup_tracing(app, engine) -> bool:
    """Send spans to an OTLP endpoint (Jaeger in docker-compose) if one is configured.

    Sampling comes from the standard env vars, e.g. OTEL_TRACES_SAMPLER=parentbased_traceidratio
    and OTEL_TRACES_SAMPLER_ARG=0.1 keep 10% of traces (head sampling, decided at the root).
    """
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({"service.instance.id": f"{HOSTNAME}-{os.getpid()}"})  # + OTEL_SERVICE_NAME
    provider = TracerProvider(resource=resource)
    # Batch + export in the background: telemetry must never block or fail a request.
    # If Jaeger is down, spans are dropped after a bounded queue fills, not retried forever.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="metrics,livez,healthz")
    SQLAlchemyInstrumentor().instrument(engine=engine)
    return True
