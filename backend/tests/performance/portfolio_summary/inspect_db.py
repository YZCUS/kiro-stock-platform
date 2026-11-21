"""Run inside the selected backend snapshot; the URL must be the private test DB."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import create_engine, event, insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from workload import CASES, ROUTE, SIZES, expected, headers, rows

url = make_url(os.environ["DATABASE_URL"])
assert url.database == "kiro_summary_eval" and url.username == "kiro_eval"
assert url.host is None and Path(url.query["host"]).is_absolute()
from core import database
from domain.models import Stock, Transaction, User, UserPortfolio


def seed():
    engine = create_engine(url.set(drivername="postgresql+psycopg2"))
    with engine.begin() as conn:
        for model in (User, Stock, UserPortfolio, Transaction):
            model.__table__.create(conn, checkfirst=False)
        conn.execute(insert(Stock), {"id": 1, "symbol": "SYN", "market": "US"})
        for account in SIZES:
            conn.execute(
                insert(User),
                {
                    "id": UUID(int=account),
                    "email": f"case{account}@example.invalid",
                    "username": f"case{account}",
                    "hashed_password": "unused",
                },
            )
            dataset = list(rows(account))
            for offset in range(0, len(dataset), 1000):
                conn.execute(insert(Transaction), dataset[offset : offset + 1000])
        conn.execute(text("ANALYZE transactions"))
        print(
            json.dumps(
                {
                    "postgres": conn.scalar(text("SHOW server_version")),
                    "rows": conn.scalar(text("SELECT count(*) FROM transactions")),
                }
            )
        )
    engine.dispose()


async def diagnose():
    from app.main import app

    loaded, statements = [], []

    @event.listens_for(Session, "loaded_as_persistent")
    def loaded_row(session, obj):
        if isinstance(obj, Transaction):
            loaded.append(1)

    @event.listens_for(database.engine.sync_engine, "after_cursor_execute")
    def executed(conn, cursor, statement, parameters, context, many):
        statements.append(
            {
                "operation": "summary" if "FROM transactions" in statement else "other",
                "returned_rows": cursor.rowcount,
            }
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        for key in ("100", "10k"):
            loaded.clear()
            statements.clear()
            account, start, end = CASES[key]
            response = await client.get(ROUTE, headers=headers(account))
            assert response.status_code == 200 and response.json() == expected(
                account, start, end
            )
            print(
                json.dumps(
                    {
                        "case": key,
                        "statements": statements,
                        "transaction_objects": len(loaded),
                        "response_sha256": hashlib.sha256(response.content).hexdigest(),
                    }
                )
            )
    await database.engine.dispose()


if __name__ == "__main__":
    if sys.argv[1] == "seed":
        seed()
    elif sys.argv[1] == "profile":
        asyncio.run(diagnose())
    else:
        raise SystemExit("Use seed or profile.")
