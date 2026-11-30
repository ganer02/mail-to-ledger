"""The inbox: list, accept (with edits), accept many, reject, snooze."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db as DB
from .. import inbox

router = APIRouter()


@router.get("/api/inbox")
def items(snoozed: bool = False):
    with DB.session() as db:
        return inbox.open_items(db, include_snoozed=snoozed)


class AcceptIn(BaseModel):
    payload: Optional[dict] = None
    as_kind: Optional[str] = None


@router.post("/api/inbox/{pid}/accept")
def accept(pid: int, body: AcceptIn):
    with DB.session() as db:
        try:
            return inbox.accept(db, pid, body.payload, body.as_kind)
        except KeyError:
            raise HTTPException(404, "no such item")
        except Exception as e:
            raise HTTPException(400, str(e))


class ManyIn(BaseModel):
    ids: list[int]


@router.post("/api/inbox/accept-many")
def accept_many(body: ManyIn):
    with DB.session() as db:
        return inbox.accept_many(db, body.ids)


@router.post("/api/inbox/{pid}/reject")
def reject(pid: int):
    with DB.session() as db:
        inbox.reject(db, pid)
        return {"ok": True}


@router.post("/api/inbox/{pid}/snooze")
def snooze(pid: int, days: int = 3):
    with DB.session() as db:
        inbox.snooze(db, pid, days)
        return {"ok": True}
