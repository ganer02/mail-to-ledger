"""The webhook inbox: a mail or a receipt POSTed by another tool (an n8n workflow, a mail server hook, a script).

    POST /api/hooks/mail
    Content-Type: message/rfc822                    a whole mail, raw  -> the same path as a mail from Gmail
                  application/pdf, image/png|jpeg   a receipt          -> stored, plus a card asking what it is
    X-M2L-Timestamp: <unix seconds>
    X-M2L-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>." + the raw body, keyed with the webhook secret>
    X-M2L-Filename: <name>                          optional, for a receipt

Checks, in this order:

1. **Secret.** No webhook secret configured (`M2L_WEBHOOK_SECRET`, its `_FILE` variant, or the keyring) means the
   endpoint does not exist (404).
2. **Size.** A body over 5 MB is refused (413) before it is read in full.
3. **Freshness.** The timestamp must be within 5 minutes of now (401).
4. **Signature.** The signature must match, compared in constant time (401).
5. **Replay.** A signature seen before is refused (409).
6. **Duplicate.** A mail whose Message-ID (or, without one, whose bytes) arrived before is acknowledged and
   ignored (200, `duplicate: true`), so a retrying sender never makes a second card.

DELIBERATE EXCEPTIONS (mail_to_ledger/app.py): this one path needs no login session and no `X-M2L` header, because
the HMAC signature authenticates the sender instead. The host allowlist still applies; `M2L_WEBHOOK_HOSTS` can add
host names that are accepted for this path only.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from email.parser import BytesHeaderParser
from typing import Optional

from . import db as DB
from . import inbox
from . import secretstore as SECRETS

MAX_BYTES = 5 * 1024 * 1024
MAX_SKEW_S = 300
RECEIPT_TYPES = ("application/pdf", "image/png", "image/jpeg")


class WebhookError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def configured() -> bool:
    return bool(SECRETS.get(SECRETS.WEBHOOK_SECRET))


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """The X-M2L-Signature value for a body sent at `timestamp` (what a sender computes)."""
    mac = hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode("ascii") + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify(secret: str, timestamp: Optional[str], signature: Optional[str], body: bytes,
           now: Optional[float] = None) -> int:
    """The timestamp as an int, or a WebhookError (401)."""
    try:
        ts = int(timestamp or "")
    except ValueError:
        raise WebhookError(401, "missing or bad X-M2L-Timestamp") from None
    if abs((now if now is not None else time.time()) - ts) > MAX_SKEW_S:
        raise WebhookError(401, "timestamp too old or in the future")
    if not signature or not hmac.compare_digest(sign(secret, ts, body), signature.strip()):
        raise WebhookError(401, "bad signature")
    return ts


def receive(db, body: bytes, content_type: str, headers: dict, now: Optional[float] = None) -> dict:
    secret = SECRETS.get(SECRETS.WEBHOOK_SECRET)
    if not secret:
        raise WebhookError(404, "not found")
    if len(body) > MAX_BYTES:
        raise WebhookError(413, "body over 5 MB")
    ts = verify(secret, headers.get("x-m2l-timestamp"), headers.get("x-m2l-signature"), body, now)
    sig_sha = hashlib.sha256(headers["x-m2l-signature"].strip().encode()).hexdigest()
    if db.execute("SELECT 1 FROM webhook_events WHERE signature_sha=?", (sig_sha,)).fetchone():
        raise WebhookError(409, "this signature was used before")
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "message/rfc822":
        result = _mail(db, body, ts)
    elif ctype in RECEIPT_TYPES:
        result = _receipt(db, body, ctype, headers.get("x-m2l-filename"), ts)
    else:
        raise WebhookError(415, "send message/rfc822, application/pdf, image/png or image/jpeg")
    with DB.tx(db):
        db.execute("INSERT INTO webhook_events(at, signature_sha, message_id, source_ref, content_type, bytes, result) "
                   "VALUES (?,?,?,?,?,?,?)", (DB.now_utc(), sig_sha, result.get("message_id"),
                                              result.get("source_ref"), ctype, len(body),
                                              "duplicate" if result.get("duplicate") else "accepted"))
    return result


def _mail(db, body: bytes, ts: int) -> dict:
    try:
        hdr = BytesHeaderParser().parsebytes(body)
    except Exception:
        raise WebhookError(400, "not a mail") from None
    if not hdr.get("From") and not hdr.get("Subject"):
        raise WebhookError(400, "not a mail: no From and no Subject header")
    message_id = (hdr.get("Message-ID") or "").strip() or None
    key = message_id or hashlib.sha256(body).hexdigest()
    mid = "wh:" + hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:24]
    seen = db.execute("SELECT 1 FROM email_messages WHERE gmail_id=?", (mid,)).fetchone()
    if seen:
        return {"ok": True, "duplicate": True, "source_ref": mid, "message_id": message_id}
    from .mail import ingest
    pid, ex = ingest.process(db, mid, {"raw": body, "thread_id": None, "internal_ms": ts * 1000})
    return {"ok": True, "duplicate": False, "source_ref": mid, "message_id": message_id, "proposal_id": pid,
            "kind": ex.get("kind")}


def _receipt(db, body: bytes, ctype: str, filename: Optional[str], ts: int) -> dict:
    from .books import receipts
    sha = hashlib.sha256(body).hexdigest()
    ref = f"wh-receipt:{sha[:24]}"
    if db.execute("SELECT 1 FROM proposals WHERE source='webhook' AND source_ref=?", (ref,)).fetchone():
        return {"ok": True, "duplicate": True, "source_ref": ref}
    name = (filename or "").strip()[:120] or f"upload.{ctype.split('/')[1]}"
    with DB.tx(db):
        try:
            rid = receipts.save(db, body, kind="webhook_upload", filename=name, mime=ctype,
                                year=time.strftime("%Y", time.gmtime(ts)))
        except ValueError as e:
            raise WebhookError(400, str(e)) from None
        pid = inbox.propose(db, source="webhook", source_ref=ref, kind="unknown_mail",
                            payload={"receipt_ids": [rid], "note": f"receipt '{name}' arrived through the webhook"},
                            summary=f"A receipt arrived through the webhook ('{name}'): what is it for?")
    return {"ok": True, "duplicate": False, "source_ref": ref, "proposal_id": pid, "receipt_id": rid}
