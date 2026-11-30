"""docs/queries.sql: every query runs on a real database and answers what it says."""
from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from mail_to_ledger import db as DB
from mail_to_ledger import demo, inbox, paths

SQL = (Path(__file__).resolve().parents[1] / "docs" / "queries.sql").read_text(encoding="utf-8")
BLOCKS = dict(re.findall(r"-- name: (\w+)\n(.*?)(?=\n-- name: |\Z)", SQL, flags=re.S))


@pytest.fixture
def ro():
    """The demo database with some cards accepted, opened read-only as the queries file says."""
    demo.prepare(today=date(2026, 3, 18))
    with DB.session() as db:
        for p in inbox.open_items(db):
            if p["kind"] in ("purchase", "payment_in") and p["payload"].get("amount") and \
                    p["payload"].get("currency") in ("USD", "EUR"):
                try:
                    inbox.accept(db, p["id"])
                except Exception:
                    pass
    con = sqlite3.connect(f"file:{paths.db_path().as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    yield con
    con.close()


def test_the_file_has_the_documented_queries():
    assert set(BLOCKS) >= {"net_by_year_and_firm", "net_by_month", "chain_result", "payout_fee_rate",
                           "payments_without_receipt", "inbox_aging", "who_decided", "ai_usage_by_day",
                           "ai_rejections", "webhook_traffic", "audit_trail"}


def test_each_query_runs_and_the_answers_add_up(ro):
    for name in sorted(BLOCKS):
        try:
            ro.execute(BLOCKS[name]).fetchall()
        except sqlite3.Error as e:
            pytest.fail(f"{name}: {e}")
    rows = [dict(r) for r in ro.execute(BLOCKS["net_by_year_and_firm"])]
    assert rows and all(r["net_eur"] == pytest.approx(r["payouts_eur"] - r["fees_eur"], abs=0.01) for r in rows)
    months = [dict(r) for r in ro.execute(BLOCKS["net_by_month"])]
    assert months[-1]["running_eur"] == pytest.approx(sum(r["net_eur"] for r in months), abs=0.01)
    assert months[-1]["running_eur"] == pytest.approx(sum(r["net_eur"] for r in rows), abs=0.01)
    decided = {r["decided_by"]: r["mails"] for r in ro.execute(BLOCKS["who_decided"])}
    assert decided.get("rules", 0) > 20 and decided.get("review") == 1        # the injection sample
    fee = [dict(r) for r in ro.execute(BLOCKS["payout_fee_rate"])]
    assert all(r["fee_pct"] is None or 0 <= r["fee_pct"] < 10 for r in fee)
    with pytest.raises(sqlite3.OperationalError):                 # read-only means read-only
        ro.execute("DELETE FROM payments")
