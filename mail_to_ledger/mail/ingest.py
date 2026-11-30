"""Gmail -> inbox. The backfill of the whole label (resumable), then every 10 minutes the label's history.

For each new message: parse and redact, classify, keep the metadata (never the body), keep the receipt (the PDF
attachments as they came; a text PDF of the redacted mail; the original .eml only when no password-like text was
found), and make ONE inbox proposal prefilled from it. Nothing is booked here.

The label is `M2L_GMAIL_LABEL` (default "Ledger"): create it in Gmail and let a filter put the firms' mail there.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date
from typing import Callable, Optional

from .. import config as CFG
from .. import db as DB
from .. import inbox
from ..books import receipts
from ..money import dec
from ..register import chains
from . import gmail, heuristics, parse, parsers

log = logging.getLogger("mail_to_ledger.mail")
LABEL = os.environ.get("M2L_GMAIL_LABEL") or "Ledger"
RECEIPT_KINDS = ("purchase", "payout", "refund")


def _sync_row(db) -> dict:
    r = DB.one(db.execute("SELECT * FROM email_sync WHERE id=1"))
    if r is None:
        with DB.tx(db):
            db.execute("INSERT INTO email_sync(id, label_name) VALUES (1, ?)", (LABEL,))
        r = DB.one(db.execute("SELECT * FROM email_sync WHERE id=1"))
    return r


def _set(db, **kw) -> None:
    with DB.tx(db):
        db.execute(f"UPDATE email_sync SET {', '.join(f'{k}=?' for k in kw)} WHERE id=1", tuple(kw.values()))


def client(transport: Optional[Callable] = None, label: Optional[str] = None) -> Optional[gmail.LabelBoundGmail]:
    if transport is None:
        from . import google_auth
        sess = google_auth.session()
        if sess is None:
            return None
        transport = gmail.session_transport(sess)
    return gmail.LabelBoundGmail(transport, label or LABEL)


def token_check(db, transport: Optional[Callable] = None) -> bool:
    _sync_row(db)
    try:
        g = client(transport)
        if g is None:
            return False
        _ = g.label_id
    except Exception as e:
        _set(db, token_error=f"{type(e).__name__}: {e}"[:300])
        return False
    _set(db, token_ok_at=DB.now_utc(), token_error=None)
    return True


def sync(db, transport: Optional[Callable] = None, max_messages: int = 400) -> dict:
    """One sync step: continue the backfill if it is not done, else read the label's history."""
    row = _sync_row(db)
    try:
        g = client(transport, row.get("label_name") or LABEL)
    except Exception as e:
        _set(db, token_error=f"{type(e).__name__}: {e}"[:300])
        raise
    if g is None:
        return {"status": "not set up"}
    done = 0
    try:
        if not row.get("backfill_done_at"):
            if not row.get("last_history_id"):
                _set(db, last_history_id=g.profile_history_id())      # history starts from here once backfilled
            tok = row.get("backfill_page_token")
            while done < max_messages:
                ids, nxt = g.list_page(tok)
                for mid in ids:
                    done += _one(db, g, mid)
                tok = nxt
                _set(db, backfill_page_token=tok, backfill_count=(row.get("backfill_count") or 0) + done)
                if not tok:
                    _set(db, backfill_done_at=DB.now_utc(), backfill_page_token=None)
                    break
        else:
            try:
                ids, newest = g.history_ids(row["last_history_id"])
            except KeyError:                     # history too old: list the label again, known ids are skipped
                ids, newest = [i for page in g.all_ids() for i in page], g.profile_history_id()
            for mid in ids:
                done += _one(db, g, mid)
            _set(db, last_history_id=newest)
    except gmail.LabelMissing as e:
        _set(db, token_error=str(e))
        raise
    _set(db, last_sync_at=DB.now_utc(), token_ok_at=DB.now_utc(), token_error=None)
    return {"status": "ok", "new": done}


def _one(db, g: gmail.LabelBoundGmail, mid: str) -> int:
    if db.execute("SELECT 1 FROM email_messages WHERE gmail_id=?", (mid,)).fetchone():
        return 0
    m = g.raw(mid)
    if m is None:
        return 0
    try:
        process(db, mid, m)
    except Exception as e:                      # one bad mail must not stop the sync
        log.warning("mail %s: %s", mid, e)
        with DB.tx(db):
            db.execute("INSERT OR IGNORE INTO email_messages(gmail_id, thread_id, status, error, fetched_at) "
                       "VALUES (?,?,?,?,?)", (mid, m.get("thread_id"), "error", str(e)[:300], DB.now_utc()))
    return 1


def process(db, mid: str, m: dict) -> tuple[Optional[int], dict]:
    """One raw mail from any source (the Gmail sync, the webhook inbox): parse and redact, classify (rules, then the
    AI tiers for what they could not place), store, propose. `m` is {raw, thread_id?, internal_ms?}. Returns the
    proposal id (None for a skipped newsletter) and the extraction."""
    msg = parse.parse(m["raw"])
    ex = parsers.refine(msg, heuristics.extract(msg))
    from .. import ai
    ex = ai.classify(db, mid, msg, ex)                  # only for what the rules could not place; off without a key
    return handle(db, mid, m, msg, ex), ex


def handle(db, mid: str, m: dict, msg: dict, ex: dict) -> Optional[int]:
    """Store the message metadata and receipts, and make its proposal. Returns the proposal id. A newsletter or
    promotion (kind 'marketing': a list footer or a discount and nothing transactional) is kept as metadata with
    status 'skipped' and makes no card."""
    day = parse.berlin_date(msg.get("date"), m.get("internal_ms") or 0)
    snippet = msg["text"][:600]
    skip = ex["kind"] == "marketing"
    with DB.tx(db):
        db.execute("INSERT OR IGNORE INTO email_messages(gmail_id, thread_id, internal_at, from_addr, from_domain, "
                   "subject, snippet_redacted, password_like, kind_guess, firm_guess, parser, confidence, "
                   "extracted_json, status, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (mid, m.get("thread_id"), day, msg["from"], msg["domain"], msg["subject"][:300], snippet,
                    int(msg["password_like"]), ex["kind"], ex.get("firm_key"), ex.get("parser"), ex["confidence"],
                    json.dumps(ex), "skipped" if skip else "new", DB.now_utc()))
        if skip:
            return None
        rids = []
        if ex["kind"] in RECEIPT_KINDS:
            yr = day[:4]
            for a in msg["attachments"]:
                if a["mime"] in receipts.ALLOWED_MIME and a["data"]:
                    rids.append(receipts.save(db, a["data"], kind="pdf_attachment" if a["mime"] == "application/pdf"
                                              else "attachment", filename=a["filename"], mime=a["mime"], year=yr,
                                              gmail_msg_id=mid))
            lines = [f"From: {msg['from']}", f"Date: {day}", f"Subject: {msg['subject']}", f"Gmail id: {mid}", ""] \
                + msg["text"].splitlines()
            rids.append(receipts.save(db, receipts.text_pdf(msg["subject"] or "Email receipt", lines),
                                      kind="text_pdf", filename=f"email_{day}_{mid[:8]}.pdf", mime="application/pdf",
                                      year=yr, gmail_msg_id=mid))
            if not msg["password_like"]:
                rids.append(receipts.save(db, m["raw"], kind="eml", filename=f"email_{day}_{mid[:8]}.eml",
                                          mime="message/rfc822", year=yr, gmail_msg_id=mid))
        kind, payload, summary = _proposal(db, ex, day, rids, msg)
        if ex.get("ai"):
            payload["ai"] = ex["ai"]
            if ex["ai"].get("decided_by") == "review":
                summary = "Needs review: " + summary
            else:
                summary = f"AI-suggested ({ex['ai']['model']}): " + summary
        pid = inbox.propose(db, source="email", source_ref=mid, kind=kind, payload=payload, summary=summary,
                            confidence=ex["confidence"])
        db.execute("UPDATE email_messages SET status='proposed' WHERE gmail_id=?", (mid,))
    return pid


def _role(domain: str) -> str:
    return "processor" if CFG.processor_by_domain(domain) else "firm" if CFG.firm_by_domain(domain) else "other"


def _same_money(db, card: str, firm: str, amount: str, day: str, role: str, ref: Optional[str]) -> Optional[dict]:
    """An earlier card (not rejected) for the same money, which the firm and its card checkout or payout service
    each mail about: the same order number, or the same firm and amount (a purchase within 3 days, a payout within
    the firm's payout window) from the OTHER side (firm vs processor) and not yet paired. Two identical challenges
    bought the same day stay two cards."""
    window = 3 if card == "purchase" else int(CFG.firm(firm).get("payout_window_days") or 10)
    d0 = date.fromisoformat(day)
    for p in DB.rows(db.execute("SELECT id, status, payload_json FROM proposals WHERE kind=? AND source='email' AND "
                                "status != 'rejected' ORDER BY id", (card,))):
        pl = json.loads(p["payload_json"])
        if pl.get("firm_key") != firm or pl.get("category") == "refund" or pl.get("amount") in (None, ""):
            continue
        if ref and ref in (pl.get("order_ref"), pl.get("reference")):
            return p
        try:
            same = dec(pl["amount"]) == dec(amount) and abs((date.fromisoformat(pl["paid_on"]) - d0).days) <= window
        except (KeyError, ValueError, TypeError):
            continue
        if same and not pl.get("paired_with") and {pl.get("sender_role"), role} == {"firm", "processor"}:
            return p
    return None


def _payout_request(db, firm: str, amount: str, day: str) -> Optional[dict]:
    """The firm's earlier "payout requested" card this approved amount belongs to: same firm, within 3 days, the
    requested amount at most 5% above the approved one (the firm's payout fee)."""
    d0 = date.fromisoformat(day)
    for p in DB.rows(db.execute("SELECT id, payload_json FROM proposals WHERE kind='unknown_mail' AND source='email' "
                                "AND status IN ('open','snoozed') ORDER BY id DESC")):
        pl = json.loads(p["payload_json"])
        if pl.get("kind_guess") != "payout_request" or pl.get("firm_key") != firm or not pl.get("amount"):
            continue
        try:
            req, got = dec(pl["amount"]), dec(amount)
            near = abs((date.fromisoformat(pl["paid_on"]) - d0).days) <= 3
        except (KeyError, ValueError, TypeError):
            continue
        if near and req >= got and (req - got) <= req * dec("0.05"):
            return p
    return None


def _payout_for_request(db, firm: str, requested: str, day: str) -> Optional[dict]:
    """The open payout card (no gross yet) a "payout requested" mail belongs to: the mirror of _payout_request."""
    d0 = date.fromisoformat(day)
    for p in DB.rows(db.execute("SELECT id, payload_json FROM proposals WHERE kind='payment_in' AND source='email' "
                                "AND status IN ('open','snoozed') ORDER BY id DESC")):
        pl = json.loads(p["payload_json"])
        if pl.get("firm_key") != firm or pl.get("category") == "refund" or pl.get("gross") or not pl.get("amount"):
            continue
        try:
            req, got = dec(requested), dec(pl["amount"])
            near = abs((date.fromisoformat(pl["paid_on"]) - d0).days) <= 3
        except (KeyError, ValueError, TypeError):
            continue
        if near and req >= got and (req - got) <= req * dec("0.05"):
            return p
    return None


def _account_id(db, firm: Optional[str], logins: list) -> Optional[int]:
    for lg in logins or []:
        if firm:
            a = chains.account_by_login(db, firm, lg)
        else:
            a = DB.one(db.execute("SELECT * FROM accounts WHERE login=? ORDER BY id DESC LIMIT 1", (lg,)))
        if a:
            return a["id"]
    return None


def _proposal(db, ex: dict, day: str, rids: list, msg: dict) -> tuple[str, dict, str]:
    firm = ex.get("firm_key")
    base = {"gmail_subject": msg["subject"][:200], "gmail_from": msg["from"], "firm_key": firm, "receipt_ids": rids,
            "all_amounts": ex.get("all_amounts"), "confidence": ex["confidence"]}
    who = firm or "unknown firm"
    role = _role(msg["domain"])
    base["sender_role"] = role
    card = {"purchase": "purchase", "payout": "payment_in"}.get(ex["kind"])
    dup = _same_money(db, card, firm, ex.get("amount"), day, role, ex.get("order_ref")) \
        if card and firm and ex.get("amount") else None
    if dup:
        # the firm's mail and its payment service's (a card checkout, a payout service) for the same money: one
        # card, the details merged
        pl0 = json.loads(dup["payload_json"])
        pl0["paired_with"] = msg["subject"][:120] or "(no subject)"
        if dup["status"] in ("open", "snoozed"):
            more = {k: ex.get(k) for k in ("gross", "fee", "product_key", "size_usd", "addon_amount", "eur_actual")}
            more["reference" if card == "payment_in" else "order_ref"] = ex.get("order_ref")
            if card == "payment_in":
                more["account_id"] = _account_id(db, firm, ex.get("logins"))
            for k, v in more.items():
                if pl0.get(k) in (None, "") and v not in (None, ""):
                    pl0[k] = v
            pl0["receipt_ids"] = list(pl0.get("receipt_ids") or []) + rids
        db.execute("UPDATE proposals SET payload_json=? WHERE id=?", (json.dumps(pl0, default=str), dup["id"]))
        ex = dict(ex, note=f"the same {ex['amount']} as inbox card #{dup['id']} (a second mail about it)")
    elif ex["kind"] == "purchase" and firm and (ex.get("amount") or ex.get("order_ref")):
        # an order confirmation without the price (the invoice stays in the firm's client area) still makes the
        # purchase card, with the amount left for the operator to fill in
        pl = dict(base, paid_on=day, amount=ex.get("amount"),
                  currency=ex.get("currency") or CFG.firm(firm).get("currency") or "USD",
                  method=ex.get("method") or "card", order_ref=ex.get("order_ref"),
                  product_key=ex.get("product_key"), size_usd=ex.get("size_usd"),
                  amount_missing=not ex.get("amount"),
                  payment_pending=bool(ex.get("payment_pending")), eur_actual=ex.get("eur_actual"),
                  addon_amount=ex.get("addon_amount"), quantity=int(ex.get("quantity") or 1))
        what = f"{ex['amount']} {pl['currency']}" if ex.get("amount") else \
            f"order {ex.get('order_ref')}, amount not in the mail" + (" (payment pending)" if pl["payment_pending"]
                                                                     else "")
        qty = f" x{pl['quantity']}" if pl["quantity"] > 1 else ""
        return "purchase", pl, f"Purchase at {who}: {what} on {day}" + \
            (f" ({ex.get('product_key')}" + (f" {int(ex['size_usd']) // 1000}K" if ex.get('size_usd') else "") + qty
             + ")" if ex.get("product_key") else qty)
    if ex["kind"] == "payout" and ex.get("amount") and not dup:
        pl = dict(base, paid_on=day, amount=ex["amount"], currency=ex.get("currency") or "USD",
                  method=ex.get("method") or "bank", account_id=_account_id(db, firm, ex.get("logins")),
                  gross=ex.get("gross"), fee=ex.get("fee"), reference=ex.get("order_ref"), logins=ex.get("logins"))
        req = _payout_request(db, firm, ex["amount"], day)
        if req:
            # a payout in two mails: the request (gross, account) and the approval (net of the firm's fee)
            rq = json.loads(req["payload_json"])
            pl["gross"] = pl["gross"] or rq["amount"]
            pl["fee"] = pl["fee"] or str(dec(rq["amount"]) - dec(ex["amount"]))
            pl["logins"] = pl["logins"] or rq.get("logins")
            pl["account_id"] = pl["account_id"] or _account_id(db, firm, rq.get("logins"))
            pl["request_card"] = req["id"]
        return "payment_in", pl, f"Payout from {who}: {ex['amount']} {pl['currency']} on {day}" + \
            (f" (requested {pl['gross']} from {', '.join(pl['logins'])})" if req and pl.get("logins") else "")
    if ex["kind"] == "refund" and firm and ex.get("amount"):
        pl = dict(base, paid_on=day, amount=ex["amount"], currency=ex.get("currency") or "USD",
                  method=ex.get("method") or "card", category="refund",
                  lines=None)
        return "payment_in", pl, f"Refund from {who}: {ex['amount']} {pl['currency']} on {day}"
    if ex["kind"] == "credentials" and ex.get("logins"):
        pl = dict(base, login=ex["logins"][0], server=ex.get("server"), phase=ex.get("phase") or "evaluation",
                  size_usd=ex.get("size_usd"), opened_on=day)
        return "account_new", pl, f"New {pl['phase']} login {pl['login']} at {who}" + \
            (f" (server {pl['server']})" if pl.get("server") else "")
    if ex["kind"] in ("passed", "breached", "target_reached"):
        aid = _account_id(db, firm, ex.get("logins"))
        pl = dict(base, account_id=aid, event=ex["kind"], at=day, logins=ex.get("logins"), note=ex.get("note"),
                  product_key=ex.get("product_key"))
        what = {"target_reached": "reached the target"}.get(ex["kind"], ex["kind"])
        return "lifecycle", pl, f"{who}: account {', '.join(ex.get('logins') or ['?'])} {what} ({day})" + \
            (f" - {ex['note']}" if ex.get("note") else "")
    if ex["kind"] == "payout_request" and firm and ex.get("amount"):
        # the approval may have come first (a backfill reads newest first): give that payout card its gross and login
        po = _payout_for_request(db, firm, ex["amount"], day)
        if po:
            pl0 = json.loads(po["payload_json"])
            pl0["gross"] = pl0.get("gross") or ex["amount"]
            pl0["fee"] = pl0.get("fee") or str(dec(ex["amount"]) - dec(pl0["amount"]))
            pl0["logins"] = pl0.get("logins") or ex.get("logins")
            pl0["account_id"] = pl0.get("account_id") or _account_id(db, firm, ex.get("logins"))
            db.execute("UPDATE proposals SET payload_json=? WHERE id=?", (json.dumps(pl0, default=str), po["id"]))
            ex = dict(ex, note=f"{ex.get('note')}; merged into payout card #{po['id']}")
    pl = dict(base, paid_on=day, kind_guess=ex["kind"], amount=ex.get("amount"), currency=ex.get("currency"),
              logins=ex.get("logins"), note=ex.get("note"), days_left=ex.get("days_left"))
    if ex.get("note"):
        return "unknown_mail", pl, f"{who}: {ex['note']} ({day})"
    return "unknown_mail", pl, f"{who}: '{msg['subject'][:80]}' ({day}) - what is this?"
