"""HTTP metric privacy, cancellation, streaming and context isolation checks."""

import asyncio
import json
import logging

import httpx
import pytest
from fastapi import FastAPI

from core.observability import RequestMetricsMiddleware, request_id_context


def test_slow_request_setting_is_configurable_and_nonnegative(monkeypatch):
    from app.settings import LoggingSettings
    from pydantic import ValidationError

    monkeypatch.setenv("LOG_SLOW_REQUEST_MS", "250")
    assert LoggingSettings().slow_request_ms == 250
    monkeypatch.setenv("LOG_SLOW_REQUEST_MS", "-1")
    with pytest.raises(ValidationError):
        LoggingSettings()


@pytest.mark.asyncio
async def test_request_metrics_are_correlated_and_exclude_sensitive_content(caplog):
    app = FastAPI()
    app.add_middleware(RequestMetricsMiddleware, slow_request_ms=0)

    @app.post("/example/{identifier}")
    async def example(identifier: str):
        await asyncio.sleep(0)
        return {"request_id": request_id_context.get()}

    caplog.set_level(logging.INFO, logger="kiro.performance")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test.invalid"
    ) as caller:
        responses = await asyncio.gather(
            *(
                caller.post(
                    "/example/private-identifier?token=query-secret",
                    headers={
                        "Authorization": "Bearer header-secret",
                        "X-Request-ID": "unsafe-client-id",
                    },
                    json={"password": "body-secret"},
                )
                for _ in range(10)
            )
        )
    records = [r for r in caplog.records if r.name == "kiro.performance"]
    events = [json.loads(r.message) for r in records]
    ids = {r.headers["x-request-id"] for r in responses}
    assert len(ids) == len(events) == 10
    assert {event["request_id"] for event in events} == ids
    assert all(r.json()["request_id"] == r.headers["x-request-id"] for r in responses)
    assert all(event["route"] == "/example/{identifier}" for event in events)
    assert all(event["status_code"] == 200 and event["slow"] for event in events)
    assert all(r.levelno == logging.WARNING for r in records)
    assert request_id_context.get() is None
    logged = " ".join(r.message for r in records)
    for secret in [
        "private-identifier",
        "query-secret",
        "header-secret",
        "body-secret",
        "unsafe-client-id",
    ]:
        assert secret not in logged


@pytest.mark.asyncio
async def test_metrics_survive_error_and_do_not_log_exception_message(caplog):
    app = FastAPI()
    app.add_middleware(RequestMetricsMiddleware)

    @app.get("/fail")
    async def fail():
        raise ValueError("secret error payload")

    caplog.set_level(logging.INFO, logger="kiro.performance")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test.invalid",
    ) as caller:
        assert (await caller.get("/fail")).status_code == 500
        assert (await caller.get("/unknown?secret=query")).status_code == 404
    events = [
        json.loads(r.message) for r in caplog.records if r.name == "kiro.performance"
    ]
    assert events[0]["status_code"] == 500
    assert events[0]["error_type"] == "ValueError"
    assert events[1]["route"] == "unmatched"
    assert events[1]["active_requests"] == 1
    assert "secret error payload" not in " ".join(r.message for r in caplog.records)
    assert request_id_context.get() is None


@pytest.mark.asyncio
async def test_websocket_passthrough_is_not_buffered_or_counted():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])
        await send({"type": "websocket.accept"})

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        seen.append(message["type"])

    middleware = RequestMetricsMiddleware(inner)
    await middleware({"type": "websocket"}, receive, send)
    assert seen == ["websocket", "websocket.accept"]
    assert middleware.active_requests == 0


@pytest.mark.asyncio
async def test_stream_is_forwarded_immediately_and_cancellation_cleans_up(caplog):
    first_chunk = asyncio.Event()
    messages = []

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        await asyncio.Event().wait()

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            first_chunk.set()

    caplog.set_level(logging.INFO, logger="kiro.performance")
    middleware = RequestMetricsMiddleware(inner)
    task = asyncio.create_task(
        middleware({"type": "http", "method": "GET"}, receive, send)
    )
    await asyncio.wait_for(first_chunk.wait(), timeout=1)
    assert messages[-1]["body"] == b"first"
    assert middleware.active_requests == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert middleware.active_requests == 0
    assert request_id_context.get() is None
    event = json.loads(
        next(r.message for r in caplog.records if r.name == "kiro.performance")
    )
    assert event["error_type"] == "CancelledError"
    assert event["status_code"] == 200  # Headers were already sent.
