"""The 08:00 Telegram message: what needs the operator today, in a few lines. Plain words, no statistics."""
from __future__ import annotations

from datetime import date
from typing import Optional

from .. import db as DB
from .. import inbox
from ..books import fx, ledger
from . import alerts, telegram


def text(db, today: Optional[date] = None) -> str:
    today = today or date.today()
    act = alerts.active(db)
    md = telegram.md
    L = [f"*{today.strftime('%a %d.%m')}*"]
    urgent = [a for a in act if a["severity"] == "urgent"]
    if urgent:
        L.append("Needs you now: " + "; ".join(md(a["title"]) for a in urgent))
    n = inbox.count_open(db)
    if n:
        L.append(f"To confirm: {n} inbox item(s)")
    other = [a for a in act if a["kind"] in ("target_waiting", "no_credentials")]
    for a in other[:5]:
        L.append("- " + md(a["title"]))
    yt = ledger.year_totals(db, today.year)
    L.append(f"{today.year} so far: fees {yt['fees_eur_cents'] / 100:,.0f} EUR, payouts "
             f"{yt['income_eur_cents'] / 100:,.0f} EUR, net {yt['net_eur_cents'] / 100:,.0f} EUR")
    hb = []
    b = DB.one(db.execute("SELECT ok, finished_at FROM backup_runs ORDER BY id DESC LIMIT 1"))
    hb.append("backup " + ("ok" if b and b["ok"] else "NOT ok" if b else "never ran"))
    es = DB.one(db.execute("SELECT token_error, last_sync_at FROM email_sync WHERE id=1"))
    hb.append("Gmail " + ("FAILING" if es and es.get("token_error") else "ok" if es and es.get("last_sync_at")
                          else "not set up"))
    sd = fx.stale_days(db)
    hb.append("ECB " + ("none" if sd is None else f"{sd}d old"))
    L.append("Health: " + ", ".join(hb))
    return "\n".join(L)


def send(db, today: Optional[date] = None) -> bool:
    return telegram.send(db, text(db, today), kind="digest")
