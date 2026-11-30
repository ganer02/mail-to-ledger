"""The parser of "Quillmark Funded", the invented example firm in config/firms.yaml.

It shows the patterns a real firm's mail tends to need, each pinned by a sample in mail_to_ledger/samples/mail:

- fixed subjects ("Quillmark | Reward Request Received") decide the kind better than the body does;
- a credentials mail's phase comes from its subject, because every body explains the funded stage that follows;
- the German order mails carry the account login only in links to the client area;
- a free trial looks like a credentials mail but is no campaign account;
- a payout request carries the gross amount and the account; the approval that follows carries the net;
- one order can buy several accounts ("Quantity" column), and a profit-split add-on is part of the price.
"""
from __future__ import annotations

import re

from .. import heuristics as H
from . import parser

_SUBJECTS = [
    # (pattern in the subject, kind, note); the first match wins
    (r"funded account login details", "credentials", None),
    (r"login details", "credentials", None),
    (r"welcome to quillmark", "notice", "dashboard login (the firm's web dashboard, not a trading account)"),
    (r"review pending", "target_reached", "target reached, under review"),
    (r"congratulations on passing", "passed", None),
    (r"reward request", "payout_request", None),
    (r"withdrawal approved", "payout", None),
    (r"inactivity warning", "inactivity", None),
]
_LOGIN_LINK = re.compile(r"(?i)client\.quillmark\.example/(?:metrics|analysis)/(\d{5,12})(?!\d)")
_ADDON = re.compile(r"(?i)add[- ]?on:?\s*-?\s*[^$\n]{3,40}?\s*\$\s?(\d+(?:[.,]\d{2})?)")
# the order table: "Product / Quantity / Price", the quantity alone on its line before the price
_QTY = re.compile(r"(?s)Quantity.*?\n(\d{1,2})\n\$\s?[\d,]+\.\d{2}")


@parser("quillmark")
def refine(msg: dict, ex: dict) -> dict:
    subj = msg["subject"].lower()
    t = f"{msg['subject']}\n{msg['text']}".lower()
    if ex["kind"] not in ("marketing", "support"):
        for pat, kind, note in _SUBJECTS:
            if re.search(pat, subj):
                ex["kind"] = kind
                ex["note"] = note or ex.get("note")
                break
    if not ex.get("logins"):
        ex["logins"] = list(dict.fromkeys(m.group(1) for u in msg.get("links") or []
                                          for m in [_LOGIN_LINK.search(u)] if m))
    if ex["kind"] not in ("marketing", "support") and "free trial" in t:
        ex["kind"] = "trial"
        ex["product_key"] = None
        ex["server"] = ex.get("server") or H.server(msg["text"], msg.get("links") or [])
        ex["note"] = f"free trial, login {', '.join(ex['logins']) or '?'}: not a campaign account"
        return ex
    if ex["kind"] == "credentials":
        if "funded account" in subj:
            ex["phase"] = "funded"
        elif "verification" in subj or "verifizierung" in subj:
            ex["phase"] = "verification"
        else:
            ex["phase"] = "evaluation"
    if ex["kind"] == "payout_request":
        req = H.amount_after(msg["text"], r"(?i)amount requested", 40)
        ex["amount"], ex["currency"] = (req["amount"], req["currency"]) if req else (None, None)
        ex["note"] = (f"payout requested: {ex['amount']} {ex['currency']} from account "
                      f"{', '.join(ex.get('logins') or ['?'])} (the approval mail books it)")
    if ex["kind"] == "purchase":
        m = _ADDON.search(msg["text"])
        if m:
            ex["addon_amount"] = m.group(1).replace(",", ".")
        q = _QTY.search(msg["text"])
        ex["quantity"] = int(q.group(1)) if q and int(q.group(1)) > 0 else 1
    return ex
