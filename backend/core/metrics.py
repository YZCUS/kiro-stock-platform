"""Process-local Prometheus metrics for the FastAPI worker."""

from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from sqlalchemy import event
from sqlalchemy.engine import Engine

METRICS_PATH = "/internal/metrics"
REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter(
    "kiro_http_requests",
    "Completed HTTP requests by response status class.",
    ("route", "method", "status_class"),
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "kiro_http_request_duration_seconds",
    "Time spent serving an HTTP request.",
    ("route", "method"),
    registry=REGISTRY,
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
IN_FLIGHT = Gauge(
    "kiro_http_requests_in_flight",
    "Active HTTP requests excluding metrics scrapes.",
    registry=REGISTRY,
)
DB_STATEMENTS = Counter(
    "kiro_http_db_statements",
    "DB cursor executions during HTTP requests.",
    ("route",),
    registry=REGISTRY,
)
DB_EXECUTE_TIME = Counter(
    "kiro_http_db_execute_seconds",
    "Cumulative DB cursor execution time during HTTP requests.",
    ("route",),
    registry=REGISTRY,
)


@dataclass
class DatabaseTiming:
    statements: int = 0
    seconds: float = 0.0


request_db_timing: ContextVar[DatabaseTiming | None] = ContextVar(
    "request_db_timing", default=None
)


def instrument_database(engine: Engine) -> None:
    """Time successful and failed cursor executions on the application's engine."""

    @event.listens_for(engine, "before_cursor_execute")
    def start(conn, cursor, statement, parameters, context, executemany):
        timing = request_db_timing.get()
        if timing is not None:
            timing.statements += 1
            context._kiro_started = perf_counter()

    def finish(context):
        started = getattr(context, "_kiro_started", None)
        timing = request_db_timing.get()
        if started is not None and timing is not None:
            timing.seconds += perf_counter() - started
            context._kiro_started = None

    @event.listens_for(engine, "after_cursor_execute")
    def complete(conn, cursor, statement, parameters, context, executemany):
        finish(context)

    @event.listens_for(engine, "handle_error")
    def failed(exception_context):
        finish(exception_context.execution_context)
