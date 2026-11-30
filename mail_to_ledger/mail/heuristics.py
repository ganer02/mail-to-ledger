"""What an email is about, from its redacted text: amounts, order numbers, account logins and servers, and its kind.

Deliberately simple and transparent. Its job is to PREFILL an inbox card that the operator checks, not to book
anything; the confidence it returns is shown on the card. Per-firm parsers (mail_to_ledger.mail.parsers) refine it
where a firm's wording is known. English and German wording: a firm may write to a German account in German.

The kind is decided in this order: a reply in a support thread; a password next to a login (credentials); a
newsletter or promotion with nothing transactional in it (no card at all); the subject; and last the body's words.
"""
from __future__ import annotations

import re
from typing import Optional

from .. import config as CFG
from ..books.ledger import METHODS
from ..money import dec

_CUR = r"(?:USDT|USDC|US\$|USD|EUR|€|BTC|\$)"
_SEP = "[,.   ]"                          # thousands: comma, dot, (narrow) no-break space, space
_NUM = rf"\d{{1,3}}(?:{_SEP}\d{{3}})*(?:[.,]\d{{1,8}})?|\d+(?:[.,]\d{{1,8}})?"
AMOUNT_RE = re.compile(rf"(?P<c1>{_CUR})\s?(?P<n1>{_NUM})|(?<![\d.,])(?P<n2>{_NUM})\s?(?P<c2>{_CUR})")
ORDER_RE = re.compile(r"(?i)\b(?:order|invoice|receipt|transaction|reference|ref|bestellnummer|bestellung|"
                      r"rechnungsnummer|rechnung|zahlungsbeleg|belegnummer|beleg|transaktionsnummer|auftragsnummer)"
                      r"\s*\[?(?:no\.?|nr\.?|number|#|id)?\s*[:#]?\s*((?=[A-Z0-9\-_/]*\d)[A-Z0-9][A-Z0-9\-_/]{3,30})")
LOGIN_RE = re.compile(r"(?i)\b(?:mt5\s*)?(?:login|account(?:\s*(?:number|no\.?|id|#))?|(?:handels|trading)?konto"
                      r"(?:nummer)?)\s*[:#]?\s*\**(\d{5,12})\b")
SERVER_RE = re.compile(r"(?i)\bserver\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9.\-_ ]{2,40}?)(?:\s*$|\s{2,}|\s*\n)", re.M)
SERVER_LINK_RE = re.compile(r"(?i)[?&]server=([A-Za-z0-9][A-Za-z0-9.\-_]{2,40})")
SIZE_RE = re.compile(rf"(?i)\b(\d{{1,3}})\s?k\b|\$\s?(\d{{1,3}}){_SEP}?000\b|\b(\d{{1,3}}){_SEP}?000\s*"
                     r"(?:usd|\$|eur|€|account|konto)")
SIZES = (5000, 10000, 25000, 50000, 100000, 200000)
# an amount right after one of these is the account's size, not money paid
SIZE_BEFORE_RE = re.compile(r"(?i)(?:kapital|kontogr(?:ö|oe)(?:ß|ss)e|account size|account balance|capital|"
                            r"im wert von|worth|balance)\W{0,4}$")
SIZE_AFTER_RE = re.compile(r"(?i)^\s*(?:account|konto|challenge|evaluation|funded)")
TX_LABEL = r"(?i)\b(total|amount paid|grand total|paid|charged|betrag|gesamt|summe|bezahlt)\b"
PAID_LABEL = r"(?i)\b(amount paid|grand total|total|betrag|gesamt|summe|bezahlt)\b"    # before 'paid' / 'charged'
# a payout: what arrived (after the firm's fee) before the gross, which comes before any amount near 'payout'
NET_LABEL = r"(?i)\b(amount sent|net amount|amount received|you will receive|you received|total received)\b"
GROSS_LABEL = r"(?i)\b(payout amount|gross(?: amount)?|requested amount|amount requested)\b"
FEE_LABEL = r"(?i)\b(fee)\b"
# a card checkout's line under a USD receipt paid with a EUR card: what the card was actually charged
EUR_CHARGED_RE = re.compile(rf"(?i)charged\s+€\s?({_NUM})\s+using\s+1\s+USD\s*=\s*([\d.,]+)\s*EUR")
DAYS_LEFT_RE = re.compile(r"(?i)\b(?:(?:within|in|innerhalb)\s+(?:the\s+|der\s+)?(?:next|nächsten)|you will have|"
                          r"you have)\s+(\d{1,2})\s+(?:days|tage)")
# a funded account by name; a firm called "... Funded" and "funded" alone are not
FUNDED_RE = re.compile(r"(?i)\bfunded (?:account|stage|phase|trader)\b|\bsimulated funded\b")

SUPPORT_SUBJECT = re.compile(r"(?i)^\s*(?:re|aw|antw|antwort)\s*:")
SUBJECT_KINDS = [
    # (kind, pattern in the subject); the first match wins, so the specific ones come first
    ("credentials", r"anmeldedaten|zugangsdaten|login[- ]?daten|login details|login credentials|credentials|"
                    r"account details|your (?:mt5 )?login|trading account (?:is )?ready"),
    ("breached", r"breach|violat|verletz|regelversto|nicht bestanden|challenge failed|"
                 r"failed (?:the |your )?(?:challenge|evaluation|phase)|account (?:has been )?(?:closed|terminated)|"
                 r"konto (?:wurde )?(?:geschlossen|gekündigt)"),
    ("payment_failed", r"payment (?:has )?failed|payment declined|zahlung (?:ist )?fehlgeschlagen|"
                       r"zahlung abgelehnt"),
    # account administration: a changed payout method, an invitation, a new wallet or dashboard account
    ("notice", r"details updated|updated successfully|invited to join|invitation|account (?:is )?ready|"
               r"account created|password (?:reset|changed)|verify your e-?mail|e-mail verifizieren"),
    ("refund", r"refund|rückerstattung|erstattung"),
    ("payout", r"payout|withdrawal|reward|auszahlung|profit split|you(?:'ve| have) received|received a payment"),
    ("purchase", r"order|receipt|invoice|bestellbestätigung|bestellung|rechnung|zahlungsbeleg|kaufbestätigung|"
                 r"quittung|purchase|payment confirmation"),
    ("inactivity", r"inaktiv|inactiv|dormant"),
    ("passed", r"passed|bestanden|congratulations|glückwunsch"),
]
KINDS = [
    # (kind, words in the body; the kind with the most words wins, the earlier one on a tie)
    ("credentials", ("login details", "credentials", "account details", "your login", "mt5 login", "server:",
                     "anmeldedaten", "zugangsdaten")),
    ("breached", ("breach", "breached", "violated", "violation", "hard rule", "failed your", "account has been closed",
                  "account closed", "verletzt", "regelverstoß", "nicht bestanden")),
    ("passed", ("congratulations", "passed", "successfully completed", "you have completed", "qualified",
                "eligible for funding", "bestanden", "herzlichen glückwunsch")),
    ("inactivity", ("inactive", "inactivity", "inaktiv", "ruhend", "dormant")),
    ("payout", ("payout", "withdrawal", "reward", "profit split", "payment sent", "funds sent", "has been paid",
                "transfer", "auszahlung", "ausgezahlt")),
    ("refund", ("refund", "refunded", "rückerstattung", "erstattet")),
    ("purchase", ("order", "receipt", "invoice", "purchase", "thank you for your", "payment confirmation",
                  "payment received", "challenge", "bestellung", "bestellbestätigung", "rechnung", "zahlungsbeleg",
                  "kaufbestätigung")),
]
# a newsletter or promotion: a list footer, or a discount in the subject
LIST_SIGNS = re.compile(r"(?i)unsubscribe|abbestellen|abmelden|keine e-mails mehr|newsletter|view (?:it )?online|"
                        r"view in (?:your )?browser|online ansehen|im browser (?:ansehen|öffnen)|preferences[- ]center|"
                        r"manage (?:your )?(?:subscription|preferences)|e-mail-einstellungen")
PROMO_SUBJECT = re.compile(r"(?i)\d+\s?% (?:off|rabatt)|rabatt|discount|\bsale\b|promo|black friday|gutschein|coupon")
CRYPTO_WORDS = ("usdt", "usdc", "btc", "bitcoin", "trc20", "erc20", "wallet", "crypto", "tx hash", "txid")
CARD_WORDS = ("visa", "mastercard", "card ending", "credit card", "debit card", "amex", "kreditkarte", "karte endet")
PENDING_WORDS = ("sobald wir die zahlung erhalten", "once we receive your payment", "once we receive the payment",
                 "awaiting payment", "zahlung noch nicht")
RECEIPT_KINDS = ("purchase", "payout", "refund", "payment_failed", "unknown")


def amounts(text: str) -> list[dict]:
    """Every amount with its currency. A discount line ('-$48.00') is left out; a zero total ('$0.00') is kept."""
    out = []
    for m in AMOUNT_RE.finditer(text):
        cur = (m.group("c1") or m.group("c2") or "").upper()
        num = m.group("n1") or m.group("n2")
        try:
            v = dec(num)
        except ValueError:
            continue
        cur = {"$": "USD", "US$": "USD", "€": "EUR"}.get(cur, cur)
        if v < 0 or text[max(0, m.start() - 1):m.start()] in ("-", "−"):
            continue
        out.append({"currency": cur, "amount": str(v), "at": m.start(), "end": m.end()})
    return out


def _is_size(text: str, a: dict) -> bool:
    """The amount is the account's size ('Kapital 25 000 USD', 'a $25,000 account'), not money that moved."""
    return bool(SIZE_BEFORE_RE.search(text[max(0, a["at"] - 40):a["at"]])
                or SIZE_AFTER_RE.match(text[a["end"]:a["end"] + 15]))


def best_amount(text: str, kind: str, size: Optional[float] = None) -> Optional[dict]:
    """The amount nearest a 'total' / 'amount paid' / 'payout' label, else the largest one; never the account size."""
    am = [a for a in amounts(text) if not _is_size(text, a)]
    if size:
        labelled = [m.end() for m in re.finditer(TX_LABEL, text)]
        am = [a for a in am if dec(a["amount"]) != dec(size) or any(0 <= a["at"] - s <= 25 for s in labelled)]
    if not am:
        return None
    tiers = {"purchase": (PAID_LABEL, TX_LABEL),
             "payout": (NET_LABEL, GROSS_LABEL, r"(?i)\b(payout|amount|withdrawal|reward|total|auszahlung|betrag)\b"),
             "refund": (r"(?i)\b(refund|amount|total|erstattung|betrag)\b",)}.get(kind, ())
    for labels in tiers:
        spots = [m.end() for m in re.finditer(labels, text)]
        if spots:
            return min(am, key=lambda a: min(abs(a["at"] - s) for s in spots))
    return max(am, key=lambda a: dec(a["amount"]))


def amount_after(text: str, label: str, gap: int = 30) -> Optional[dict]:
    """The first amount that starts within `gap` characters after the label ('Processing fee (3%): $37.50')."""
    spots = [m.end() for m in re.finditer(label, text)]
    hits = [a for a in amounts(text) if any(0 <= a["at"] - s <= gap for s in spots)]
    return min(hits, key=lambda a: a["at"]) if hits else None


def transactional(subject: str, text: str) -> bool:
    """Something a promotion does not carry: an order number, an MT5 login, or an amount after a 'total' label."""
    hay = f"{subject}\n{text}"
    if ORDER_RE.search(hay) or LOGIN_RE.search(hay):
        return True
    spots = [m.end() for m in re.finditer(TX_LABEL, hay)]
    return any(0 <= a["at"] - s <= 30 for a in amounts(hay) for s in spots)


def is_marketing(subject: str, text: str, links: list[str] = ()) -> bool:
    listy = LIST_SIGNS.search(text) or any(re.search(r"(?i)unsubscribe|preferences-center", u) for u in links)
    return bool((listy or PROMO_SUBJECT.search(subject)) and not transactional(subject, text))


def kind_of(subject: str, text: str, password_like: bool, links: list[str] = ()) -> tuple[str, float]:
    if SUPPORT_SUBJECT.search(subject):
        return "support", 0.7
    hay = f"{subject}\n{subject}\n{text}".lower()     # the subject counts twice
    if password_like and re.search(r"(?i)login|server", hay):
        return "credentials", 0.8
    if is_marketing(subject, text, links):
        return "marketing", 0.8
    for kind, pat in SUBJECT_KINDS:
        if re.search(rf"(?i){pat}", subject):
            return kind, 0.75
    best, score = "unknown", 0
    for kind, words in KINDS:
        n = sum(1 for w in words if w in hay)
        if n > score:
            best, score = kind, n
    if best == "unknown":
        return best, 0.0
    return best, min(0.9, 0.35 + 0.15 * score)


def firm_of(domain: str, subject: str, text: str) -> tuple[Optional[str], str]:
    k = CFG.firm_by_domain(domain)
    if k:
        return k, "sender"
    k = CFG.infer_firm(subject, text[:2000])
    return (k, "text") if k else (None, "")


def _method(p: dict, default: str) -> str:
    m = p.get("method") or default
    return m if m in METHODS else "other"


def method_of(domain: str, text: str) -> Optional[str]:
    """How the money moved, or None when the mail does not say (an order still to be paid, a lifecycle mail). The
    payment services and the method each stands for come from the config (`processors` in firms.yaml)."""
    p = CFG.processor_by_domain(domain)
    if p and p.get("kind") == "crypto":
        return _method(p, "crypto")
    if p and p.get("kind") == "payout":
        return _method(p, "wallet")
    named = CFG.processor_in_text(text, "payout")
    if named:
        return _method(named, "wallet")
    t = text.lower()
    if any(w in t for w in CRYPTO_WORDS):
        return "crypto"
    if any(w in t for w in CARD_WORDS):
        return "card"
    if "bank" in t or "iban" in t or "sepa" in t or "überweisung" in t:
        return "bank"
    return _method(p, "card") if p and p.get("kind") == "card" else None


def size_of(text: str) -> Optional[float]:
    for m in SIZE_RE.finditer(text):
        k = m.group(1) or m.group(2) or m.group(3)
        try:
            v = int(k) * 1000
        except (TypeError, ValueError):
            continue
        if v in SIZES:
            return float(v)
    return None


def logins(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(1) for m in LOGIN_RE.finditer(text)))


def server(text: str, links: list[str] = ()) -> Optional[str]:
    m = SERVER_RE.search(text)
    if m:
        return m.group(1).strip()
    for u in links:
        m = SERVER_LINK_RE.search(u)
        if m:
            return m.group(1)
    return None


def order_ref(text: str) -> Optional[str]:
    m = ORDER_RE.search(text)
    return m.group(1) if m else None


def extract(msg: dict) -> dict:
    """Everything the inbox card needs, from a parsed (redacted) message."""
    subj, text, links = msg["subject"], msg["text"], msg.get("links") or []
    kind, conf = kind_of(subj, text, msg["password_like"], links)
    firm, firm_basis = firm_of(msg["domain"], subj, text)
    size = size_of(f"{subj} {text}")
    am = best_amount(text, kind if kind in ("purchase", "payout", "refund") else "purchase", size) \
        if kind in RECEIPT_KINDS else None
    method = method_of(msg["domain"], text)
    if am and am["currency"] in ("USDT", "USDC", "BTC") and method != "wallet":
        method = "crypto"                      # a payout service paying in a stablecoin stays 'wallet'
    t = text.lower()
    phase = "funded" if FUNDED_RE.search(f"{subj}\n{text}") and kind == "credentials" else "evaluation"
    gross = amount_after(text, GROSS_LABEL) if kind == "payout" else None
    fee = amount_after(text, FEE_LABEL) if kind == "payout" else None
    if not firm:
        conf *= 0.6
    lg = logins(f"{subj}\n{text}")
    dl = DAYS_LEFT_RE.search(text)
    fx = EUR_CHARGED_RE.search(text) if am and am["currency"] == "USD" else None
    note = None
    if kind == "inactivity":
        note = f"inactivity warning for login {', '.join(lg) or '?'}" + \
            (f": trade within {dl.group(1)} days or it is closed" if dl else "")
    elif kind == "support":
        note = f"support reply: '{subj[:80]}'"
    elif kind == "payment_failed":
        note = f"a payment failed: '{subj[:80]}'"
    elif kind == "notice":
        note = f"notice: '{subj[:80]}'"
    elif kind in ("purchase", "refund") and not firm and CFG.processor_by_domain(msg["domain"]):
        note = f"a {CFG.processor_by_domain(msg['domain'])['domain']} receipt that names no firm" + \
            (f" ({am['amount']} {am['currency']})" if am else "")
    return {"kind": kind, "confidence": round(conf, 2), "firm_key": firm, "firm_basis": firm_basis,
            "amount": am["amount"] if am else None, "currency": am["currency"] if am else None,
            "all_amounts": [f"{a['amount']} {a['currency']}" for a in amounts(text)][:8],
            "method": method if am or kind in RECEIPT_KINDS else None,
            "order_ref": order_ref(f"{subj}\n{text}"), "logins": lg,
            "server": server(text, links) if kind in ("credentials", "trial") else None, "size_usd": size,
            "phase": phase, "days_left": int(dl.group(1)) if dl and kind == "inactivity" else None,
            "payment_pending": kind == "purchase" and not am and any(w in t for w in PENDING_WORDS),
            "eur_actual": str(dec(fx.group(1))) if fx else None,
            "gross": gross["amount"] if gross and am and gross["amount"] != am["amount"] else None,
            "fee": fee["amount"] if fee and am and fee["amount"] != am["amount"] else None,
            "note": note}
