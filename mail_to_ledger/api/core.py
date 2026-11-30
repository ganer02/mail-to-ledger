"""Login and health."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from .. import auth, paths
from .. import db as DB
from .. import secretstore as SECRETS

router = APIRouter()


class LoginIn(BaseModel):
    passphrase: str


@router.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    with DB.session() as db:
        if not auth.passphrase_set():
            raise HTTPException(503, "no passphrase set yet: run `python -m mail_to_ledger set-passphrase`")
        if auth.locked_out(db):
            raise HTTPException(429, f"too many wrong tries; wait {auth.LOCKOUT_MIN} minutes")
        ok = auth.check_passphrase(body.passphrase)
        auth.record_attempt(db, ok)
        if not ok:
            time.sleep(1.0)
            if auth.locked_out(db):
                from ..notify import alerts
                alerts.raise_now(db, "login_lockout", "urgent", "Login locked",
                                 f"{auth.LOCKOUT_FAILS} wrong passphrases in a row; locked for {auth.LOCKOUT_MIN} min.")
            raise HTTPException(401, "wrong passphrase")
        token = auth.new_session(db)
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=secure, path="/")
    return {"ok": True}


@router.post("/api/logout")
def logout(request: Request, response: Response):
    with DB.session() as db:
        auth.end_session(db, request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@router.get("/api/session")
def session(request: Request):
    with DB.session() as db:
        from .. import demo
        return {"logged_in": auth.valid_session(db, request.cookies.get(auth.COOKIE)),
                "passphrase_set": auth.passphrase_set(), "demo": demo.active() or demo.is_demo(db)}


@router.get("/api/health")
def health():
    from ..books import fx
    with DB.session() as db:
        jobs = DB.rows(db.execute("SELECT * FROM job_runs ORDER BY name"))
        mail = DB.one(db.execute("SELECT label_name, last_sync_at, token_ok_at, token_error, backfill_done_at, "
                                 "backfill_count FROM email_sync WHERE id=1"))
        backup = DB.one(db.execute("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 1"))
        tg = DB.one(db.execute("SELECT at, ok, error FROM telegram_log ORDER BY id DESC LIMIT 1"))
        fx_newest = db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0]
        stale = fx.stale_days(db)
    return {"jobs": jobs, "mail": mail, "backup": backup, "telegram": tg,
            "fx": {"newest": fx_newest, "stale_days": stale}, "data_dir": str(paths.data_dir()),
            "secrets": SECRETS.describe(), "keyring": SECRETS.backend_name(), "ai": _ai_stats()}


def _ai_stats() -> dict:
    from .. import ai
    with DB.session() as db:
        return ai.stats(db)
