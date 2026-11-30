"""The MCP server: every tool is annotated read-only, answers from the demo data, and cannot write."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import date

import pytest

pytest.importorskip("mcp")

from mail_to_ledger import db as DB  # noqa: E402
from mail_to_ledger import demo, inbox, mcp_server  # noqa: E402

TOOLS = {"inbox_open", "books_year", "payments", "chains", "alerts_active", "ai_usage"}


@pytest.fixture
def demo_db():
    demo.prepare(today=date(2026, 3, 18))
    with DB.session() as db:
        for p in inbox.open_items(db):
            if p["kind"] == "purchase" and p["payload"].get("amount") and p["payload"].get("currency") == "USD":
                inbox.accept(db, p["id"])


def call(name: str, **args):
    res = asyncio.run(mcp_server.server.call_tool(name, args))
    assert not getattr(res, "is_error", False), res
    sc = getattr(res, "structured_content", None)
    if sc is not None:
        return sc.get("result", sc)
    return json.loads(res.content[0].text)


def test_every_tool_is_listed_and_annotated_read_only():
    tools = {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}
    assert set(tools) == TOOLS
    for t in tools.values():
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False, t.name
        assert t.description


def test_the_tools_answer_from_the_ledger(demo_db):
    cards = call("inbox_open", limit=500)
    with DB.session() as db:
        assert len(cards) == inbox.count_open(db) == 25        # 27 cards, the two USD purchases accepted
    assert {"id", "kind", "summary", "ai"} <= set(cards[0])
    assert any(c["ai"] == "review" for c in cards)                       # the injection sample
    pays = call("payments")
    assert pays and all(p["direction"] == "out" for p in pays)
    year = int(pays[0]["paid_on"][:4])
    books = call("books_year", year=year)
    assert books["fees_eur"] > 0 and "challenge_fee" in books["by_category"]
    assert call("chains") and call("alerts_active")
    assert call("ai_usage")["calls"] == 0


def test_nothing_private_comes_out(demo_db):
    text = json.dumps([call("inbox_open", limit=500), call("payments")])
    for bad in ("Qm#Fixture-Pw", "raw", "payload_json", "trader@example.com"):
        assert bad not in text, bad


def test_the_connection_cannot_write(demo_db):
    with mcp_server.read_only() as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM payments")


def test_a_missing_database_says_where_to_point(monkeypatch, tmp_path):
    monkeypatch.setenv("M2L_DATA_DIR", str(tmp_path / "nothing"))
    with pytest.raises(RuntimeError, match="M2L_DATA_DIR"):
        with mcp_server.read_only():
            pass
