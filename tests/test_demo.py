"""The demo mode: loads the sample mails offline, shifts the dates to now, refuses a real database, shows a banner."""
from __future__ import annotations

import importlib.util
from datetime import date

import pytest
from conftest import REPO
from fastapi.testclient import TestClient

from mail_to_ledger import cli, demo, inbox
from mail_to_ledger import db as DB

TODAY = date(2026, 3, 18)          # a Wednesday


def test_demo_loads_the_samples_shifted_to_this_week():
    info = demo.prepare(today=TODAY)
    assert info["loaded"] and info["mails"] == 29 and info["shift_days"] % 7 == 0
    with DB.session() as db:
        assert demo.is_demo(db)
        dates = sorted(r[0] for r in db.execute("SELECT internal_at FROM email_messages"))
        assert dates[-1] < TODAY.isoformat() and (TODAY - date.fromisoformat(dates[-1])).days <= 7
        newest_rate = db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0]
        assert newest_rate < TODAY.isoformat()
        assert inbox.count_open(db) == 27                      # 29 mails, 2 newsletters skipped
        kinds = {a["kind"] for a in DB.rows(db.execute("SELECT kind FROM alerts WHERE resolved_at IS NULL"))}
        assert "inbox" in kinds and "breach" in kinds


def test_weekdays_stay_weekdays():
    mails = demo.sample_mails()
    days = demo.shift_days(mails, TODAY)
    for raw in mails.values():
        assert demo._mail_date(demo.shifted(raw, days)).weekday() == demo._mail_date(raw).weekday()


def test_a_second_start_reuses_the_demo_database():
    demo.prepare(today=TODAY)
    assert demo.prepare(today=TODAY)["loaded"] is False


def test_demo_refuses_a_real_database():
    DB.migrate()                                               # a real (non-demo) database in the data dir
    with pytest.raises(demo.NotADemoDatabase):
        demo.prepare(today=TODAY)
    with pytest.raises(SystemExit) as e:
        cli.main(["demo", "--load-only"])
    assert "not a demo database" in str(e.value)


def test_demo_cli_loads_offline_and_prints_the_passphrase(monkeypatch, capsys):
    for k in ("M2L_SCHEDULER", "M2L_TELEGRAM_OFF"):
        monkeypatch.delenv(k)
    assert cli.main(["demo", "--load-only"]) == 0
    out = capsys.readouterr().out
    assert "loaded 29 sample mails" in out and demo.PASSPHRASE in out
    import os
    assert os.environ["M2L_DEMO"] == "1" and os.environ["M2L_SCHEDULER"] == "0"
    assert os.environ["M2L_TELEGRAM_OFF"] == "1" and os.environ["M2L_KEYRING"] == "0" and os.environ["M2L_AI"] == "0"
    monkeypatch.delenv("M2L_DEMO")                             # do not leak into other tests


def test_demo_app_banner_login_and_offline_fx(monkeypatch):
    demo.prepare(today=TODAY)
    from mail_to_ledger.app import create_app
    c = TestClient(create_app())
    assert c.get("/api/session").json()["demo"] is True
    assert c.post("/api/login", json={"passphrase": demo.PASSPHRASE}, headers={"X-M2L": "1"}).status_code == 200
    c.headers.update({"X-M2L": "1"})
    assert len(c.get("/api/inbox").json()) == 27
    assert c.get("/api/home").status_code == 200
    r = c.post("/api/fx/refresh")
    assert r.status_code == 409 and "offline" in r.json()["detail"]
    assert 'id="demo-banner"' in c.get("/").text


def test_a_real_database_shows_no_banner(env):
    from mail_to_ledger.app import create_app
    assert TestClient(create_app()).get("/api/session").json()["demo"] is False


def test_sample_rates_match_their_generator():
    spec = importlib.util.spec_from_file_location("build_mail_fixtures", REPO / "scripts" / "build_mail_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert (REPO / "mail_to_ledger" / "samples" / "ecb_rates_sample.csv").read_bytes() == mod.build_rates()
    rates = demo.sample_rates()
    assert len(rates) > 100 and all(1.0 < float(v) < 1.2 for v in rates.values())
