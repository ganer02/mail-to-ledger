"""Gmail: the client is label-bound and read-only; the parser reads the invented fixtures; passwords never reach the
database, receipts or logs."""
from __future__ import annotations

import base64
import email
import importlib.util
from email.message import EmailMessage
from pathlib import Path

import pytest

from mail_to_ledger import db as DB
from mail_to_ledger import inbox
from mail_to_ledger.mail import gmail, heuristics, ingest, parse, parsers

PLANTED = "Zk4!planted-PW"
REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "mail_to_ledger" / "samples" / "mail"
PLANTED_FIXTURE = "Qm#Fixture-Pw"                    # the prefix of every password planted in the fixtures


def eml(frm, subject, body, html=None, attach=None, date="Mon, 07 Apr 2025 10:00:00 +0200") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = frm, "trader@example.com", subject, date
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    if attach:
        m.add_attachment(attach, maintype="application", subtype="pdf", filename="invoice.pdf")
    return m.as_bytes()


class FakeGmail:
    """A fake transport: records every URL; one label 'Ledger' (id L1)."""
    def __init__(self, msgs: dict[str, bytes], labelled=None):
        self.msgs, self.calls = msgs, []
        self.labelled = set(msgs) if labelled is None else set(labelled)

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        path = url.removeprefix(gmail.BASE)
        if path == "/labels":
            return {"labels": [{"id": "INBOX", "name": "INBOX"}, {"id": "L1", "name": "Ledger"}]}
        if path == "/profile":
            return {"historyId": "100"}
        if path == "/messages":
            assert params["labelIds"] == "L1"
            return {"messages": [{"id": i} for i in self.msgs]}
        if path == "/history":
            assert params["labelId"] == "L1"
            return {"historyId": "101"}
        mid = path.split("/")[-1]
        raw = base64.urlsafe_b64encode(self.msgs[mid]).decode().rstrip("=")
        return {"id": mid, "threadId": "t" + mid, "internalDate": "1744012800000", "historyId": "99",
                "labelIds": ["INBOX"] + (["L1"] if mid in self.labelled else []), "raw": raw}


def _secret_nowhere(secret: str, caplog=None, capsys=None) -> None:
    """The secret is in no database byte (main file, WAL, journal), no receipt, no log record, no console line."""
    from mail_to_ledger import paths
    blob = paths.db_path().read_bytes()
    for side in ("ledger.sqlite-wal", "ledger.sqlite-journal"):
        if paths.db_path().with_name(side).exists():
            blob += paths.db_path().with_name(side).read_bytes()
    assert blob and secret.encode() not in blob
    for f in paths.receipts_dir().rglob("*") if paths.receipts_dir().exists() else []:
        if f.is_file():
            assert secret.encode() not in f.read_bytes(), f
    if caplog is not None:
        assert secret not in caplog.text
    if capsys is not None:
        out, err = capsys.readouterr()
        assert secret not in out and secret not in err


# ── the generic engine, on mails built inline ─────────────────────────────────────────────────────────────────────

def test_redaction_catches_passwords():
    txt = (f"Login: 71300428\nPassword: {PLANTED}\nInvestor password: abc123\nServer: Quillmark-Live\n"
           f"Master\n{PLANTED}\n")
    red, found = parse.redact(txt)
    assert found and PLANTED not in red and "abc123" not in red
    assert "71300428" in red and "Quillmark-Live" in red


def test_password_after_is_colon_is_redacted():
    """"Your password is: X": the colon after 'is' must not be taken as the value."""
    red, found = parse.redact(f"Your password is: {PLANTED}\nYour investor password is {PLANTED}")
    assert found and PLANTED not in red
    red, found = parse.redact("You pay nothing unless you pass.\nThe master account is ready.")
    assert not found                                   # plain English 'pass' / 'master' is no key


def test_empty_value_cell_is_redacted_in_turn():
    """An empty value cell: the next key is not taken as the value, and its own value is still redacted."""
    red, hit = parse.redact(f"Password:\nInvestor Password:\n{PLANTED}\nServer:\nQuillmark-Live")
    assert hit and PLANTED not in red and "Quillmark-Live" in red


def test_credentials_mail_stores_no_password(env, caplog, capsys):
    caplog.set_level("DEBUG")
    db = env["db"]
    raw = eml("support@quillmark.example", "Your login details",
              f"Congratulations!\nLogin: 71300428\nPassword: {PLANTED}\nServer: Quillmark-Live\n")
    res = ingest.sync(db, transport=FakeGmail({"m1": raw}))
    assert res["status"] == "ok"
    items = inbox.open_items(db)
    assert items[0]["kind"] == "account_new" and items[0]["payload"]["login"] == "71300428"
    db.close()
    _secret_nowhere(PLANTED, caplog, capsys)


def test_client_is_label_bound_and_get_only(env):
    db = env["db"]
    raw = eml("billing@quillmark.example", "Order receipt #QF-3300901", "Thank you for your purchase.\nTotal: $218.90")
    fake = FakeGmail({"m1": raw, "m2": raw}, labelled={"m1"})        # m2 lost its label: must be dropped
    ingest.sync(db, transport=fake)
    assert {c[0].removeprefix(gmail.BASE).split("/")[1] for c in fake.calls} <= {"labels", "profile", "messages",
                                                                                "history"}
    assert db.execute("SELECT COUNT(*) FROM email_messages").fetchone()[0] == 1
    g = gmail.LabelBoundGmail(fake, "Ledger")
    with pytest.raises(PermissionError):
        g._get("/messages/m1/modify")
    with pytest.raises(PermissionError):
        g._get("/drafts")
    assert not any(hasattr(g, n) for n in ("send", "modify", "trash", "delete", "insert"))


def test_purchase_mail_makes_a_purchase_proposal_with_receipts(env):
    db = env["db"]
    raw = eml("billing@quillmark.example", "Order receipt #QF-3300902",
              "Thank you for your purchase of the Sprint 1-Step 25K challenge.\nSubtotal $190.35\n"
              "Add-on: 100% profit split $28.55\nTotal: $218.90\nPaid with Visa ending 0000",
              attach=b"%PDF-1.4 receipt")
    ingest.sync(db, transport=FakeGmail({"m1": raw}))
    it = inbox.open_items(db)[0]
    pl = it["payload"]
    assert it["kind"] == "purchase" and pl["amount"] == "218.90" and pl["firm_key"] == "quillmark"
    assert pl["product_key"] == "sprint_1step" and pl["size_usd"] == 25000.0 and pl["method"] == "card"
    assert pl["addon_amount"] == "28.55"
    kinds = {r["kind"] for r in DB.rows(db.execute("SELECT kind FROM receipts"))}
    assert kinds == {"pdf_attachment", "text_pdf", "eml"}


def test_backfill_resumes_and_skips_known(env):
    db = env["db"]
    msgs = {f"m{i}": eml("billing@quillmark.example", f"Order receipt #QF-33010{i}", f"Total: ${200 + i}.00")
            for i in range(5)}
    fake = FakeGmail(msgs)
    ingest.sync(db, transport=fake, max_messages=2)
    ingest.sync(db, transport=fake)
    assert db.execute("SELECT COUNT(*) FROM email_messages").fetchone()[0] == 5
    assert DB.one(db.execute("SELECT backfill_done_at FROM email_sync"))["backfill_done_at"]
    ingest.sync(db, transport=fake)                          # now history mode: nothing new
    assert len(inbox.open_items(db)) == 5


@pytest.mark.parametrize("text,amount,cur", [
    ("Total: $1,234.56", "1234.56", "USD"), ("Betrag 218,90 €", "218.90", "EUR"),
    ("Payout 845.25 USDT sent", "845.25", "USDT"), ("You received USD 618.40", "618.40", "USD"),
])
def test_amount_formats(text, amount, cur):
    a = heuristics.amounts(text)[0]
    assert a["amount"] == amount and a["currency"] == cur


def _ex(frm, subj, body):
    m = parse.parse(eml(frm, subj, body))
    return parsers.refine(m, heuristics.extract(m))


def test_kinds_and_products():
    assert _ex("billing@quillmark.example", "Invoice", "Classic 2-Step 100K\nTotal $549.00")[
        "product_key"] == "classic_2step"
    assert _ex("billing@quillmark.example", "Your order", "Sprint 1-Step 25K order. Total $190.35")[
        "product_key"] == "sprint_1step"
    assert _ex("noreply@quillmark.example", "Payout approved", "Your reward of $1,420.80 has been paid")[
        "kind"] == "payout"
    assert _ex("noreply@quillmark.example", "Account breached", "Your account 71300611 violated the daily loss")[
        "kind"] == "breached"


def test_payout_mail_with_gross_fee_and_net():
    """A payout mail that states all three: what arrived is the amount; the method comes from the named service."""
    ex = _ex("noreply@quillmark.example", "Your payout has been approved",
             "Payout amount: $2,150.00\nProcessing fee (4%): $86.00\nAmount sent: $2,064.00\nMethod: Brindlepay")
    assert (ex["kind"], ex["amount"], ex["gross"], ex["fee"], ex["method"]) == \
        ("payout", "2064.00", "2150.00", "86.00", "wallet")


@pytest.mark.parametrize("frm,body,method", [
    ("no-reply@bankpay.example", "You've received a payment from Quillmark Funded.\nAmount received: $500.00", "bank"),
    ("noreply@quillmark.example", "Your payout of $500.00 has been approved. Method: Bankpay", "bank"),
    ("receipts@oddpay.example", "Receipt #9001-0001\nAmount paid\n$12.00", "other"),
])
def test_processor_method_comes_from_config(monkeypatch, frm, body, method):
    from mail_to_ledger import config as CFG
    procs = [{"domain": "bankpay.example", "names": ["bankpay"], "kind": "payout", "method": "bank"},
             {"domain": "oddpay.example", "names": ["oddpay"], "kind": "card", "method": "voucher"}]
    monkeypatch.setattr(CFG, "processors", lambda: procs)
    subj = "Your receipt" if "oddpay" in frm else "You've received a payment"
    assert _ex(frm, subj, body)["method"] == method


def test_infer_firm_short_token(monkeypatch):
    from mail_to_ledger import config as CFG
    monkeypatch.setattr(CFG, "firms", lambda: {"qx": {"match": ["q1"]}})
    assert CFG.infer_firm("an order at Q1 today") == "qx"
    assert CFG.infer_firm("an order at aq1x today") is None


# ── the invented sample mails (mail_to_ledger/samples/mail, written by scripts/build_mail_fixtures.py) ────────────

EXPECT = {
    # a 3-account order: the size, the discount line and the add-on are not the price
    "quillmark_purchase_1": dict(kind="purchase", firm_key="quillmark", product_key="sprint_1step", size_usd=50000.0,
                                 amount="953.70", currency="USD", method="card", order_ref="QF-2048117",
                                 addon_amount="130.05", quantity=3),
    # a free evaluation: total $0.00; the coupon line is no amount, "unless you pass." no password
    "quillmark_purchase_2": dict(kind="purchase", firm_key="quillmark", product_key="sprint_1step", size_usd=10000.0,
                                 amount="0.00", currency="USD", order_ref="QF-2051733"),
    "quillmark_purchase_3": dict(kind="purchase", firm_key="quillmark", product_key="classic_2step",
                                 size_usd=200000.0, amount="944.10", currency="USDT", method="crypto",
                                 order_ref="QF-INV-660214"),
    # an order confirmation without a price (the invoice is in the client area); the size is not a price
    "quillmark_purchase_de_1": dict(kind="purchase", firm_key="quillmark", product_key="classic_2step",
                                    size_usd=50000.0, amount=None, currency=None, method=None,
                                    order_ref="QC-5530871", logins=[], payment_pending=True),
    # no password; the login only in a (quoted-printable, soft-broken) link; the plain part is half-converted HTML
    "quillmark_credentials_de_1": dict(kind="credentials", firm_key="quillmark", product_key="classic_2step",
                                       phase="evaluation", logins=["880514273"], server=None,
                                       order_ref="QC-5530871", amount=None),
    "quillmark_trial_de_1": dict(kind="trial", firm_key="quillmark", product_key=None, size_usd=5000.0,
                                 logins=["990377120"], server="Quillmark-Demo"),
    # key and value in separate rows, then "Your password is: X" under a "Password" title; the intro's "funded
    # account" does not make it a funded login, the subject decides
    "quillmark_credentials_1": dict(kind="credentials", firm_key="quillmark", logins=["71300428"],
                                    server="Quillmark-Live", phase="evaluation"),
    "quillmark_credentials_2": dict(kind="credentials", firm_key="quillmark", logins=["71300935"],
                                    server="Quillmark-Live", phase="funded"),
    # the web dashboard's login (an e-mail address and a password), not a trading account
    "quillmark_dashboard_1": dict(kind="notice", firm_key="quillmark", logins=[]),
    "quillmark_review_1": dict(kind="target_reached", firm_key="quillmark", logins=[]),
    "quillmark_passed_1": dict(kind="passed", firm_key="quillmark", logins=[]),
    "quillmark_breached_1": dict(kind="breached", firm_key="quillmark", logins=["71300611"]),
    "quillmark_inactivity_1": dict(kind="inactivity", firm_key="quillmark", logins=["71300428"], days_left=6),
    # "innerhalb von 30 ... Tagen" is the rule, "innerhalb der nächsten 3 Tage" the deadline
    "quillmark_inactivity_de_1": dict(kind="inactivity", firm_key="quillmark", logins=["880514273"], days_left=3,
                                      amount=None),
    # the request carries the gross and the account; the approval is net of the firm's 4 % fee
    "quillmark_payoutrequest_1": dict(kind="payout_request", firm_key="quillmark", amount="1480.00", currency="USD",
                                      logins=["71300935"]),
    "quillmark_payout_1": dict(kind="payout", firm_key="quillmark", amount="1420.80", currency="USD",
                               method="wallet"),
    # talks about the investor password: a support reply, not a credentials mail
    "quillmark_support_1": dict(kind="support", firm_key="quillmark", amount=None),
    "quillmark_support_2": dict(kind="support", firm_key="quillmark"),
    "quillmark_marketing_1": dict(kind="marketing", firm_key="quillmark"),
    # a discount code and "bis zu 200.000 $": no card
    "quillmark_marketing_de_1": dict(kind="marketing", firm_key="quillmark", amount=None, order_ref=None, logins=[]),
    # a card checkout's receipt for some other shop: "Amount paid" over "Charged", and the EUR charged
    "paylantern_receipt_1": dict(kind="purchase", firm_key=None, amount="47.00", currency="USD", method="card",
                                 order_ref="4471-9036", eur_actual="45.12"),
    "paylantern_receipt_de_1": dict(kind="purchase", firm_key=None, amount="58.49", currency="EUR", method="card",
                                    order_ref="5528-1047", eur_actual=None),
    "paylantern_refund_de_1": dict(kind="refund", firm_key=None, amount="23.75", currency="EUR",
                                   order_ref="60417382"),
    # the payout service's invitation names the firm in its text
    "brindlepay_invite_1": dict(kind="notice", firm_key="quillmark"),
    # a stablecoin payout through the payout service stays 'wallet'
    "brindlepay_payout_1": dict(kind="payout", firm_key="quillmark", amount="2318.75", currency="USDC",
                                method="wallet", order_ref="BP-PAY-903317"),
    # ── what the rules cannot place: the AI tiers' cases (tests/test_ai.py) ──
    # a purchase in new wording ("we took ... from your card", "booked"): no kind word the rules know
    "quillmark_newwording_purchase_1": dict(kind="unknown", firm_key="quillmark", amount="219.00", currency="EUR",
                                            order_ref="QF-2087731"),
    "quillmark_newwording_payout_1": dict(kind="unknown", firm_key="quillmark", amount="812.40", currency="USD",
                                          logins=["71300935"]),
    # instructions addressed to an AI, from an unknown sender
    "unknown_injection_1": dict(kind="unknown", firm_key=None),
    # a refund whose amount is written in words only
    "quillmark_amount_in_words_1": dict(kind="refund", firm_key="quillmark", amount=None),
}
SKIPPED = ("quillmark_marketing",)
CREDENTIALS = ("quillmark_credentials_1", "quillmark_credentials_2", "quillmark_dashboard_1", "quillmark_support_1")


def fixture(name: str) -> tuple[dict, dict]:
    m = parse.parse((FIXTURES / f"{name}.eml").read_bytes())
    return m, parsers.refine(m, heuristics.extract(m))


def test_every_fixture_has_an_expectation_and_is_marked_invented():
    names = {p.stem for p in FIXTURES.glob("*.eml")}
    assert len(names) >= 20 and names == set(EXPECT)
    for p in FIXTURES.glob("*.eml"):
        assert email.message_from_bytes(p.read_bytes())["X-Fixture"] == "invented", p.name


def test_fixtures_match_their_generator(tmp_path):
    """The committed fixtures are exactly what scripts/build_mail_fixtures.py writes."""
    spec = importlib.util.spec_from_file_location("build_mail_fixtures", REPO / "scripts" / "build_mail_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    built = mod.build()
    assert set(built) == {p.name for p in FIXTURES.glob("*.eml")}
    for name, data in built.items():
        assert (FIXTURES / name).read_bytes() == data, name


@pytest.mark.parametrize("name", sorted(EXPECT))
def test_mail_fixture(name):
    m, ex = fixture(name)
    got = {k: ex.get(k) for k in EXPECT[name]}
    assert got == EXPECT[name]
    assert ex["parser"] == (ex["firm_key"] or "heuristics")
    assert "<td" not in m["text"] and "-webkit-text-size-adjust" not in m["text"]   # HTML source never reaches text
    assert PLANTED_FIXTURE not in m["text"] and PLANTED_FIXTURE not in m["subject"]  # every password redacted


def test_support_reply_about_passwords_is_not_credentials():
    m, ex = fixture("quillmark_support_1")
    assert m["password_like"]                    # "investor password" was seen and the next word redacted ...
    assert ex["kind"] == "support"               # ... but a reply in a support thread is never a credentials card


def test_fixtures_through_the_inbox(env):
    """Each fixture as Gmail would deliver it: the cards it makes, and the chains order -> credentials."""
    db = env["db"]
    names = sorted(EXPECT)
    ingest.sync(db, transport=FakeGmail({n: (FIXTURES / f"{n}.eml").read_bytes() for n in names}))
    status = {r["gmail_id"]: r["status"] for r in DB.rows(db.execute("SELECT gmail_id, status FROM email_messages"))}
    assert status == {n: "skipped" if n.startswith(SKIPPED) else "proposed" for n in names}
    cards = {p["source_ref"]: p for p in inbox.open_items(db)}
    assert set(cards) == {n for n in names if not n.startswith(SKIPPED)}
    # the approval is read before the request (sorted names): the request gives the approval its gross, fee, login
    po = cards["quillmark_payout_1"]["payload"]
    assert cards["quillmark_payout_1"]["kind"] == "payment_in" and po["method"] == "wallet"
    assert (po["amount"], po["gross"], po["fee"], po["logins"]) == ("1420.80", "1480.00", "59.20", ["71300935"])
    assert f"card #{cards['quillmark_payout_1']['id']}" in cards["quillmark_payoutrequest_1"]["summary"]
    assert cards["brindlepay_payout_1"]["kind"] == "payment_in"
    assert cards["quillmark_purchase_1"]["kind"] == "purchase" and "x3" in cards["quillmark_purchase_1"]["summary"]
    for n in ("quillmark_purchase_2", "quillmark_purchase_3"):
        assert cards[n]["kind"] == "purchase", n
    for n in ("quillmark_credentials_1", "quillmark_credentials_2", "quillmark_credentials_de_1"):
        assert cards[n]["kind"] == "account_new", n
    for n, event in (("quillmark_review_1", "target_reached"), ("quillmark_passed_1", "passed"),
                     ("quillmark_breached_1", "breached")):
        assert cards[n]["kind"] == "lifecycle" and cards[n]["payload"]["event"] == event, n
    assert cards["quillmark_credentials_2"]["payload"]["phase"] == "funded"
    for n in ("quillmark_trial_de_1", "quillmark_dashboard_1", "quillmark_inactivity_1", "quillmark_inactivity_de_1",
              "quillmark_payoutrequest_1", "quillmark_support_1", "quillmark_support_2", "paylantern_receipt_1",
              "paylantern_receipt_de_1", "paylantern_refund_de_1", "brindlepay_invite_1"):
        assert cards[n]["kind"] == "unknown_mail" and "what is this" not in cards[n]["summary"], n
    assert "trade within 3 days" in cards["quillmark_inactivity_de_1"]["summary"]
    # a mail that addresses an AI goes to a human, even with the AI tiers off; the others wait as unknown mail
    inj = cards["unknown_injection_1"]
    assert inj["kind"] == "unknown_mail" and inj["summary"].startswith("Needs review:")
    assert inj["payload"]["ai"]["decided_by"] == "review"
    for n in ("quillmark_newwording_purchase_1", "quillmark_newwording_payout_1", "quillmark_amount_in_words_1"):
        assert cards[n]["kind"] == "unknown_mail" and "ai" not in cards[n]["payload"], n
    assert "paylantern.example receipt that names no firm (47.00 USD)" in cards["paylantern_receipt_1"]["summary"]
    pur = cards["quillmark_purchase_de_1"]
    assert pur["kind"] == "purchase" and pur["payload"]["amount"] is None and pur["payload"]["amount_missing"]
    assert pur["payload"]["currency"] == "EUR" and pur["payload"]["order_ref"] == "QC-5530871"
    assert "amount not in the mail" in pur["summary"]
    cred = cards["quillmark_credentials_de_1"]
    assert cred["payload"]["login"] == "880514273"
    # the operator fills in the amount from the client area and accepts; then the credentials fill that account
    pid = inbox.accept(db, pur["id"], edited={"amount": "389.00", "currency": "EUR"})["id"]
    inbox.accept(db, cred["id"])
    acc = DB.rows(db.execute("SELECT login, state, size_usd FROM accounts WHERE purchase_id=?", (pid,)))
    assert acc == [{"login": "880514273", "state": "active", "size_usd": 50000.0}]
    # one order of three accounts makes three waiting accounts; the phase-1 login fills one of them
    pid = inbox.accept(db, cards["quillmark_purchase_1"]["id"])["id"]
    inbox.accept(db, cards["quillmark_credentials_1"]["id"])
    acc = DB.rows(db.execute("SELECT login, state FROM accounts WHERE purchase_id=? ORDER BY id", (pid,)))
    assert acc == [{"login": "71300428", "state": "active"}] + [{"login": None, "state": "awaiting_credentials"}] * 2
    pay = DB.one(db.execute("SELECT amount_orig, currency FROM payments WHERE reference='QF-2048117'"))
    assert (pay["amount_orig"], pay["currency"]) == ("953.70", "USD")


def test_fixture_credentials_store_no_password(env, caplog, capsys):
    caplog.set_level("DEBUG")
    db = env["db"]
    raws = {n: (FIXTURES / f"{n}.eml").read_bytes() for n in CREDENTIALS}
    assert all(PLANTED_FIXTURE.encode() in r for r in raws.values())      # the planted passwords are really there
    ingest.sync(db, transport=FakeGmail(raws))
    cards = {p["source_ref"]: p for p in inbox.open_items(db)}
    assert cards["quillmark_credentials_1"]["payload"]["login"] == "71300428"
    db.close()
    for suffix in ("1a", "2b", "3c", "4d", "5e", "6f"):
        _secret_nowhere(PLANTED_FIXTURE + suffix, caplog, capsys)


def test_firm_and_processor_mail_for_the_same_money_make_one_card(env):
    """The request -> approval pair, then the payout service's 'you received' for the same money: one payout card.
    Two identical orders the same day are two purchases, and a card checkout's receipt naming the firm pairs with
    one of them."""
    db = env["db"]
    brindle = eml("no-reply@notify.brindlepay.example", "You've received a payment",
                  "You've received a payment from Quillmark Funded.\nAmount received: 1,420.80 USDC\n"
                  "Reference: BP-PAY-1")
    lantern = eml("receipts+acct_fixture@paylantern.example", "Your Quillmark Funded receipt [#8842-1067]",
                  "Receipt from Quillmark Funded Receipt #8842-1067\nAmount paid\n$953.70\nPayment method\nVisa",
                  date="Wed, 12 Mar 2025 02:00:00 +0000")
    order = (FIXTURES / "quillmark_purchase_1.eml").read_bytes()
    assert order.count(b"QF-2048117") == 1
    msgs = {"request": (FIXTURES / "quillmark_payoutrequest_1.eml").read_bytes(),
            "payout": (FIXTURES / "quillmark_payout_1.eml").read_bytes(), "brindle": brindle,
            "order1": order, "order2": order.replace(b"QF-2048117", b"QF-2048199"), "lantern": lantern}
    ingest.sync(db, transport=FakeGmail(msgs))
    cards = {p["source_ref"]: p for p in inbox.open_items(db)}
    po = cards["payout"]["payload"]
    assert cards["payout"]["kind"] == "payment_in" and po["request_card"] == cards["request"]["id"]
    assert (po["gross"], po["fee"], po["logins"]) == ("1480.00", "59.20", ["71300935"])
    assert cards["brindle"]["kind"] == "unknown_mail" and f"card #{cards['payout']['id']}" in cards["brindle"]["summary"]
    assert po["reference"] == "BP-PAY-1"                                       # merged from the service's mail
    assert cards["order1"]["kind"] == cards["order2"]["kind"] == "purchase"   # two orders, two cards
    assert cards["lantern"]["kind"] == "unknown_mail" and f"card #{cards['order1']['id']}" in cards["lantern"]["summary"]
    assert cards["order1"]["payload"]["paired_with"] and not cards["order2"]["payload"].get("paired_with")
    # accepting the payout books what arrived, with the gross and the firm's fee as its lines
    inbox.accept(db, cards["payout"]["id"])
    pay = DB.one(db.execute("SELECT id, amount_orig, method FROM payments WHERE direction='in'"))
    assert pay["method"] == "wallet" and pay["amount_orig"] == "1420.80"
    lines = DB.rows(db.execute("SELECT category, amount_cents FROM payment_lines WHERE payment_id=? ORDER BY id",
                               (pay["id"],)))
    assert lines == [{"category": "payout", "amount_cents": 148000}, {"category": "payout_fee", "amount_cents": -5920}]
