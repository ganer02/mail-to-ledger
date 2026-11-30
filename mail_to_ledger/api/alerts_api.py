"""Alerts, the Home summary, Telegram test."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException

from .. import db as DB
from .. import inbox
from ..books import ledger
from ..notify import alerts, telegram

router = APIRouter()


@router.get("/api/alerts")
def list_alerts():
    with DB.session() as db:
        return alerts.active(db)


@router.post("/api/alerts/evaluate")
def evaluate():
    with DB.session() as db:
        return alerts.evaluate(db)


@router.post("/api/alerts/{key:path}/ack")
def ack(key: str):
    with DB.session() as db:
        alerts.ack(db, key)
        return {"ok": True}


@router.post("/api/telegram/test")
def test_telegram():
    with DB.session() as db:
        if not telegram.configured():
            raise HTTPException(400, "Telegram is not configured (M2L_TELEGRAM_TOKEN / M2L_TELEGRAM_CHAT_ID)")
        ok = telegram.send(db, "test message from mail-to-ledger", kind="test", force=True)
        return {"ok": ok}


@router.get("/api/home")
def home():
    with DB.session() as db:
        yr = date.today().year
        yt = ledger.year_totals(db, yr)
        act = alerts.active(db)
        return {
            "year": yr, "fees_eur_cents": yt["fees_eur_cents"], "income_eur_cents": yt["income_eur_cents"],
            "net_eur_cents": yt["net_eur_cents"], "inbox_open": inbox.count_open(db),
            "alerts": act,
        }
