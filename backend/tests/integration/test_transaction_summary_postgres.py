"""Verify monetary precision using PostgreSQL NUMERIC on an isolated temporary table."""

import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from domain.models.transaction import Transaction


def test_net_amount_keeps_four_decimals_when_buy_and_sell_round_to_same_float():
    url = os.getenv("KIRO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set KIRO_TEST_POSTGRES_URL to run on local PostgreSQL")
    parsed = make_url(url)
    host = parsed.query.get("host", parsed.host or "")
    assert parsed.get_backend_name() == "postgresql" and (
        host in {"localhost", "127.0.0.1", "::1"} or host.startswith("/")
    )
    engine = create_engine(parsed.set(drivername="postgresql+psycopg2"))
    owner = uuid4()
    buy = Decimal("9007199254740993.0001")
    sell = Decimal("9007199254740993.0003")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TEMP TABLE transactions (user_id uuid, transaction_type text, "
                    "total numeric(20,4), fee numeric(20,4), tax numeric(20,4)) ON COMMIT DROP"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO pg_temp.transactions VALUES (:owner, :kind, :total, 0, 0)"
                ),
                [
                    dict(owner=owner, kind="BUY", total=buy),
                    dict(owner=owner, kind="SELL", total=sell),
                ],
            )
            with Session(connection) as session:
                summary = Transaction.calculate_transaction_summary(session, owner)
        assert summary["total_buy_amount"] == summary["total_sell_amount"] == float(buy)
        assert summary["net_amount"] == float(sell - buy) == 0.0002
    finally:
        engine.dispose()
