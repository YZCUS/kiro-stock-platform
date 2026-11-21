import asyncio
import json
import logging

import httpx
import pytest
from fastapi import FastAPI
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from app.main import app as platform_app
from app.settings import get_settings
from core import metrics
from core.observability import RequestMetricsMiddleware


@pytest.mark.asyncio
async def test_scrape_requires_token_and_excludes_its_own_requests(monkeypatch):
    monkeypatch.setattr(get_settings(), "INTERNAL_API_TOKEN", "synthetic-scrape-token")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=platform_app), base_url="http://test"
    ) as client:
        assert (await client.get(metrics.METRICS_PATH)).status_code == 401
        assert (
            await client.get("/missing-private-123?token=private-456")
        ).status_code == 404
        scrape = await client.get(
            metrics.METRICS_PATH, headers={"X-Internal-Token": "synthetic-scrape-token"}
        )
    assert scrape.status_code == 200
    assert scrape.headers["content-type"].startswith("text/plain")
    samples = [
        s
        for family in text_string_to_metric_families(scrape.text)
        for s in family.samples
    ]
    assert any(
        s.name == "kiro_http_requests_total"
        and s.labels == {"route": "unmatched", "method": "GET", "status_class": "4xx"}
        and s.value >= 1
        for s in samples
    )
    assert not any(s.labels.get("route") == metrics.METRICS_PATH for s in samples)
    assert all(
        value not in scrape.text
        for value in ("private-123", "private-456", "synthetic-scrape-token")
    )


@pytest.mark.asyncio
async def test_concurrent_sql_timing_errors_and_gauge(caplog):
    engine = create_engine("sqlite://")
    metrics.instrument_database(engine)
    app = FastAPI()
    app.add_middleware(RequestMetricsMiddleware)
    started, release = asyncio.Event(), asyncio.Event()

    @app.get("/probe/{identifier}")
    async def probe(identifier: str):
        with engine.connect() as conn:
            conn.execute(text("select 1"))
            if identifier == "slow":
                started.set()
                await release.wait()
                conn.execute(text("select 2"))
            else:
                with pytest.raises(DBAPIError):
                    conn.execute(text("select * from private_test_table"))
                conn.execute(text("select 3"))

    route = "/probe/{identifier}"
    baseline = (
        metrics.REGISTRY.get_sample_value(
            "kiro_http_db_statements_total", {"route": route}
        )
        or 0
    )
    caplog.set_level(logging.INFO, logger="kiro.performance")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        pending = asyncio.create_task(client.get("/probe/slow"))
        await asyncio.wait_for(started.wait(), timeout=2)
        try:
            response = await client.get("/probe/other")
            assert response.status_code == 200
            assert (
                metrics.REGISTRY.get_sample_value("kiro_http_requests_in_flight") == 1
            )
        finally:
            release.set()
            slow = await pending
    engine.dispose()
    assert metrics.REGISTRY.get_sample_value("kiro_http_requests_in_flight") == 0
    assert (
        metrics.REGISTRY.get_sample_value(
            "kiro_http_db_statements_total", {"route": route}
        )
        - baseline
        == 5
    )
    assert (
        metrics.REGISTRY.get_sample_value(
            "kiro_http_db_execute_seconds_total", {"route": route}
        )
        > 0
    )
    events = {
        e["request_id"]: e
        for r in caplog.records
        if r.name == "kiro.performance"
        for e in [json.loads(r.message)]
    }
    assert events[slow.headers["x-request-id"]]["db_statements"] == 2
    assert events[response.headers["x-request-id"]]["db_statements"] == 3
    assert "private_test_table" not in caplog.text
