"""Alerts, Telegram (send-only, deduped, rate-limited) and the morning digest."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from mail_to_ledger import db as DB
from mail_to_ledger import inbox
from mail_to_ledger.notify import alerts, digest, telegram
from mail_to_ledger.register import chains


class FakePost:
    def __init__(self, status=200, first=None):
        self.calls, self.status, self.first = [], status, first

    def __call__(self, url, data):
        self.calls.append((url, data))
        if self.first is not None and len(self.calls) == 1:
            return self.first
        return self.status, {"ok": self.status == 200, "parameters": {"retry_after": 1}}


def _tg_on(monkeypatch):
    monkeypatch.delenv("M2L_TELEGRAM_OFF", raising=False)
    monkeypatch.setenv("M2L_TELEGRAM_TOKEN", "000000:test-token")
    monkeypatch.setenv("M2L_TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setattr(telegram, "MIN_GAP_S", 0.0)


def test_urgent_sent_once_then_daily(env, monkeypatch):
    _tg_on(monkeypatch)
    db = env["db"]
    alerts.raise_now(db, "login_lockout", "urgent", "Login locked", "x")
    fp = FakePost()
    assert telegram.send_urgent(db, post=fp, sleep=lambda s: None) == 1
    assert telegram.send_urgent(db, post=fp, sleep=lambda s: None) == 0          # deduped
    assert len(fp.calls) == 1
    url, data = fp.calls[0]
    assert url.endswith("/sendMessage") and data["text"].startswith("[Ledger]")
    assert data["chat_id"] == "-100"


def test_rate_limit_and_markdown_fallback(env, monkeypatch):
    _tg_on(monkeypatch)
    db = env["db"]
    fp = FakePost(first=(400, {"ok": False, "description": "can't parse entities"}))
    assert telegram.send(db, "label_with_underscore", post=fp, sleep=lambda s: None)
    assert "parse_mode" not in fp.calls[1][1]                                  # sent again as plain text
    fp2 = FakePost()
    for _ in range(12):
        telegram.send(db, "x", post=fp2, sleep=lambda s: None)
    assert telegram.sent_last_hour(db) <= telegram.MAX_PER_HOUR
    fp3 = FakePost(first=(429, {"ok": False, "parameters": {"retry_after": 2}}))
    waits = []
    telegram.send(db, "y", post=fp3, sleep=waits.append, force=True)
    assert 2 in waits


def test_off_switch_wins_over_a_configured_bot(env, monkeypatch):
    _tg_on(monkeypatch)
    monkeypatch.setenv("M2L_TELEGRAM_OFF", "1")
    fp = FakePost()
    assert not telegram.configured()
    assert telegram.send(env["db"], "x", post=fp, sleep=lambda s: None) is False
    assert fp.calls == []


def test_register_alerts(env):
    db = env["db"]
    with DB.tx(db):
        pur = chains.create_purchase(db, firm_key="quillmark", product_key="sprint_1step", size_usd=10000)
        chains.create_account(db, firm_key="quillmark", purchase_id=pur, state="awaiting_credentials",
                              opened_on="2025-03-01", size_usd=10000)
        chains.create_account(db, firm_key="quillmark", login="71300777", state="target_reached")
    inbox.propose(db, source="email", source_ref="b1", kind="lifecycle", summary="Quillmark: account 71300777 breached",
                  payload={"event": "breached", "logins": ["71300777"]})
    found = alerts.conditions(db, today=date(2025, 3, 4))
    kinds = {v["kind"]: v for v in found.values()}
    assert kinds["no_credentials"]["severity"] == "digest"
    assert "Quillmark Funded 71300777" in kinds["target_waiting"]["title"]
    assert kinds["breach"]["severity"] == "urgent"
    assert kinds["inbox"]["title"].startswith("1 item")


def test_health_alerts(env):
    db = env["db"]
    with DB.tx(db):
        db.execute("INSERT INTO backup_runs(started_at, ok) VALUES ('2025-03-01T22:15:00+00:00', 0)")
        db.execute("INSERT INTO backup_runs(started_at, ok) VALUES ('2025-03-02T22:15:00+00:00', 0)")
        db.execute("INSERT INTO email_sync(id, label_name, token_error) VALUES (1, 'Ledger', 'RefreshError: expired')")
        old = (datetime.now(timezone.utc) - timedelta(days=10)).date().isoformat()
        db.execute("INSERT INTO fx_rates(rate_date, usd_per_eur, source, fetched_at) VALUES (?, '1.1', 'test', ?)",
                   (old, DB.now_utc()))
    found = alerts.conditions(db)
    assert found["backup_fail"]["severity"] == "urgent"
    assert found["gmail_token"]["severity"] == "urgent" and "auth-google" in found["gmail_token"]["body"]
    assert "ecb_stale" in found


def test_alert_resolves_when_condition_ends(env):
    db = env["db"]
    pid = inbox.propose(db, source="email", source_ref="r1", kind="payment_out", summary="fee",
                        payload={"paid_on": "2025-06-02", "amount": "5", "method": "card", "currency": "USD"})
    assert "inbox" in alerts.evaluate(db)["new"]
    inbox.reject(db, pid)
    res = alerts.evaluate(db)
    assert res["resolved"] == 1
    assert not [a for a in alerts.active(db) if a["kind"] == "inbox"]


def test_digest_text(env):
    db = env["db"]
    inbox.propose(db, source="email", source_ref="d1", kind="unknown_mail", summary="?", payload={})
    alerts.evaluate(db)
    t = digest.text(db, today=date(2025, 3, 4))
    assert "To confirm: 1 inbox item(s)" in t and "Health:" in t and "backup never ran" in t
    assert json.dumps(t)                                       # plain text, nothing exotic
