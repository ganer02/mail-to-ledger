"""The webhook inbox: HMAC over the raw body, a fresh timestamp, no replays, a size cap, duplicates acknowledged,
and the deliberate exceptions (no session, no X-M2L header) only on this one path."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mail_to_ledger import db as DB
from mail_to_ledger import inbox, webhook

SECRET = "whsec-test-only-0123456789abcdef"
SAMPLES = Path(__file__).resolve().parents[1] / "mail_to_ledger" / "samples" / "mail"
URL = "/api/hooks/mail"


@pytest.fixture
def app(env, monkeypatch):
    monkeypatch.setenv("M2L_WEBHOOK_SECRET", SECRET)
    from mail_to_ledger.app import create_app
    return TestClient(create_app())


def post(c, body: bytes, ctype="message/rfc822", ts=None, secret=SECRET, sig=None, **headers):
    ts = int(time.time()) if ts is None else ts
    h = {"Content-Type": ctype, "X-M2L-Timestamp": str(ts),
         "X-M2L-Signature": sig or webhook.sign(secret, ts, body)}
    h.update(headers)
    return c.post(URL, content=body, headers=h)


def mail(name="quillmark_purchase_1") -> bytes:
    return (SAMPLES / f"{name}.eml").read_bytes()


def test_a_signed_mail_becomes_a_card_like_one_from_gmail(app, env):
    r = post(app, mail())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and not j["duplicate"] and j["kind"] == "purchase" and j["source_ref"].startswith("wh:")
    card = inbox.get(env["db"], j["proposal_id"])
    assert card["kind"] == "purchase" and card["payload"]["amount"] == "953.70" and "x3" in card["summary"]
    ev = DB.one(env["db"].execute("SELECT * FROM webhook_events"))
    assert ev["result"] == "accepted" and ev["content_type"] == "message/rfc822"


def test_the_same_mail_twice_makes_one_card(app, env):
    assert post(app, mail()).json()["duplicate"] is False
    again = post(app, mail(), ts=int(time.time()) - 1)               # a retry: new timestamp, new signature
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert inbox.count_open(env["db"]) == 1


def test_a_replayed_signature_is_refused(app):
    ts = int(time.time())
    assert post(app, mail(), ts=ts).status_code == 200
    assert post(app, mail(), ts=ts).status_code == 409


@pytest.mark.parametrize("case", ["wrong-secret", "tampered-body", "no-signature", "old", "future", "no-timestamp"])
def test_bad_signatures_and_stale_timestamps_are_refused(app, env, case):
    body, now = mail(), int(time.time())
    if case == "wrong-secret":
        r = post(app, body, secret="another-secret")
    elif case == "tampered-body":
        r = post(app, body.replace(b"953.70", b"9953.70"), sig=webhook.sign(SECRET, now, body), ts=now)
    elif case == "no-signature":
        r = app.post(URL, content=body, headers={"Content-Type": "message/rfc822", "X-M2L-Timestamp": str(now)})
    elif case == "old":
        r = post(app, body, ts=now - 400)            # well past the 300 s window, whatever the clock does
    elif case == "future":
        r = post(app, body, ts=now + 400)
    else:
        r = app.post(URL, content=body, headers={"Content-Type": "message/rfc822",
                                                 "X-M2L-Signature": webhook.sign(SECRET, now, body)})
    assert r.status_code == 401
    assert inbox.count_open(env["db"]) == 0


def test_too_big_is_refused_before_anything_else(app):
    big = b"From: a@quillmark.example\nSubject: x\n\n" + b"x" * (webhook.MAX_BYTES + 1)
    assert post(app, big).status_code == 413


def test_without_a_secret_the_endpoint_does_not_exist(env):
    from mail_to_ledger.app import create_app
    c = TestClient(create_app())
    assert post(c, mail()).status_code == 404


def test_other_types_and_non_mails_are_refused(app):
    assert post(app, b'{"a": 1}', ctype="application/json").status_code == 415
    assert post(app, b"just some bytes without headers").status_code == 400


def test_a_receipt_is_stored_with_a_card_asking_what_it_is(app, env):
    pdf = b"%PDF-1.4 an invented receipt for the tests"
    r = post(app, pdf, ctype="application/pdf", **{"X-M2L-Filename": "invoice-QF-1.pdf"})
    assert r.status_code == 200, r.text
    card = inbox.get(env["db"], r.json()["proposal_id"])
    assert card["kind"] == "unknown_mail" and card["source"] == "webhook" and "invoice-QF-1.pdf" in card["summary"]
    assert card["payload"]["receipt_ids"] == [r.json()["receipt_id"]]
    again = post(app, pdf, ctype="application/pdf", ts=int(time.time()) - 2)
    assert again.json()["duplicate"] is True


def test_the_exceptions_hold_for_this_path_only(app, env, monkeypatch):
    # no session and no X-M2L header needed here ...
    assert post(app, mail()).status_code == 200
    # ... but every other write still needs both
    assert app.post("/api/inbox/accept-many", json={"ids": []}).status_code == 401
    assert app.get("/api/inbox").status_code == 401
    # the host check still applies to the webhook; M2L_WEBHOOK_HOSTS opens it for this path only
    assert post(app, mail("quillmark_purchase_2"), Host="n8n.internal.example").status_code == 421
    monkeypatch.setenv("M2L_WEBHOOK_HOSTS", "n8n.internal.example")
    from mail_to_ledger.app import create_app
    c = TestClient(create_app())
    assert post(c, mail("quillmark_purchase_2"), Host="n8n.internal.example").status_code == 200
    assert c.get("/healthz", headers={"Host": "n8n.internal.example"}).status_code == 421


def test_the_signature_is_over_timestamp_and_body():
    assert webhook.sign("k", 1700000000, b"body") != webhook.sign("k", 1700000001, b"body")
    assert webhook.sign("k", 1700000000, b"body") != webhook.sign("k", 1700000000, b"bodY")
    with pytest.raises(webhook.WebhookError):
        webhook.verify("k", "1700000000", webhook.sign("k", 1700000000, b"body"), b"body", now=1700000000 + 301)
    assert webhook.verify("k", "1700000000", webhook.sign("k", 1700000000, b"body"), b"body",
                          now=1700000000 + 299) == 1700000000
