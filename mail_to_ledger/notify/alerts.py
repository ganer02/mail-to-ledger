"""What needs the operator, as a list of alerts with stable keys.

`evaluate()` recomputes every condition from the database and upserts the alerts table: a condition that holds keeps
its row (and its first_seen_at), one that stopped holding gets `resolved_at`. The key is what makes an alert the
same alert tomorrow, so Telegram sends an urgent one once and then at most one reminder a day (notify.telegram).

Severity: `urgent` goes to the phone at once; `digest` goes into the 08:00 message; `info` is shown on the Home page.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from .. import config as CFG
from .. import db as DB
from ..register import chains


def _put(found: dict, key: str, kind: str, severity: str, title: str, body: str = "", **payload) -> None:
    found[key] = {"kind": kind, "severity": severity, "title": title, "body": body, "payload": payload}


def raise_now(db, key: str, severity: str, title: str, body: str = "") -> None:
    """An alert that is an event rather than a condition (a lockout): recorded now, resolved by acknowledging."""
    now = DB.now_utc()
    with DB.tx(db):
        db.execute("INSERT INTO alerts(key, kind, severity, title, body, first_seen_at, last_seen_at, payload_json) "
                   "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET last_seen_at=excluded.last_seen_at, "
                   "resolved_at=NULL, acked_at=NULL, title=excluded.title, body=excluded.body",
                   (f"{key}:{now[:13]}", key, severity, title, body, now, now, "{}"))


def conditions(db, today: Optional[date] = None) -> dict:
    today = today or date.today()
    found: dict = {}
    accs = DB.rows(db.execute("SELECT * FROM accounts"))
    live = [a for a in accs if a["state"] not in chains.ENDED]

    for a in live:
        name = a.get("label") or f"{CFG.firm(a['firm_key']).get('name', a['firm_key'])} {a.get('login') or '#' + str(a['id'])}"
        # a target reached is waiting for the firm: remind if it lingers
        if a["state"] == "target_reached":
            _put(found, f"target_waiting:{a['id']}", "target_waiting", "digest",
                 f"{name}: target reached, waiting for the firm", "Confirm the pass in the inbox when the firm's "
                 "email arrives.", account_id=a["id"])
        if a["state"] == "awaiting_credentials" and a.get("opened_on"):
            if (today - date.fromisoformat(a["opened_on"][:10])).days >= 2:
                _put(found, f"no_credentials:{a['id']}", "no_credentials", "digest",
                     f"{name}: bought {a['opened_on'][:10]}, no login yet", "", account_id=a["id"])

    # breaches a firm mailed about that the register has not ended yet
    for p in DB.rows(db.execute("SELECT * FROM proposals WHERE status IN ('open','snoozed') AND kind='lifecycle'")):
        pl = json.loads(p["payload_json"])
        if pl.get("event") == "breached":
            _put(found, f"breach:{p['source_ref']}", "breach", "urgent", p["summary"] or "An account breached",
                 "Confirm the end of the chain in the inbox.", proposal_id=p["id"])
    # the inbox
    from .. import inbox
    n = inbox.count_open(db)
    if n:
        _put(found, "inbox", "inbox", "digest", f"{n} item(s) in the inbox to confirm", "")
    # health
    es = DB.one(db.execute("SELECT * FROM email_sync WHERE id=1"))
    if es and es.get("token_error"):
        _put(found, "gmail_token", "gmail_token", "urgent", "Gmail access failed",
             f"{es['token_error']}. Re-authorise with `python -m mail_to_ledger auth-google`, or replace the token "
             "file that M2L_GOOGLE_TOKEN_FILE points at.")
    runs = DB.rows(db.execute("SELECT ok FROM backup_runs ORDER BY id DESC LIMIT 2"))
    if len(runs) == 2 and not any(r["ok"] for r in runs):
        _put(found, "backup_fail", "backup_fail", "urgent", "The last two backups failed", "See Health.")
    from ..books import fx
    sd = fx.stale_days(db)
    if sd is not None and sd > 4:
        _put(found, "ecb_stale", "ecb_stale", "digest", f"ECB rates are {sd} days old", "See Health.")
    return found


def evaluate(db, today: Optional[date] = None) -> dict:
    """Upsert the alerts table from the current conditions. Returns {"new": [...], "active": n, "resolved": n}."""
    found = conditions(db, today)
    now = DB.now_utc()
    new = []
    with DB.tx(db):
        known = {r["key"]: r for r in DB.rows(db.execute("SELECT * FROM alerts"))}
        for key, a in found.items():
            k = known.get(key)
            if k is None:
                db.execute("INSERT INTO alerts(key, kind, severity, title, body, first_seen_at, last_seen_at, "
                           "payload_json) VALUES (?,?,?,?,?,?,?,?)",
                           (key, a["kind"], a["severity"], a["title"], a["body"], now, now, json.dumps(a["payload"])))
                new.append(key)
            else:
                db.execute("UPDATE alerts SET last_seen_at=?, resolved_at=NULL, title=?, body=?, severity=?, "
                           "payload_json=? WHERE key=?",
                           (now, a["title"], a["body"], a["severity"], json.dumps(a["payload"]), key))
                if k.get("resolved_at"):
                    new.append(key)
        resolved = 0
        for key, k in known.items():
            if key not in found and not k.get("resolved_at") and k["kind"] != "login_lockout":
                db.execute("UPDATE alerts SET resolved_at=? WHERE key=?", (now, key))
                resolved += 1
    return {"new": new, "active": len(found), "resolved": resolved}


def active(db, severity: Optional[str] = None) -> list[dict]:
    q = "SELECT * FROM alerts WHERE resolved_at IS NULL"
    args: list = []
    if severity:
        q += " AND severity=?"
        args.append(severity)
    out = DB.rows(db.execute(q + " ORDER BY CASE severity WHEN 'urgent' THEN 0 WHEN 'digest' THEN 1 ELSE 2 END, "
                                 "first_seen_at", args))
    for a in out:
        a["payload"] = json.loads(a.pop("payload_json") or "{}")
    return out


def ack(db, key: str) -> None:
    with DB.tx(db):
        db.execute("UPDATE alerts SET acked_at=? WHERE key=?", (DB.now_utc(), key))
