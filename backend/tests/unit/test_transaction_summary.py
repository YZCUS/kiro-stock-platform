"""Transaction summary date bounds, account isolation and ORM loading regressions."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import Uuid, create_engine, event
from sqlalchemy.orm import Session

from domain.models.transaction import Transaction


def make_transaction(**values):
    fields = dict(
        stock_id=1,
        quantity=1,
        price=100,
        transaction_type="BUY",
        transaction_date=date(2026, 1, 3),
    )
    fields.update(values)
    return Transaction(**fields)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (None, None, (2, 1, 1, 201.1234, 250.0033, 3.0001, 3, 48.8799)),
        (date(2026, 1, 4), None, (1, 0, 1, 0, 250.0033, 2, 3, 250.0033)),
        (None, date(2026, 1, 3), (1, 1, 0, 201.1234, 0, 1.0001, 0, -201.1234)),
        (date(2026, 1, 4), date(2026, 1, 3), (0,) * 8),
    ],
)
def test_transaction_summary_aggregates_buy_sell_fee_and_tax(
    start, end, expected, monkeypatch
):
    user_id = uuid4()
    engine = create_engine("sqlite://")
    # SQLite needs SQLAlchemy's portable UUID type to create the test table.
    monkeypatch.setattr(Transaction.__table__.c.user_id, "type", Uuid())
    Transaction.__table__.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                make_transaction(
                    id=1,
                    user_id=user_id,
                    total=Decimal("201.1234"),
                    fee=Decimal("1.0001"),
                ),
                make_transaction(
                    id=2,
                    user_id=user_id,
                    transaction_type="SELL",
                    total=Decimal("250.0033"),
                    fee=Decimal("2"),
                    tax=Decimal("3"),
                    transaction_date=date(2026, 1, 4),
                ),
                make_transaction(id=3, user_id=uuid4(), total=Decimal("999")),
            ]
        )
        session.commit()

    loaded = []
    with Session(engine) as session:
        event.listen(
            session, "loaded_as_persistent", lambda _, obj: loaded.append(obj)
        )
        summary = Transaction.calculate_transaction_summary(
            session, user_id, start, end
        )
    engine.dispose()
    assert summary == dict(
        zip(
            (
                "total_transactions",
                "buy_count",
                "sell_count",
                "total_buy_amount",
                "total_sell_amount",
                "total_fee",
                "total_tax",
                "net_amount",
            ),
            expected,
        )
    )
    assert loaded == []
