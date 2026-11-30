"""A small MCP server that lets an AI assistant READ the ledger: the inbox, the books, the chains, the alerts.

    python -m mail_to_ledger mcp          (stdio; needs the `mcp` extra: pip install "mail-to-ledger[mcp]")

Read-only by construction, not by promise: every tool opens the database with SQLite's `mode=ro`, so a write would
fail inside SQLite even if a tool tried one. No tool returns a mail body, a password, a receipt file or a secret; card
payloads are reduced to what the inbox list shows. Every tool carries the read-only annotation.

Example client configuration (Claude Desktop, Claude Code, ...):

    {"mcpServers": {"mail-to-ledger": {"command": "python", "args": ["-m", "mail_to_ledger", "mcp"],
                                       "env": {"M2L_DATA_DIR": "/path/to/data"}}}}
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator, Optional

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import db as DB
from . import paths

RO = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

server = MCPServer(
    "mail-to-ledger",
    instructions="A read-only view of a prop-firm ledger: confirmed payments in EUR at ECB rates, the inbox of "
                 "cards waiting for the operator, the account chains and the alerts. Amounts are in cents unless a "
                 "field says EUR or USD. Nothing here can change the books; the operator confirms cards in the app.")


@contextmanager
def read_only() -> Iterator[sqlite3.Connection]:
    p = paths.db_path()
    if not p.exists():
        raise RuntimeError(f"no database at {p}: set M2L_DATA_DIR to the app's data folder")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


@server.tool(annotations=RO, description="The cards waiting in the inbox (newest last): what each one is, its "
                                         "summary and, for AI-suggested cards, which tier made it.")
def inbox_open(limit: int = 50) -> list[dict]:
    from . import inbox
    with read_only() as db:
        items = inbox.open_items(db)[-max(1, min(int(limit), 500)):]
    return [{"id": p["id"], "kind": p["kind"], "summary": p["summary"], "created_at": p["created_at"],
             "confidence": p["confidence"], "firm": p["payload"].get("firm_key"),
             "amount": p["payload"].get("amount"), "currency": p["payload"].get("currency"),
             "ai": (p["payload"].get("ai") or {}).get("decided_by")} for p in items]


@server.tool(annotations=RO, description="One tax year's confirmed books: fees, payouts and net in EUR, and the "
                                         "totals per category.")
def books_year(year: int) -> dict:
    from .books import ledger
    with read_only() as db:
        t = ledger.year_totals(db, int(year))
    return {"year": int(year), "fees_eur": t["fees_eur_cents"] / 100, "payouts_eur": t["income_eur_cents"] / 100,
            "net_eur": t["net_eur_cents"] / 100,
            "by_category": {k: {"lines": v["n"], "eur": v["eur_cents"] / 100, "usd": v["usd_cents"] / 100,
                                "eur_missing": v["eur_missing"]} for k, v in t["by_category"].items()}}


@server.tool(annotations=RO, description="Confirmed payments, optionally for one year and one direction "
                                         "('in' = received, 'out' = paid).")
def payments(year: Optional[int] = None, direction: Optional[str] = None, limit: int = 100) -> list[dict]:
    q, args = "SELECT * FROM payments WHERE status='confirmed'", []
    if year:
        q += " AND paid_on >= ? AND paid_on < ?"
        args += [f"{int(year)}-01-01", f"{int(year) + 1}-01-01"]
    if direction in ("in", "out"):
        q += " AND direction = ?"
        args.append(direction)
    q += " ORDER BY paid_on DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 1000)))
    with read_only() as db:
        rows = DB.rows(db.execute(q, args))
    return [{"id": r["id"], "paid_on": r["paid_on"], "direction": r["direction"], "amount": r["amount_orig"],
             "currency": r["currency"], "method": r["method"], "firm": r["counterparty_firm"],
             "eur": (r["eur_cents_actual"] if r["eur_cents_actual"] is not None else r["eur_cents_ecb"] or 0) / 100,
             "reference": r["reference"]} for r in rows]


@server.tool(annotations=RO, description="Every purchase and the accounts it became: firm, state, phase, and the "
                                         "fees and payouts linked to it in USD and EUR.")
def chains() -> list[dict]:
    from .register import chains as C
    with read_only() as db:
        out = C.chains(db)
    return [{"firm": c["firm_key"], "state": c["state"], "phase": c["phase"], "login": c["login"],
             "size_usd": c["size_usd"], "fees_usd": c["fees_usd_cents"] / 100,
             "payouts_usd": c["payouts_usd_cents"] / 100, "fees_eur": c["fees_eur_cents"] / 100,
             "payouts_eur": c["payouts_eur_cents"] / 100} for c in out]


@server.tool(annotations=RO, description="The alerts that are active now (urgent, digest, info).")
def alerts_active() -> list[dict]:
    from .notify import alerts
    with read_only() as db:
        act = alerts.active(db)
    return [{"severity": a["severity"], "kind": a["kind"], "title": a["title"], "body": a["body"],
             "since": a["first_seen_at"]} for a in act]


@server.tool(annotations=RO, description="How the AI tiers have been used: calls per tier, accepted and rejected "
                                         "answers, and the total cost in USD.")
def ai_usage() -> dict:
    with read_only() as db:
        rows = DB.rows(db.execute("SELECT tier, ok, COUNT(*) n, SUM(COALESCE(cost_usd,0)) cost FROM ai_runs "
                                  "GROUP BY tier, ok"))
    return {"calls": sum(r["n"] for r in rows), "cost_usd": round(sum(r["cost"] or 0 for r in rows), 6),
            "by_tier": [{"tier": r["tier"], "accepted": bool(r["ok"]), "calls": r["n"]} for r in rows]}


def main() -> None:
    server.run("stdio")
