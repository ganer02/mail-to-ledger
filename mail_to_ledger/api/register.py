"""The register: purchases, accounts, chains, and the firms from the config."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config as CFG
from .. import db as DB
from ..register import chains

router = APIRouter()


@router.get("/api/accounts")
def accounts(include_ended: bool = True):
    with DB.session() as db:
        q = "SELECT * FROM accounts" + ("" if include_ended else " WHERE state NOT IN (%s)" % ",".join(
            f"'{s}'" for s in chains.ENDED)) + " ORDER BY id DESC"
        out = []
        for a in DB.rows(db.execute(q)):
            a["firm_name"] = CFG.firm(a["firm_key"]).get("name") or a["firm_key"]
            out.append(a)
        return out


@router.get("/api/chains")
def all_chains():
    with DB.session() as db:
        out = chains.chains(db)
        for c in out:
            c["firm_name"] = CFG.firm(c["firm_key"]).get("name") or c["firm_key"]
        return sorted(out, key=lambda c: (c["state"] in chains.ENDED, -(c["chain_id"] or 0)))


@router.get("/api/accounts/{aid}")
def account(aid: int):
    with DB.session() as db:
        a = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (aid,)))
        if not a:
            raise HTTPException(404, "no such account")
        a["events"] = DB.rows(db.execute("SELECT * FROM account_events WHERE account_id=? ORDER BY id", (aid,)))
        a["purchase"] = DB.one(db.execute("SELECT * FROM purchases WHERE id=?", (a["purchase_id"],))) \
            if a.get("purchase_id") else None
        a["children"] = DB.rows(db.execute("SELECT id, login, phase, state FROM accounts WHERE parent_account_id=?",
                                           (aid,)))
        a["payments"] = DB.rows(db.execute(
            "SELECT DISTINCT p.id, p.paid_on, p.direction, p.currency, p.amount_orig, p.status FROM payments p JOIN "
            "payment_lines l ON l.payment_id=p.id WHERE l.account_id=? OR (l.purchase_id IS NOT NULL AND "
            "l.purchase_id=?) ORDER BY p.paid_on", (aid, a.get("purchase_id"))))
        return a


class AccountIn(BaseModel):
    firm_key: str
    login: Optional[str] = None
    server: Optional[str] = None
    phase: str = "evaluation"
    state: str = "active"
    size_usd: Optional[float] = None
    purchase_id: Optional[int] = None
    parent_account_id: Optional[int] = None
    opened_on: Optional[str] = None
    label: Optional[str] = None
    note: Optional[str] = None


@router.post("/api/accounts")
def create_account(body: AccountIn):
    if body.firm_key not in CFG.firms():
        raise HTTPException(400, f"unknown firm {body.firm_key!r}")
    with DB.session() as db:
        try:
            with DB.tx(db):
                aid = chains.create_account(db, **body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": aid}


class AccountPatch(BaseModel):
    state: Optional[str] = None
    reason: Optional[str] = None
    occurred_at: Optional[str] = None
    label: Optional[str] = None
    note: Optional[str] = None
    login: Optional[str] = None
    server: Optional[str] = None
    phase: Optional[str] = None
    size_usd: Optional[float] = None
    purchase_id: Optional[int] = None
    parent_account_id: Optional[int] = None
    opened_on: Optional[str] = None


@router.patch("/api/accounts/{aid}")
def patch_account(aid: int, body: AccountPatch):
    ch = body.model_dump(exclude_unset=True)
    with DB.session() as db:
        a = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (aid,)))
        if not a:
            raise HTTPException(404, "no such account")
        try:
            with DB.tx(db):
                if "state" in ch:
                    chains.set_state(db, aid, ch.pop("state"), occurred_at=ch.pop("occurred_at", None),
                                     detail={"reason": ch.pop("reason", None)})
                ch.pop("reason", None)
                ch.pop("occurred_at", None)
                if "phase" in ch and ch["phase"] not in chains.PHASES:
                    raise ValueError(f"phase {ch['phase']!r}")
                if ch:
                    ch["updated_at"] = DB.now_utc()
                    db.execute(f"UPDATE accounts SET {', '.join(f'{k}=?' for k in ch)} WHERE id=?",
                               (*ch.values(), aid))
                    DB.audit(db, "accounts", aid, "edit", before={k: a.get(k) for k in ch}, after=ch)
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        return {"ok": True}


@router.get("/api/firms")
def firms():
    out = {}
    for k, f in CFG.firms().items():
        out[k] = {"name": f.get("name"), "currency": f.get("currency"),
                  "products": {pk: {"name": p.get("name"),
                                    "sizes": {str(s): v for s, v in (p.get("sizes") or {}).items()}}
                               for pk, p in (f.get("products") or {}).items()}}
    return out
