"""Small, credential-free performance events for HTTP and provider calls."""

import json
import logging
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core import metrics

request_id_context = ContextVar("performance_request_id", default=None)
logger = logging.getLogger("kiro.performance")
HTTP_METHODS = {
    "GET",
    "HEAD",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
    "TRACE",
    "CONNECT",
}


def log_event(event: str, *, level: int = logging.INFO, **fields) -> None:
    """Callers supply only metrics/categories, never bodies, headers or URLs."""
    if logger.isEnabledFor(level):
        logger.log(
            level,
            json.dumps(
                {"event": event, "request_id": request_id_context.get(), **fields},
                separators=(",", ":"),
            ),
        )


class RequestMetricsMiddleware:
    """Measure complete HTTP responses without buffering bodies or WebSockets."""

    def __init__(self, app: ASGIApp, slow_request_ms: float = 1000):
        self.app = app
        self.slow_request_ms = slow_request_ms
        self.active_requests = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        token = request_id_context.set(request_id)
        record_metrics = scope.get("path") != metrics.METRICS_PATH
        db_timing = metrics.DatabaseTiming()
        db_token = metrics.request_db_timing.set(db_timing)
        if record_metrics:
            metrics.IN_FLIGHT.inc()
        started = perf_counter()
        status = 500
        error_type = None
        self.active_requests += 1

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {
                    **message,
                    "headers": [
                        *message.get("headers", []),
                        (b"x-request-id", request_id.encode("ascii")),
                    ],
                }
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except BaseException as exc:
            error_type = type(exc).__name__
            raise
        finally:
            duration = perf_counter() - started
            duration_ms = round(duration * 1000, 2)
            slow = duration_ms >= self.slow_request_ms
            # A route template excludes user IDs, symbols and query parameters.
            route = getattr(scope.get("route"), "path", "unmatched")
            try:
                method = scope["method"] if scope["method"] in HTTP_METHODS else "OTHER"
                if record_metrics:
                    metrics.HTTP_REQUESTS.labels(
                        route, method, f"{status // 100}xx"
                    ).inc()
                    metrics.HTTP_DURATION.labels(route, method).observe(duration)
                    metrics.DB_STATEMENTS.labels(route).inc(db_timing.statements)
                    metrics.DB_EXECUTE_TIME.labels(route).inc(db_timing.seconds)
                log_event(
                    "http_request",
                    level=(
                        logging.WARNING
                        if slow or status >= 500 or error_type
                        else logging.INFO
                    ),
                    method=method,
                    route=route,
                    status_code=status,
                    duration_ms=duration_ms,
                    db_statements=db_timing.statements,
                    db_execute_ms=round(db_timing.seconds * 1000, 2),
                    slow=slow,
                    active_requests=self.active_requests,
                    error_type=error_type,
                )
            finally:
                if record_metrics:
                    metrics.IN_FLIGHT.dec()
                metrics.request_db_timing.reset(db_token)
                self.active_requests -= 1
                request_id_context.reset(token)
