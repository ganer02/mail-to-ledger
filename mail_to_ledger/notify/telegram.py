"""Telegram, SEND-ONLY.

This module calls `sendMessage` and nothing else: another process (a bot you already run) may own `getUpdates`, and
a second reader would swallow its updates. A test checks that the word getUpdates appears nowhere in the package.

The bot token and the chat id come from mail_to_ledger.secretstore (M2L_TELEGRAM_TOKEN / M2L_TELEGRAM_CHAT_ID, their
_FILE variants, or the keyring). `M2L_TELEGRAM_OFF=1` switches sending off whatever is configured (tests, dry runs).
Every message starts with [Ledger].
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

from .. import db as DB
from .. import secretstore as SECRETS

API = "https://api.telegram.org/bot{token}/sendMessage"
PREFIX = "[Ledger]"
CHUNK = 3500
MIN_GAP_S = 5.0
MAX_PER_HOUR = 10
_last_sent = 0.0


def _creds() -> tuple[str, str]:
    """(token, chat id), both empty when switched off or not configured."""
    if os.environ.get("M2L_TELEGRAM_OFF") == "1":
        return "", ""
    return SECRETS.get(SECRETS.TELEGRAM_TOKEN) or "", SECRETS.get(SECRETS.TELEGRAM_CHAT_ID) or ""


def md(text: str) -> str:
    """Neutralise legacy-Markdown characters in a value (labels like sprint_1step)."""
    out = str(text)
    for ch in ("\\", "_", "*", "`", "["):
        out = out.replace(ch, "\\" + ch)
    return out


def configured() -> bool:
    token, chat = _creds()
    return bool(token and chat)


def _post(url: str, data: dict, timeout: float = 20.0) -> tuple[int, dict]:
    body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {}


def chunks(text: str, size: int = CHUNK) -> list[str]:
    """Split on line boundaries into messages under Telegram's limit (with room to spare: 3,500 characters)."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > size and cur:
            out.append(cur)
            cur = ""
        while len(line) > size:
            out.append(line[:size])
            line = line[size:]
        cur += line
    if cur:
        out.append(cur)
    return out


def sent_last_hour(db) -> int:
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 3600))
    return db.execute("SELECT COUNT(*) FROM telegram_log WHERE ok=1 AND at >= ?", (since,)).fetchone()[0]


def send(db, text: str, kind: str = "misc", alert_keys: Optional[list] = None, markdown: bool = True,
         post: Callable = _post, sleep: Callable = time.sleep, force: bool = False) -> bool:
    """Send one (possibly chunked) message. Best effort: never raises. Honours 429 retry_after once."""
    global _last_sent
    token, chat = _creds()
    if not token or not chat:
        _log(db, kind, False, None, "not configured", alert_keys)
        return False
    if not force and sent_last_hour(db) >= MAX_PER_HOUR:
        _log(db, kind, False, None, "rate limit: 10 an hour", alert_keys)
        return False
    ok_all = True
    for part in chunks(f"{PREFIX} {text}"):
        gap = MIN_GAP_S - (time.monotonic() - _last_sent)
        if gap > 0:
            sleep(gap)
        url = API.format(token=token)
        data = {"chat_id": chat, "text": part, "disable_web_page_preview": True}
        if markdown:
            data["parse_mode"] = "Markdown"
        status, res = post(url, data)
        if status == 429:
            wait = float(((res or {}).get("parameters") or {}).get("retry_after") or 5)
            sleep(min(wait, 60))
            status, res = post(url, data)
        if status == 400 and markdown:
            # a format Telegram refuses is not a reason to lose the words: send it plain
            data.pop("parse_mode", None)
            status, res = post(url, data)
        _last_sent = time.monotonic()
        ok = status == 200 and bool((res or {}).get("ok"))
        ok_all = ok_all and ok
        _log(db, kind, ok, status, None if ok else str((res or {}).get("description") or status), alert_keys)
    return ok_all


def _log(db, kind, ok, status, error, keys) -> None:
    try:
        with DB.tx(db):
            db.execute("INSERT INTO telegram_log(at, kind, ok, http_status, error, alert_keys_json) "
                       "VALUES (?,?,?,?,?,?)", (DB.now_utc(), kind, int(bool(ok)), status, error,
                                                json.dumps(keys or [])))
    except Exception:
        pass


def send_urgent(db, post: Callable = _post, sleep: Callable = time.sleep) -> int:
    """Urgent alerts not yet sent, or last sent more than 24 h ago and not acknowledged, in ONE message."""
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    due = DB.rows(db.execute(
        "SELECT * FROM alerts WHERE resolved_at IS NULL AND acked_at IS NULL AND severity='urgent' AND "
        "(last_sent_at IS NULL OR last_sent_at < ?) ORDER BY first_seen_at", (cutoff,)))
    if not due:
        return 0
    lines = ["*Needs you now*"]
    for a in due:
        again = " (reminder)" if a.get("last_sent_at") else ""
        lines.append(f"- {md(a['title'])}{again}")
        if a.get("body"):
            lines.append(f"  {md(a['body'])}")
    ok = send(db, "\n".join(lines), kind="urgent", alert_keys=[a["key"] for a in due], post=post, sleep=sleep)
    if ok:
        with DB.tx(db):
            for a in due:
                db.execute("UPDATE alerts SET last_sent_at=?, sent_count=sent_count+1 WHERE key=?",
                           (DB.now_utc(), a["key"]))
    return len(due) if ok else 0
