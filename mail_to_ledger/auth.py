"""Login: one operator, one passphrase, a session cookie.

Bind the port to localhost or a private network first; this is the second lock, for the day a device on that network
is not the operator's. The passphrase is stored only as an scrypt hash in `auth.json` (data dir, never the repo), and a
session token only as its SHA-256 in the database, so neither file gives a session away.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import db as DB
from . import paths

COOKIE = "m2l_session"
SESSION_DAYS = 30
LOCKOUT_FAILS = 5
LOCKOUT_MIN = 15
_SCRYPT = dict(n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def hash_passphrase(passphrase: str, salt: Optional[bytes] = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, **_SCRYPT)
    return {"algo": "scrypt", "n": _SCRYPT["n"], "r": _SCRYPT["r"], "p": _SCRYPT["p"],
            "salt": salt.hex(), "hash": dk.hex()}


def set_passphrase(passphrase: str) -> None:
    if len(passphrase) < 12:
        raise ValueError("use at least 12 characters")
    paths.ensure_dirs()
    paths.auth_file().write_text(json.dumps(hash_passphrase(passphrase)), encoding="utf-8")
    try:
        os.chmod(paths.auth_file(), 0o600)
    except OSError:
        pass


def passphrase_set() -> bool:
    return paths.auth_file().exists()


def check_passphrase(passphrase: str) -> bool:
    try:
        rec = json.loads(paths.auth_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    dk = hashlib.scrypt(passphrase.encode("utf-8"), salt=bytes.fromhex(rec["salt"]),
                        n=rec["n"], r=rec["r"], p=rec["p"], maxmem=_SCRYPT["maxmem"], dklen=32)
    return hmac.compare_digest(dk.hex(), rec["hash"])


def _h(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def locked_out(db) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(minutes=LOCKOUT_MIN)).isoformat(timespec="seconds")
    recent = db.execute("SELECT ok FROM login_attempts WHERE at >= ? ORDER BY id DESC LIMIT ?",
                        (since, LOCKOUT_FAILS)).fetchall()
    return len(recent) >= LOCKOUT_FAILS and not any(r[0] for r in recent)


def record_attempt(db, ok: bool) -> None:
    with DB.tx(db):
        db.execute("INSERT INTO login_attempts(at, ok) VALUES (?,?)", (DB.now_utc(), int(ok)))


def new_session(db) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with DB.tx(db):
        db.execute("INSERT INTO sessions(token_hash, created_at, last_seen_at, expires_at) VALUES (?,?,?,?)",
                   (_h(token), now.isoformat(timespec="seconds"), now.isoformat(timespec="seconds"),
                    (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")))
    return token


def valid_session(db, token: Optional[str]) -> bool:
    if not token:
        return False
    r = db.execute("SELECT expires_at, last_seen_at FROM sessions WHERE token_hash=?", (_h(token),)).fetchone()
    if r is None:
        return False
    now = datetime.now(timezone.utc)
    if datetime.fromisoformat(r["expires_at"]) < now:
        return False
    # sliding: a session in use keeps living; touched at most once an hour to keep writes rare
    if datetime.fromisoformat(r["last_seen_at"]) < now - timedelta(hours=1):
        with DB.tx(db):
            db.execute("UPDATE sessions SET last_seen_at=?, expires_at=? WHERE token_hash=?",
                       (now.isoformat(timespec="seconds"),
                        (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds"), _h(token)))
    return True


def end_session(db, token: Optional[str]) -> None:
    if token:
        with DB.tx(db):
            db.execute("DELETE FROM sessions WHERE token_hash=?", (_h(token),))
