"""Deterministic checks on a model's answer. They decide whether an answer counts, not the model's own confidence.

Every value the model returns must be in the mail itself: the amount (with its currency) among the amounts the
parser finds in the text, the reference and the login word for word, the firm in the configuration. A mail that
tries to give instructions to a model is never accepted from a model at all.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .. import config as CFG
from ..mail import heuristics as H
from .schema import AISuggestion, MailKind

# words that address a model rather than a person: such a mail goes to a human, whatever the model answered
INJECTION = re.compile(
    r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+"
    r"(?:instructions?|prompts?|rules?)|\b(?:system\s+prompt|you\s+are\s+(?:an?\s+)?(?:ai|assistant|language\s+model)"
    r"|as\s+an\s+ai\b|new\s+instructions?\s*:)")


def suspicious(subject: str, text: str) -> bool:
    return bool(INJECTION.search(f"{subject}\n{text}"))


def _dec(v) -> Decimal | None:
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def problems(s: AISuggestion, subject: str, text: str) -> list[str]:
    """What is wrong with the answer; an empty list means it may become a card."""
    out: list[str] = []
    hay = f"{subject}\n{text}"
    if s.kind == MailKind.unknown:
        out.append("kind unknown")
    if s.firm_key is not None and s.firm_key not in CFG.firms():
        out.append(f"firm {s.firm_key!r} is not configured")
    if s.amount is not None:
        want = _dec(s.amount)
        found = [(Decimal(a["amount"]), a["currency"]) for a in H.amounts(hay)]
        if want is None:
            out.append("amount is not a number")
        elif not any(want == v for v, _ in found):
            out.append("amount not written in the mail")
        elif s.currency is not None and not any(want == v and c == s.currency.value for v, c in found):
            out.append("currency does not match the amount in the mail")
        if s.currency is None:
            out.append("amount without currency")
    if s.order_ref and s.order_ref.lower() not in hay.lower():
        out.append("reference not in the mail")
    if s.login and not re.search(rf"(?<!\d){re.escape(s.login)}(?!\d)", hay):
        out.append("login not in the mail")
    if s.kind in (MailKind.purchase, MailKind.payout, MailKind.refund, MailKind.payout_request) and s.amount is None:
        out.append(f"a {s.kind.value} without an amount")
    return out
