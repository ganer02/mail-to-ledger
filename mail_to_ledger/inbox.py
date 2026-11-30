"""The inbox: what the app found and the operator has not yet decided on.

Every email (from the Gmail label or the webhook inbox) and every receipt POSTed to the webhook becomes a PROPOSAL
with its payload prefilled. Nothing reaches the register or the books until the operator accepts it, possibly after editing the
payload. A proposal is unique per (source, source_ref, kind), so re-reading the same email or the same halt never
makes a second one.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import db as DB
from .books import ledger, receipts
from .money import dec
from .register import chains

KINDS = ("purchase", "payment_in", "payment_out", "account_new", "lifecycle", "unknown_mail")


def propose(db, *, source: str, source_ref: str, kind: str, payload: dict, summary: str,
            confidence: Optional[float] = None) -> Optional[int]:
    """Insert a proposal unless one for the same source already exists. Returns its id when new."""
    if kind not in KINDS:
        raise ValueError(kind)
    cur = db.execute("INSERT OR IGNORE INTO proposals(source, source_ref, kind, summary, payload_json, confidence, "
                     "status, created_at) VALUES (?,?,?,?,?,?,'open',?)",
                     (source, source_ref, kind, summary, json.dumps(payload, default=str), confidence, DB.now_utc()))
    return cur.lastrowid if cur.rowcount else None


def open_items(db, include_snoozed: bool = False) -> list[dict]:
    now = DB.now_utc()
    q = "SELECT * FROM proposals WHERE status IN ('open','snoozed')"
    out = []
    for p in DB.rows(db.execute(q + " ORDER BY created_at, id")):
        if p["status"] == "snoozed" and not include_snoozed and (p["snooze_until"] or "") > now:
            continue
        p["payload"] = json.loads(p.pop("payload_json"))
        out.append(p)
    return out


def count_open(db) -> int:
    now = DB.now_utc()
    return db.execute("SELECT COUNT(*) FROM proposals WHERE status='open' OR (status='snoozed' AND "
                      "COALESCE(snooze_until,'') <= ?)", (now,)).fetchone()[0]


def get(db, pid: int) -> dict:
    p = DB.one(db.execute("SELECT * FROM proposals WHERE id=?", (pid,)))
    if p is None:
        raise KeyError(pid)
    p["payload"] = json.loads(p.pop("payload_json"))
    return p


def _decide(db, pid: int, status: str, result_tbl: Optional[str] = None, result_id: Optional[int] = None) -> None:
    db.execute("UPDATE proposals SET status=?, decided_at=?, result_tbl=?, result_id=? WHERE id=?",
               (status, DB.now_utc(), result_tbl, result_id, pid))
    DB.audit(db, "proposals", pid, status, after={"result_tbl": result_tbl, "result_id": result_id})


def reject(db, pid: int) -> None:
    with DB.tx(db):
        _decide(db, pid, "rejected")


def snooze(db, pid: int, days: int = 3) -> None:
    until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
    with DB.tx(db):
        db.execute("UPDATE proposals SET status='snoozed', snooze_until=? WHERE id=?", (until, pid))


def accept(db, pid: int, edited: Optional[dict] = None, as_kind: Optional[str] = None) -> dict:
    """Apply the proposal (with the operator's edits) and close it. `as_kind` turns an unknown mail into a known
    kind. Returns {"tbl", "id"} of what it created or changed."""
    p = get(db, pid)
    if p["status"] not in ("open", "snoozed"):
        raise ValueError(f"proposal {pid} is already {p['status']}")
    payload = dict(p["payload"])
    payload.update(edited or {})
    kind = as_kind or p["kind"]
    with DB.tx(db):
        tbl, rid = _APPLY[kind](db, payload, p)
        _decide(db, pid, "accepted", tbl, rid)
    return {"tbl": tbl, "id": rid}


def accept_many(db, ids: list[int]) -> list[dict]:
    """The batch-confirm button: each item is applied as it stands, one transaction each, so one bad item does not
    block the rest. Returns one result (or error) per id."""
    out = []
    for i in ids:
        try:
            out.append({"id": i, "ok": True, **accept(db, i)})
        except Exception as e:                       # reported per item, the rest go on
            out.append({"id": i, "ok": False, "error": str(e)})
    return out


# ── appliers: each runs inside the accept transaction ─────────────────────────────────────────────────────────────

def _receipts(db, payment_id: int, payload: dict) -> None:
    for rid in payload.get("receipt_ids") or []:
        receipts.attach(db, payment_id, int(rid))


def _apply_purchase(db, pl: dict, p: dict):
    """A challenge bought: the purchase, its fee payment (none for a free one), and an account waiting for
    credentials (one per unit of `quantity`)."""
    firm = pl["firm_key"]
    pur = chains.create_purchase(db, firm_key=firm, product_key=pl.get("product_key"), size_usd=pl.get("size_usd"),
                                 order_ref=pl.get("order_ref"), ordered_on=pl.get("paid_on"), source=p["source"],
                                 source_ref=p["source_ref"])
    if dec(pl.get("amount") or 0) > 0:
        size = int(pl["size_usd"]) if pl.get("size_usd") else ""
        desc = pl.get("description") or f"{firm} {pl.get('product_key') or ''} {size}".strip()
        lines = [{"category": "challenge_fee", "purchase_id": pur, "description": desc}]
        if pl.get("addon_amount"):
            lines = [{"category": "challenge_fee", "purchase_id": pur,
                      "amount": str(dec(pl["amount"]) - dec(pl["addon_amount"])), "description": desc},
                     {"category": "reset_addon", "purchase_id": pur, "amount": pl["addon_amount"],
                      "description": pl.get("addon_description") or "add-on"}]
        pay = ledger.create_payment(db, direction="out", paid_on=pl["paid_on"], method=pl.get("method") or "card",
                                    currency=pl.get("currency") or "USD", amount=pl["amount"], lines=lines,
                                    counterparty_firm=firm, reference=pl.get("order_ref"),
                                    method_detail=pl.get("method_detail"), crypto=pl.get("crypto"),
                                    eur_actual=pl.get("eur_actual"), status="confirmed", source=p["source"],
                                    source_ref=p["source_ref"])
        _receipts(db, pay, pl)
    if pl.get("create_account", True):
        # one order can buy several accounts ("Quantity 3" in the order table), each waiting for its login
        for _ in range(max(1, int(pl.get("quantity") or 1))):
            chains.create_account(db, firm_key=firm, phase="evaluation", state="awaiting_credentials",
                                  size_usd=pl.get("size_usd"), purchase_id=pur, opened_on=pl.get("paid_on"),
                                  source=p["source"], source_ref=p["source_ref"])
    return "purchases", pur


def _apply_payment(direction: str):
    def run(db, pl: dict, p: dict):
        lines = pl.get("lines")
        if not lines:
            if direction == "in":
                gross, fee = pl.get("gross"), pl.get("fee")
                lines = [{"category": pl.get("category") or "payout", "account_id": pl.get("account_id"),
                          "amount": gross if gross not in (None, "") else None}]
                if fee not in (None, "", 0, "0"):
                    lines.append({"category": "payout_fee", "account_id": pl.get("account_id"),
                                  "amount": str(-dec(fee).copy_abs())})
                if gross in (None, ""):
                    lines[0]["amount"] = None
            else:
                lines = [{"category": pl.get("category") or "other_fee", "purchase_id": pl.get("purchase_id"),
                          "account_id": pl.get("account_id")}]
        pay = ledger.create_payment(db, direction=direction, paid_on=pl["paid_on"], method=pl.get("method") or "bank",
                                    currency=pl.get("currency") or "USD", amount=pl["amount"], lines=lines,
                                    counterparty_firm=pl.get("firm_key"), reference=pl.get("reference"),
                                    method_detail=pl.get("method_detail"), crypto=pl.get("crypto"),
                                    eur_actual=pl.get("eur_actual"), status="confirmed", source=p["source"],
                                    source_ref=p["source_ref"], note=pl.get("note"))
        _receipts(db, pay, pl)
        return "payments", pay
    return run


def _apply_account_new(db, pl: dict, p: dict):
    """Credentials arrived: fill the waiting account of that purchase, or a new account (a funded login is a child
    of the evaluation it came from)."""
    firm = pl["firm_key"]
    login = str(pl["login"])
    hit = chains.account_by_login(db, firm, login)
    if hit:
        return "accounts", hit["id"]
    target = pl.get("account_id")
    if not target and pl.get("phase", "evaluation") == "evaluation":
        w = DB.one(db.execute("SELECT id FROM accounts WHERE firm_key=? AND state='awaiting_credentials' AND "
                              "login IS NULL AND (? IS NULL OR size_usd=?) ORDER BY id LIMIT 1",
                              (firm, pl.get("size_usd"), pl.get("size_usd"))))
        target = w["id"] if w else None
    if target:
        db.execute("UPDATE accounts SET login=?, server=COALESCE(?, server), state='active', updated_at=? WHERE id=?",
                   (login, pl.get("server"), DB.now_utc(), target))
        chains.add_event(db, target, "credentials", source=p["source"], source_ref=p["source_ref"],
                         detail={"login": login, "server": pl.get("server")})
        return "accounts", target
    aid = chains.create_account(db, firm_key=firm, login=login, server=pl.get("server"),
                                phase=pl.get("phase") or "evaluation", state="active",
                                size_usd=pl.get("size_usd"), purchase_id=pl.get("purchase_id"),
                                parent_account_id=pl.get("parent_account_id"), opened_on=pl.get("opened_on"),
                                source=p["source"], source_ref=p["source_ref"])
    return "accounts", aid


def _apply_lifecycle(db, pl: dict, p: dict):
    aid = pl.get("account_id")
    if not aid:
        raise ValueError("pick the account this is about first")
    state = {"target_reached": "target_reached", "passed": "passed", "breached": "breached", "closed": "closed",
             "active": "active", "expired": "expired"}[pl["event"]]
    chains.set_state(db, int(aid), state, kind=pl["event"], occurred_at=pl.get("at"), source=p["source"],
                     source_ref=p["source_ref"], detail={"reason": pl.get("reason") or pl.get("detail")})
    return "accounts", int(aid)


def _apply_unknown(db, pl: dict, p: dict):
    raise ValueError("choose what this email is (purchase, payout, credentials, ...) before accepting it")


_APPLY = {
    "purchase": _apply_purchase,
    "payment_in": _apply_payment("in"),
    "payment_out": _apply_payment("out"),
    "account_new": _apply_account_new,
    "lifecycle": _apply_lifecycle,
    "unknown_mail": _apply_unknown,
}
