"""Deterministic synthetic accounts and an independent Decimal reference."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

FIRST = date(2026, 1, 1)
SIZES = {1: 10_000, 2: 100, 3: 20_000, 4: 0}
ROUTE = "/api/v1/portfolio/transactions/summary"
LOCAL_SECRET = "only-for-the-disposable-kiro-evaluation"
SCRAPE_TOKEN = "synthetic-evaluation-scrape"
CASES = {
    "10k": (1, None, None),
    "100": (2, None, None),
    "one_day": (1, FIRST, FIRST),
    "start_only": (1, FIRST + timedelta(days=90), None),
    "end_only": (1, None, FIRST + timedelta(days=3)),
    "reversed": (1, FIRST + timedelta(days=5), FIRST),
    "empty": (4, None, None),
}


def rows(account):
    for i in range(SIZES[account]):
        kind = "SELL" if i % 3 == 0 else "BUY"
        quantity = Decimal(i % 10 + 1)
        price = Decimal(100000 + (i * 19 + account * 17) % 1000000).scaleb(-4)
        fee = Decimal(i % 19).scaleb(-4)
        tax = Decimal(i % 11).scaleb(-4) if kind == "SELL" else Decimal(0)
        gross = quantity * price
        yield dict(
            user_id=UUID(int=account),
            stock_id=1,
            transaction_type=kind,
            transaction_date=FIRST + timedelta(days=i % 100),
            quantity=quantity,
            price=price,
            fee=fee,
            tax=tax,
            total=gross + fee + tax if kind == "BUY" else gross - fee - tax,
        )


def expected(account, start, end):
    matching = [
        r
        for r in rows(account)
        if (start is None or r["transaction_date"] >= start)
        and (end is None or r["transaction_date"] <= end)
    ]
    buys = [r["total"] for r in matching if r["transaction_type"] == "BUY"]
    sells = [r["total"] for r in matching if r["transaction_type"] == "SELL"]
    return dict(
        total_transactions=len(matching),
        buy_count=len(buys),
        sell_count=len(sells),
        total_buy_amount=float(sum(buys)),
        total_sell_amount=float(sum(sells)),
        total_fee=float(sum(r["fee"] for r in matching)),
        total_tax=float(sum(r["tax"] for r in matching)),
        net_amount=float(sum(sells) - sum(buys)),
    )


def headers(account):
    from jose import jwt

    token = jwt.encode({"sub": str(UUID(int=account))}, LOCAL_SECRET, algorithm="HS256")
    return {"Authorization": "Bearer " + token}


def params(start, end):
    return {
        key: str(value)
        for key, value in (("start_date", start), ("end_date", end))
        if value is not None
    }
