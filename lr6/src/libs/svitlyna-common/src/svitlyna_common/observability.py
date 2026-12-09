"""Observability of a service in one call: JSON logs with trace ids, OpenTelemetry traces
(OTLP to Tempo) and Prometheus metrics on /metrics.

    app = FastAPI(title=SERVICE, lifespan=lifespan)
    instrument(app, SERVICE)

Traces start at the gateway (Traefik sends `traceparent`) or at a consumed message;
background polling (outbox relay, saga scanner, token refresh) starts no traces of its own.
"""

import asyncio
import importlib.util
import json
import logging
import os
import time
from collections.abc import Sequence
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import FastAPI
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import Decision, ParentBased, Sampler, SamplingResult
from opentelemetry.trace import Link, SpanKind
from opentelemetry.util.types import Attributes
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.requests import Request
from starlette.responses import Response

from .consul import instance_host

log = logging.getLogger("svitlyna.http")

# storage answers in 2-10 ms, gallery and sharing in 10-60 ms under load; the upper buckets
# cover the latency incident (+1.5 s) and the 10 s timeout of calls to other services
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.4, 0.6, 1.0, 1.5, 2.5, 5.0, 10.0)
NOT_MEASURED = {"/health", "/metrics"}
# fault injection for the latency incident; 0 (the default) disables it
FAULT_DELAY = float(os.environ.get("FAULT_DELAY_MS", "0")) / 1000

REQUEST_DURATION = Histogram(
    "svitlyna_http_request_duration_seconds", "Duration of HTTP requests handled by the service",
    ["method", "route", "status_class"], buckets=BUCKETS,
)
REQUESTS = Counter(
    "svitlyna_http_requests_total", "HTTP requests handled by the service", ["method", "route", "status"],
)

_user: ContextVar[dict | None] = ContextVar("svitlyna_user", default=None)


def set_user(subject: str) -> None:
    """Called by the auth dependency: the subject goes into the access log and the span."""
    holder = _user.get()
    if holder is not None:
        holder["sub"] = subject
    trace.get_current_span().set_attribute("enduser.id", subject)


# --- logs -------------------------------------------------------------------------


class JsonFormatter(logging.Formatter):
    """One JSON object per line; trace_id/span_id of the current span if there is one."""

    def __init__(self, service: str):
        super().__init__()
        self.base = {"service": service, "instance": instance_host()}

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            **self.base,
            "logger": record.name,
            "message": record.getMessage(),
        }
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            entry["trace_id"] = trace.format_trace_id(ctx.trace_id)
            entry["span_id"] = trace.format_span_id(ctx.span_id)
        entry.update(getattr(record, "http", {}))
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def setup_logging(service: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter(service))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # uvicorn configures its own text handlers before the app is imported; its access
    # log stays off (--no-access-log), RequestObserver writes one line per request
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    for name in ("httpx", "aiormq", "aio_pika"):
        logging.getLogger(name).setLevel(logging.WARNING)


# --- traces -----------------------------------------------------------------------


class EntrySampler(Sampler):
    """Root spans only for incoming requests and consumed messages."""

    def should_sample(self, parent_context: Context | None, trace_id: int, name: str,
                      kind: SpanKind | None = None, attributes: Attributes = None,
                      links: Sequence[Link] | None = None, trace_state=None) -> SamplingResult:
        if kind in (SpanKind.SERVER, SpanKind.CONSUMER):
            return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)
        return SamplingResult(Decision.DROP)

    def get_description(self) -> str:
        return "EntrySampler"


def setup_tracing(service: str) -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.instance.id": instance_host()}),
        sampler=ParentBased(root=EntrySampler()),
    )
    # OTEL_EXPORTER_OTLP_ENDPOINT (compose: http://tempo:4318) is read by the exporter
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()
    if importlib.util.find_spec("asyncpg"):  # storage-service has no database
        from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
        AsyncPGInstrumentor().instrument()
    return provider


# --- HTTP middleware and /metrics ---------------------------------------------------


class RequestObserver:
    """ASGI middleware: latency histogram and counters by route template, one access-log
    line per request, X-Instance and X-Trace-Id response headers."""

    def __init__(self, app, service: str):
        self.app = app
        self.instance_header = f"{service}@{instance_host()}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in NOT_MEASURED:
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = 500
        user: dict = {}
        token = _user.set(user)
        span_ctx = trace.get_current_span().get_span_context()

        async def send_with_headers(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-instance", self.instance_header))
                if span_ctx.is_valid:
                    headers.append((b"x-trace-id", trace.format_trace_id(span_ctx.trace_id).encode()))
                message["headers"] = headers
            await send(message)

        failure = None
        try:
            if FAULT_DELAY:
                await asyncio.sleep(FAULT_DELAY)
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            failure = exc
            raise
        finally:
            _user.reset(token)
            self.observe(scope, status, time.perf_counter() - start, user, failure)

    @staticmethod
    def observe(scope, status: int, seconds: float, user: dict, failure: Exception | None) -> None:
        route = scope.get("route")
        template = getattr(route, "path", "unmatched")
        method = scope["method"]
        REQUEST_DURATION.labels(method, template, f"{status // 100}xx").observe(seconds)
        REQUESTS.labels(method, template, str(status)).inc()
        fields = {"method": method, "route": template, "path": scope["path"], "status": status,
                  "duration_ms": round(seconds * 1000, 1)}
        if "sub" in user:
            fields["sub"] = user["sub"]
        level = logging.ERROR if status >= 500 else logging.INFO
        log.log(level, "%s %s %d %.1f ms", method, template, status, seconds * 1000,
                extra={"http": fields}, exc_info=failure)


class FreshContext:
    """Outermost ASGI wrapper: every request starts from an empty OpenTelemetry context.

    uvicorn resumes reading a keep-alive connection from inside the request task
    (flow control of a request body), so the next request on that connection inherits
    the previous request's span as the current one and would become its child.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token = otel_context.attach(Context())
        try:
            await self.app(scope, receive, send)
        finally:
            otel_context.detach(token)


async def metrics(request: Request) -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def instrument(app: FastAPI, service: str) -> None:
    setup_logging(service)
    if FAULT_DELAY:  # a non-default diagnostic setting is announced at startup
        logging.getLogger("svitlyna.startup").warning(
            "non-default diagnostic setting FAULT_DELAY_MS=%d: every API request is delayed by %.1f s",
            round(FAULT_DELAY * 1000), FAULT_DELAY)
    provider = setup_tracing(service)
    app.add_middleware(RequestObserver, service=service)
    app.add_route("/metrics", metrics, include_in_schema=False)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="/health,/metrics",
                                       exclude_spans=["receive", "send"])
    build = app.build_middleware_stack  # already wrapped by the instrumentor
    app.build_middleware_stack = lambda: FreshContext(build())
