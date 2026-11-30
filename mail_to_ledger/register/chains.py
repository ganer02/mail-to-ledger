"""The account chain: purchase -> evaluation login -> funded login(s) -> end.

A purchase is one order. Its first account is the evaluation; when it passes, the firm issues a NEW login for the
funded account, which becomes a child (parent_account_id) of the evaluation. A two-step product adds a verification
account in between. The chain's state is the state of its newest account; its money is every payment line linked to
the purchase or to any of its accounts.

States:
  awaiting_credentials  bought, no login yet
  active                trading (or ready to)
  target_reached        the target is reached; waiting for the firm's review
  passed                the firm confirmed the pass; a funded login follows
  breached / closed / expired / refunded   ended
"""
from __future__ import annotations

import json
from typing import Optional

from .. import db as DB

STATES = ("awaiting_credentials", "active", "target_reached", "passed", "breached", "closed", "expired", "refunded")
ENDED = ("breached", "closed", "expired", "refunded")
PHASES = ("evaluation", "verification", "funded")


def account_by_login(db, firm_key: str, login: str) -> Optional[dict]:
    return DB.one(db.execute("SELECT * FROM accounts WHERE firm_key=? AND login=?", (firm_key, str(login))))


def create_purchase(db, *, firm_key: str, product_key: Optional[str] = None, size_usd: Optional[float] = None,
                    order_ref: Optional[str] = None, ordered_on: Optional[str] = None,
                    source: str = "manual", source_ref: Optional[str] = None, note: Optional[str] = None) -> int:
    now = DB.now_utc()
    cur = db.execute("INSERT INTO purchases(firm_key, product_key, size_usd, order_ref, ordered_on, status, "
                     "source, source_ref, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (firm_key, product_key, size_usd, order_ref, ordered_on, "ordered", source, source_ref,
                      note, now, now))
    DB.audit(db, "purchases", cur.lastrowid, "create", after=dict(firm_key=firm_key, product_key=product_key,
                                                                  size_usd=size_usd, order_ref=order_ref))
    return cur.lastrowid


def create_account(db, *, firm_key: str, login: Optional[str] = None, server: Optional[str] = None,
                   phase: str = "evaluation", state: str = "active",
                   size_usd: Optional[float] = None, purchase_id: Optional[int] = None,
                   parent_account_id: Optional[int] = None, opened_on: Optional[str] = None,
                   label: Optional[str] = None, note: Optional[str] = None, source: str = "manual",
                   source_ref: Optional[str] = None) -> int:
    if phase not in PHASES:
        raise ValueError(f"phase {phase!r}")
    if state not in STATES:
        raise ValueError(f"state {state!r}")
    now = DB.now_utc()
    cur = db.execute(
        "INSERT INTO accounts(purchase_id, parent_account_id, firm_key, server, login, phase, state, "
        "size_usd, opened_on, label, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (purchase_id, parent_account_id, firm_key, server, None if login in (None, "") else str(login), phase, state,
         size_usd, opened_on, label, note, now, now))
    aid = cur.lastrowid
    add_event(db, aid, "created", source=source, source_ref=source_ref,
              detail=dict(phase=phase, state=state, login=login))
    if purchase_id:
        db.execute("UPDATE purchases SET status='credentials', updated_at=? WHERE id=? AND status='ordered'",
                   (now, purchase_id))
    return aid


def add_event(db, account_id: int, kind: str, *, occurred_at: Optional[str] = None, source: str = "manual",
              source_ref: Optional[str] = None, detail: Optional[dict] = None) -> int:
    cur = db.execute("INSERT INTO account_events(account_id, kind, occurred_at, source, source_ref, detail_json, "
                     "created_at) VALUES (?,?,?,?,?,?,?)",
                     (account_id, kind, occurred_at or DB.now_utc(), source, source_ref,
                      json.dumps(detail or {}, default=str), DB.now_utc()))
    return cur.lastrowid


def set_state(db, account_id: int, state: str, *, kind: Optional[str] = None, occurred_at: Optional[str] = None,
              source: str = "manual", source_ref: Optional[str] = None, detail: Optional[dict] = None) -> None:
    if state not in STATES:
        raise ValueError(f"state {state!r}")
    before = DB.one(db.execute("SELECT state, ended_on FROM accounts WHERE id=?", (account_id,)))
    if before is None:
        raise KeyError(account_id)
    day = (occurred_at or DB.now_utc())[:10]
    sets = {"state": state, "updated_at": DB.now_utc()}
    if state in ENDED:
        sets["ended_on"] = before["ended_on"] or day
        sets["end_reason"] = (detail or {}).get("reason") or state
    db.execute(f"UPDATE accounts SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), account_id))
    add_event(db, account_id, kind or state, occurred_at=occurred_at, source=source, source_ref=source_ref,
              detail=dict(detail or {}, before=before["state"], after=state))
    DB.audit(db, "accounts", account_id, "state", before=before, after=sets)


def chain_root(db, account_id: int) -> dict:
    """The first account of the chain this account belongs to."""
    acc = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)))
    seen = set()
    while acc and acc.get("parent_account_id") and acc["id"] not in seen:
        seen.add(acc["id"])
        acc = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (acc["parent_account_id"],)))
    return acc


def chains(db) -> list[dict]:
    """One row per chain (a purchase, or a lone account without one), newest account state, fees and payouts."""
    accs = DB.rows(db.execute("SELECT * FROM accounts ORDER BY id"))
    by_id = {a["id"]: a for a in accs}
    roots: dict[int, list] = {}
    for a in accs:
        r = a
        hop = 0
        while r.get("parent_account_id") in by_id and hop < 20:
            r = by_id[r["parent_account_id"]]
            hop += 1
        roots.setdefault(r["id"], []).append(a)
    purchases = {p["id"]: p for p in DB.rows(db.execute("SELECT * FROM purchases"))}
    money = _money_by_chain(db, roots, by_id)
    out = []
    used_purchases = set()
    for rid, members in roots.items():
        members.sort(key=lambda a: a["id"])
        newest = members[-1]
        pid = next((m["purchase_id"] for m in members if m.get("purchase_id")), None)
        used_purchases.add(pid)
        p = purchases.get(pid) if pid else None
        out.append(dict(chain_id=rid, purchase=p, accounts=members, firm_key=newest["firm_key"],
                        state=newest["state"],
                        phase=newest["phase"], login=newest.get("login"), size_usd=newest.get("size_usd"),
                        **money.get(rid, {"fees_usd_cents": 0, "payouts_usd_cents": 0, "fees_eur_cents": 0,
                                          "payouts_eur_cents": 0})))
    for pid, p in purchases.items():
        if pid not in used_purchases:          # bought, no account yet
            m = _money_for(db, purchase_ids=[pid], account_ids=[])
            out.append(dict(chain_id=None, purchase=p, accounts=[], firm_key=p["firm_key"],
                            state="awaiting_credentials" if p["status"] in ("ordered", "credentials") else p["status"],
                            phase="evaluation", login=None, size_usd=p.get("size_usd"), **m))
    return out


def _money_by_chain(db, roots: dict, by_id: dict) -> dict:
    out = {}
    for rid, members in roots.items():
        pids = sorted({m["purchase_id"] for m in members if m.get("purchase_id")})
        out[rid] = _money_for(db, purchase_ids=pids, account_ids=[m["id"] for m in members])
    return out


def _money_for(db, purchase_ids: list, account_ids: list) -> dict:
    from ..books import ledger
    return ledger.totals_for(db, purchase_ids=purchase_ids, account_ids=account_ids)
