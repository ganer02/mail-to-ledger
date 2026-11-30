"""The books: amounts, ECB conversion, lines that sum, the inbox flow from a purchase to a payout."""
from __future__ import annotations

import io
import zipfile

import pytest
from conftest import add_rates

from mail_to_ledger import db as DB
from mail_to_ledger import inbox
from mail_to_ledger.books import fx, ledger
from mail_to_ledger.money import allocate, dec, to_cents, usd_to_eur_cents
from mail_to_ledger.register import chains


def test_amount_formats():
    assert to_cents("$1,234.56") == 123456
    assert to_cents("218,90 €") == 21890
    assert to_cents("1.234,56") == 123456
    assert to_cents("1,234") == 123400
    assert to_cents("USD 218.90") == 21890
    assert to_cents("-12,5") == -1250
    assert dec("845") == 845


def test_allocate_sums_exactly():
    for total, w in ((1000, [1, 1, 1]), (95370, [82365, 13005]), (1140, [1200, -60]), (-7, [3, 4])):
        parts = allocate(total, w)
        assert sum(parts) == total


def test_ecb_conversion_and_weekend_fallback(env):
    db = env["db"]
    add_rates(db, {"2025-06-13": "1.1000", "2025-06-16": "1.0800"})
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="out", paid_on="2025-06-15", method="card", currency="USD",
                                    amount="218.90", lines=[{"category": "challenge_fee"}], status="confirmed")
    p = ledger.payment(db, pid)
    assert p["fx_rate_date"] == "2025-06-13"             # Sunday -> Friday's rate
    assert p["eur_cents_ecb"] == usd_to_eur_cents(21890, "1.1000") == 19900
    assert p["lines"][0]["usd_cents"] == 21890


def test_today_is_pending_until_published(env):
    db = env["db"]
    add_rates(db, {"2025-06-16": "1.0800"})
    # the last fetch ran on the 17th at 10:00 Berlin: the 17th's rate was not out yet
    DB.put_setting(db, "fx_last_fetch_at", "2025-06-17T08:00:00+00:00")
    assert fx.rate_for(db, "2025-06-17") is None
    DB.put_setting(db, "fx_last_fetch_at", "2025-06-17T15:00:00+00:00")     # 17:00 Berlin, and still nothing
    assert fx.rate_for(db, "2025-06-17") == ("1.0800", "2025-06-16")         # a holiday: the earlier rate is final


def test_eur_payment_keeps_its_amount(env):
    db = env["db"]
    add_rates(db, {"2025-06-12": "1.1600"})
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="out", paid_on="2025-06-12", method="card", currency="EUR",
                                    amount="375.00", lines=[{"category": "challenge_fee"}], status="confirmed")
    p = ledger.payment(db, pid)
    assert p["eur_used_cents"] == 37500 and p["usd_cents"] == 43500


def test_actual_eur_overrides_ecb(env):
    db = env["db"]
    add_rates(db, {"2025-06-12": "1.1000"})
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="out", paid_on="2025-06-12", method="card", currency="USD",
                                    amount="218.90", lines=[{"category": "challenge_fee"}], status="confirmed")
        ledger.edit(db, pid, {"eur_actual": "201.37"})
    assert ledger.payment(db, pid)["eur_used_cents"] == 20137


def test_lines_must_sum(env):
    db = env["db"]
    with pytest.raises(ledger.LedgerError):
        with DB.tx(db):
            ledger.create_payment(db, direction="in", paid_on="2025-06-12", method="bank", currency="USD",
                                  amount="1140", lines=[{"category": "payout", "amount": "1200"}])
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="in", paid_on="2025-06-12", method="bank", currency="USD",
                                    amount="1140", lines=[{"category": "payout", "amount": "1200"},
                                                          {"category": "payout_fee", "amount": "-60"}])
    assert [l["usd_cents"] for l in ledger.payment(db, pid)["lines"]] == [120000, -6000]


def test_amount_cannot_be_edited_only_voided(env):
    db = env["db"]
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="out", paid_on="2025-06-12", method="card", currency="USD",
                                    amount="10", lines=[{"category": "other_fee"}])
        with pytest.raises(ledger.LedgerError):
            ledger.edit(db, pid, {"amount_orig": "11"})
        ledger.void(db, pid, "typed twice")
    assert ledger.payment(db, pid)["status"] == "void"


def test_crypto_payment_and_seed_phrase_guard(env):
    db = env["db"]
    add_rates(db, {"2025-06-12": "1.1000"})
    with DB.tx(db):
        pid = ledger.create_payment(db, direction="in", paid_on="2025-06-12", method="crypto", currency="USDT",
                                    amount="845.25", lines=[{"category": "payout"}], status="confirmed",
                                    crypto={"network": "TRC20", "wallet_address": "TExampleAddr", "tx_hash": "def"})
    p = ledger.payment(db, pid)
    assert p["usd_cents"] == 84525 and p["crypto"]["coin_usd_rate"] == "1"
    with pytest.raises(ledger.LedgerError):
        with DB.tx(db):
            ledger.create_payment(db, direction="in", paid_on="2025-06-12", method="crypto", currency="BTC",
                                  amount="0.01", lines=[{"category": "payout"}])            # no BTC rate given
    with pytest.raises(ledger.LedgerError):
        with DB.tx(db):
            ledger.create_payment(db, direction="in", paid_on="2025-06-12", method="crypto", currency="USDT",
                                  amount="1", lines=[{"category": "payout"}],
                                  crypto={"wallet_address": " ".join(["abandon"] * 12)})


def test_purchase_to_payout_chain(env):
    db = env["db"]
    add_rates(db, {"2025-03-11": "1.0900", "2025-04-07": "1.1200"})
    pid = inbox.propose(db, source="email", source_ref="m1", kind="purchase", summary="Quillmark 50K",
                        payload={"firm_key": "quillmark", "product_key": "sprint_1step", "size_usd": 50000,
                                 "paid_on": "2025-03-11", "amount": "317.90", "addon_amount": "43.35",
                                 "currency": "USD", "method": "card", "order_ref": "QF-2048117"})
    res = inbox.accept(db, pid)
    acc = DB.one(db.execute("SELECT * FROM accounts WHERE purchase_id=?", (res["id"],)))
    assert acc["state"] == "awaiting_credentials"
    cred = inbox.propose(db, source="email", source_ref="m2", kind="account_new", summary="credentials",
                         payload={"firm_key": "quillmark", "login": "71300428", "server": "Quillmark-Live",
                                  "size_usd": 50000})
    inbox.accept(db, cred)
    acc = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (acc["id"],)))
    assert acc["login"] == "71300428" and acc["state"] == "active"
    with DB.tx(db):
        funded = chains.create_account(db, firm_key="quillmark", login="71300935", phase="funded",
                                       parent_account_id=acc["id"], size_usd=50000)
    pay = inbox.propose(db, source="email", source_ref="m3", kind="payment_in", summary="payout",
                        payload={"firm_key": "quillmark", "paid_on": "2025-04-07", "amount": "1420.80",
                                 "gross": "1480.00", "fee": "59.20", "currency": "USD", "method": "wallet",
                                 "account_id": funded})
    inbox.accept(db, pay)
    ch = [c for c in chains.chains(db) if c["chain_id"] == acc["id"]][0]
    assert ch["fees_usd_cents"] == 31790
    assert ch["payouts_usd_cents"] == 142080
    assert ch["state"] == "active" and ch["phase"] == "funded"
    yt = ledger.year_totals(db, 2025)
    assert yt["by_category"]["challenge_fee"]["usd_cents"] == 27455
    assert yt["by_category"]["reset_addon"]["usd_cents"] == 4335
    assert yt["fees_eur_cents"] == usd_to_eur_cents(31790, "1.0900")


def test_batch_accept_reports_each(env):
    db = env["db"]
    a = inbox.propose(db, source="email", source_ref="x1", kind="payment_out", summary="fee",
                      payload={"paid_on": "2025-06-02", "amount": "5", "method": "card", "currency": "USD"})
    b = inbox.propose(db, source="email", source_ref="x2", kind="unknown_mail", summary="?", payload={})
    res = inbox.accept_many(db, [a, b])
    assert res[0]["ok"] and not res[1]["ok"]
    assert inbox.count_open(db) == 1


def test_ecb_parsers():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("eurofxref-hist.csv", "Date,USD,JPY,\n2025-06-17,1.1491,166.2,\n2025-06-16,N/A,165.0,\n")
    assert fx.parse_hist_zip(buf.getvalue()) == {"2025-06-17": "1.1491"}
    xml = (b"<?xml version='1.0'?><gesmes:Envelope><Cube><Cube time='2025-06-17'><Cube currency='USD' rate='1.1491'/>"
           b"<Cube currency='JPY' rate='166.2'/></Cube><Cube time='2025-06-16'><Cube currency='USD' rate='1.1574'/>"
           b"</Cube></Cube></gesmes:Envelope>")
    assert fx.parse_xml(xml) == {"2025-06-17": "1.1491", "2025-06-16": "1.1574"}


def test_stablecoin_payout_through_a_payout_service(env):
    """Rule 1: a stablecoin payout through a payout service is method 'wallet' and keeps its coin leg; a coin
    amount by card or bank is still refused."""
    from mail_to_ledger.books import export
    db = env["db"]
    add_rates(db, {"2025-05-22": "1.1300"})
    pid = inbox.propose(db, source="email", source_ref="bp1", kind="payment_in", summary="payout",
                        payload={"firm_key": "quillmark", "paid_on": "2025-05-22", "amount": "2318.75",
                                 "currency": "USDC", "method": "wallet", "reference": "BP-PAY-903317"})
    res = inbox.accept(db, pid)
    p = ledger.payment(db, res["id"])
    assert p["method"] == "wallet" and p["usd_cents"] == 231875 and p["crypto"]["coin"] == "USDC"
    assert [r["coin"] for r in export.crypto_rows(db, 2025)] == ["USDC"]
    for method in ("card", "bank"):
        with pytest.raises(ledger.LedgerError):
            with DB.tx(db):
                ledger.create_payment(db, direction="in", paid_on="2025-05-22", method=method, currency="USDT",
                                      amount="10", lines=[{"category": "payout"}])
