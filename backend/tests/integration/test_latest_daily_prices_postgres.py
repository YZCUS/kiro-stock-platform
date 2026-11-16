"""Latest-price semantics on PostgreSQL, using an opt-in local test database.

Set KIRO_TEST_POSTGRES_URL to a local asyncpg URL. Each test uses a new schema
inside a transaction that is rolled back; existing application tables are unused.
"""

import os
import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from domain.market_data.daily_prices import fetch_latest_daily_price_rows_by_stock
from domain.models.market_data_bar import MarketDataBar
from domain.models.stock import Stock


@pytest_asyncio.fixture
async def price_db():
    url = os.environ.get("KIRO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("KIRO_TEST_POSTGRES_URL is required for PostgreSQL integration")
    parsed = make_url(url)
    host = parsed.query.get("host", parsed.host or "")
    if parsed.drivername != "postgresql+asyncpg" or not (
        host in {"localhost", "127.0.0.1", "::1"} or host.startswith("/")
    ):
        pytest.fail("Use an explicit local PostgreSQL test database")

    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                schema = "test_daily_" + uuid4().hex
                await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
                await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                await connection.run_sync(Stock.__table__.create)
                await connection.run_sync(MarketDataBar.__table__.create)
                await connection.execute(
                    insert(Stock),
                    [
                        {
                            "id": i,
                            "symbol": f"TEST{i}",
                            "market": "TW" if i % 2 else "US",
                        }
                        for i in range(1, 13)
                    ],
                )
                async with AsyncSession(bind=connection) as session:
                    yield session
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


def bar(row_id, **changes):
    row = {
        "id": row_id,
        "stock_id": 1,
        "symbol": "TEST1",
        "market": "TW",
        "timeframe": "1d",
        "timestamp": datetime(2026, 3, 10, 0, tzinfo=timezone.utc),
        "open_price": Decimal("100"),
        "high_price": Decimal("200"),
        "low_price": Decimal("1"),
        "close_price": Decimal(100) + Decimal(row_id) / 100,
        "volume": row_id,
        "source": f"fixture_{row_id}",
        "source_type": "source",
        "is_adjusted": False,
        "quality_status": "complete",
        "created_at": datetime(2026, 3, 11, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 3, 11, tzinfo=timezone.utc),
    }
    row.update(changes)
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "less_preferred,preferred",
    [
        ({"source_type": "derived"}, {"quality_status": "partial"}),
        ({"quality_status": "partial"}, {}),
        ({"is_adjusted": True}, {}),
        ({"updated_at": datetime(2026, 3, 10, tzinfo=timezone.utc)}, {}),
        ({}, {}),  # The larger id breaks a tie.
    ],
    ids=["source", "quality", "adjustment", "updated_at", "id"],
)
async def test_canonical_preference(price_db, less_preferred, preferred):
    rows = [bar(1, **less_preferred), bar(2, **preferred)]
    await price_db.execute(insert(MarketDataBar), rows)
    result = await fetch_latest_daily_price_rows_by_stock(price_db, [1])
    assert result[1][0]["close_price"] == rows[1]["close_price"]
    assert result[1][0]["volume"] == 2
    assert result[1][0]["date"] == date(2026, 3, 10)
    assert result[1][0]["price_rank"] == 1
    assert len(result[1]) == 1


@pytest.mark.asyncio
async def test_invalid_and_intraday_rows_do_not_displace_valid_history(price_db):
    rows = [
        bar(1, timestamp=datetime(2020, 1, 1, tzinfo=timezone.utc)),
        bar(
            2,
            **{
                field: Decimal("NaN")
                for field in ("open_price", "high_price", "low_price", "close_price")
            },
        ),
        bar(3, timeframe="5m"),
    ]
    await price_db.execute(insert(MarketDataBar), rows)
    result = await fetch_latest_daily_price_rows_by_stock(price_db, [1, 2, 999])
    assert list(result) == [1]
    assert [row["date"] for row in result[1]] == [date(2020, 1, 1)]
    assert result[1][0]["close_price"] == rows[0]["close_price"]


@pytest.mark.asyncio
async def test_market_dates_and_us_daylight_saving(price_db):
    rows = [
        bar(1, timestamp=datetime(2026, 3, 8, 16, tzinfo=timezone.utc)),
        bar(
            2,
            stock_id=2,
            market="US",
            timestamp=datetime(2026, 3, 8, 4, 30, tzinfo=timezone.utc),
        ),
        bar(
            3,
            stock_id=2,
            market="US",
            timestamp=datetime(2026, 3, 8, 5, 30, tzinfo=timezone.utc),
        ),
        bar(
            4,
            stock_id=2,
            market="US",
            timestamp=datetime(2026, 3, 9, 4, 30, tzinfo=timezone.utc),
        ),
    ]
    await price_db.execute(insert(MarketDataBar), rows)
    result = await fetch_latest_daily_price_rows_by_stock(price_db, [1, 2], 3)
    assert [r["date"] for r in result[1]] == [date(2026, 3, 9)]
    assert [r["date"] for r in result[2]] == [
        date(2026, 3, 9),
        date(2026, 3, 8),
        date(2026, 3, 7),
    ]
    assert [r["volume"] for r in result[2]] == [4, 3, 2]


def expected_prices(rows, ids, limit):
    """Independent Python reference for valid bars, precedence and local dates."""
    grouped = {}
    for row in rows:
        values = [
            row[key] for key in ("open_price", "high_price", "low_price", "close_price")
        ]
        if row["stock_id"] not in ids or row["timeframe"] != "1d":
            continue
        if not all(value.is_finite() and value > 0 for value in values):
            continue
        zone = ZoneInfo("Asia/Taipei" if row["market"] == "TW" else "America/New_York")
        day = row["timestamp"].astimezone(zone).date()
        key = (row["stock_id"], day)
        priority = (
            row["source_type"] != "source",
            row["quality_status"] not in ("complete", "backfilled", "corrected"),
            row["is_adjusted"],
            -row["updated_at"].timestamp(),
            -row["id"],
        )
        if key not in grouped or priority < grouped[key][0]:
            grouped[key] = (priority, row)
    result = {}
    for stock_id in sorted(set(ids)):
        days = sorted((day for sid, day in grouped if sid == stock_id), reverse=True)
        for rank, day in enumerate(days[: max(0, limit)], 1):
            row = grouped[stock_id, day][1]
            result.setdefault(stock_id, []).append(
                {
                    "stock_id": stock_id,
                    "date": day,
                    "close_price": row["close_price"],
                    "volume": row["volume"],
                    "updated_at": row["updated_at"],
                    "price_rank": rank,
                }
            )
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [-1, 0, 1, 2, 5, 100])
async def test_mixed_history_matches_python_reference(price_db, limit):
    rng = random.Random(731)
    rows = []
    for row_id in range(1, 1001):
        stock_id = rng.randint(1, 10)
        row = bar(
            row_id,
            stock_id=stock_id,
            market="TW" if stock_id % 2 else "US",
            timeframe=rng.choice(["1d", "1d", "1d", "5m"]),
            timestamp=datetime(2026, 3, 1, tzinfo=timezone.utc)
            + timedelta(hours=rng.randrange(240)),
            source_type=rng.choice(["source", "derived"]),
            quality_status=rng.choice(
                ["complete", "backfilled", "corrected", "partial", "missing"]
            ),
            is_adjusted=rng.choice([True, False]),
            updated_at=datetime(2026, 3, 12, tzinfo=timezone.utc)
            + timedelta(hours=rng.randrange(5)),
        )
        if row_id % 17 == 0:
            for field in ("open_price", "high_price", "low_price", "close_price"):
                row[field] = Decimal("NaN")
        rows.append(row)
    await price_db.execute(insert(MarketDataBar), rows)
    ids = [1, 2, 5, 10, 10, 11, 999]
    expected = expected_prices(rows, ids, limit)
    actual = await fetch_latest_daily_price_rows_by_stock(price_db, iter(ids), limit)
    assert actual == expected


@pytest.mark.asyncio
async def test_empty_request_does_not_access_database():
    assert await fetch_latest_daily_price_rows_by_stock(None, iter(())) == {}
