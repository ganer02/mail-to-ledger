"""The web app: login, the locks on every route, and the main flows through the API."""
from __future__ import annotations

import re

from conftest import REPO, add_rates
from fastapi.testclient import TestClient


def test_every_route_needs_a_session(env):
    from mail_to_ledger import auth
    from mail_to_ledger.app import create_app
    auth.set_passphrase("correct horse battery")
    c = TestClient(create_app())
    assert c.get("/healthz").text == "ok"
    for path in ("/api/home", "/api/inbox", "/api/accounts", "/api/payments", "/api/health", "/api/chains",
                 "/api/export/2025.csv", "/api/alerts", "/api/firms"):
        assert c.get(path).status_code == 401, path
    assert "Passphrase" in c.get("/").text                 # the page itself shows the login
    r = c.post("/api/login", json={"passphrase": "wrong one here"}, headers={"X-M2L": "1"})
    assert r.status_code == 401


def test_healthz_is_open_and_says_nothing(env):
    from mail_to_ledger.app import create_app
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200 and r.text == "ok"


def test_lockout_after_five_wrong(env, monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    from mail_to_ledger import auth
    from mail_to_ledger.app import create_app
    auth.set_passphrase("correct horse battery")
    c = TestClient(create_app())
    for _ in range(5):
        c.post("/api/login", json={"passphrase": "nope nope nope"})
    r = c.post("/api/login", json={"passphrase": "correct horse battery"})
    assert r.status_code == 429


def test_writes_need_the_csrf_header(client):
    r = client.post("/api/fx/refresh", headers={"X-M2L": ""})
    assert r.status_code == 403


def test_unknown_host_refused(client):
    assert client.get("/api/home", headers={"Host": "evil.example.net"}).status_code == 421
    assert client.get("/api/home", headers={"Host": "ledger.example.com"}).status_code == 200
    assert client.get("/api/home", headers={"Host": "box.tailnet.example"}).status_code == 200
    assert client.get("/api/home", headers={"Host": "localhost:8000"}).status_code == 200
    assert client.get("/api/home", headers={"Host": "[::1]:8000"}).status_code == 200
    assert client.get("/api/home", headers={"Host": "tailnet.example.evil.example"}).status_code == 421


def test_host_parsing():
    from mail_to_ledger.app import host_of
    assert host_of("[::1]:8000") == "::1" and host_of("Ledger.Example.com:443") == "ledger.example.com"
    assert host_of("localhost") == "localhost"


def test_payment_flow_and_export(client, env):
    add_rates(env["db"], {"2025-06-12": "1.1000"})
    r = client.post("/api/payments", json={"direction": "out", "paid_on": "2025-06-12", "method": "card",
                                           "currency": "USD", "amount": "218.90",
                                           "lines": [{"category": "challenge_fee", "description": "=HYPERLINK(x)"}],
                                           "counterparty_firm": "quillmark"})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["status"] == "confirmed" and p["eur_used_cents"] == 19900
    csv = client.get("/api/export/2025.csv").content.decode()
    assert "'=HYPERLINK(x)" in csv                       # a formula from an email never runs in Excel
    assert "Quillmark Funded" in csv
    de = client.get("/api/export/2025.csv?variant=de").content
    assert de.startswith(b"\xef\xbb\xbf") and b"199,00" in de
    assert client.get("/api/export/2025/bundle.zip").status_code == 200
    assert "Fees paid" in client.get("/api/export/2025/summary.html").text
    r = client.post(f"/api/payments/{p['id']}/void", json={"reason": "test"})
    assert r.json()["status"] == "void"


def test_receipt_upload_and_download_is_an_attachment(client):
    r = client.post("/api/receipts", files={"file": ("bill.pdf", b"%PDF-1.4 test", "application/pdf")})
    rid = r.json()["id"]
    d = client.get(f"/api/receipts/{rid}")
    assert d.status_code == 200 and "attachment" in d.headers["content-disposition"]
    bad = client.post("/api/receipts", files={"file": ("x.html", b"<script>", "text/html")})
    assert bad.status_code == 400


def test_inbox_flow_through_the_api(client, env):
    from mail_to_ledger import inbox
    db = env["db"]
    inbox.propose(db, source="email", source_ref="api1", kind="purchase", summary="Quillmark 25K",
                  payload={"firm_key": "quillmark", "product_key": "sprint_1step", "size_usd": 25000,
                           "paid_on": "2025-06-12", "amount": "190.35", "currency": "USD", "method": "card",
                           "order_ref": "QF-3300412"})
    home = client.get("/api/home").json()
    assert home["inbox_open"] == 1
    item = client.get("/api/inbox").json()[0]
    r = client.post(f"/api/inbox/{item['id']}/accept", json={"payload": {"note": "checked"}})
    assert r.status_code == 200, r.text
    ch = client.get("/api/chains").json()
    assert ch[0]["firm_name"] == "Quillmark Funded" and ch[0]["state"] == "awaiting_credentials"
    assert client.get("/api/firms").json()["quillmark"]["products"]["sprint_1step"]["name"] == "Sprint 1-Step"


def test_health_lists_secrets_without_values(client, monkeypatch):
    monkeypatch.setenv("M2L_BACKUP_PASSPHRASE", "a-value-that-must-not-show")
    h = client.get("/api/health").json()
    rows = {r["name"]: r for r in h["secrets"]}
    assert rows["backup_passphrase"]["source"] == "env" and rows["backup_passphrase"]["set"] is True
    assert "a-value-that-must-not-show" not in client.get("/api/health").text


def test_ui_calls_only_existing_routes(client):
    """Every /api/... path the page's JavaScript names is a route the app serves."""
    from mail_to_ledger.api import alerts_api, books, core, inbox_api, register
    paths = [r.path for mod in (core, register, books, inbox_api, alerts_api) for r in mod.router.routes]
    routes = [re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", p) + "$") for p in paths if p.startswith("/api/")]
    assert len(routes) > 20
    js = (REPO / "mail_to_ledger" / "static" / "app.js").read_text(encoding="utf-8")
    js += (REPO / "mail_to_ledger" / "static" / "login.js").read_text(encoding="utf-8")
    used = set()
    for m in re.finditer(r"[`'\"](/api/[^`'\"?]*)", js):
        path = re.sub(r"\$\{[^}]+\}", "X", m.group(1)).rstrip("/")
        used.add(path)
    assert used
    missing = sorted(p for p in used if not any(r.match(p) for r in routes))
    assert not missing, missing
