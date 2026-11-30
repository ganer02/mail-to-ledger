"""Per-firm refinements of the generic extraction (mail_to_ledger.mail.heuristics).

The generic pass knows amounts, order numbers, logins, servers and the kind of mail in general. A firm's own wording
(fixed subjects, a login that is only in a link, the phase in the subject) is known only per firm, so each firm may
register a function here:

    @parser("firm_key")
    def refine(msg: dict, ex: dict) -> dict: ...

It sees the parsed, redacted message and a copy of the generic result, and returns the result with the kind, the
product, the phase or a note fixed where the firm's wording is known. `refine()` runs the generic config-driven steps
first (the product from the firm's `products.<key>.match` words), then the firm's function, then fills the payout
method from the firm's `payout_method` when the mail does not say.

mail_to_ledger.mail.parsers.example_firm is the parser of the invented example firm in config/firms.yaml; copy it for
a real one.
"""
from __future__ import annotations

from typing import Callable

from ... import config as CFG

REGISTRY: dict[str, Callable[[dict, dict], dict]] = {}


def parser(firm_key: str):
    def deco(fn):
        REGISTRY[firm_key] = fn
        return fn
    return deco


def product_from_config(firm_key: str, text: str):
    """The first product of the firm whose `match` words occur in the text."""
    t = (text or "").lower()
    for pk, p in (CFG.firm(firm_key).get("products") or {}).items():
        if any(str(w).lower() in t for w in p.get("match") or []):
            return pk
    return None


def refine(msg: dict, ex: dict) -> dict:
    firm = ex.get("firm_key") or ""
    ex = dict(ex)
    if firm:
        pk = product_from_config(firm, f"{msg['subject']}\n{msg['text']}")
        if pk:
            ex["product_key"] = pk
    fn = REGISTRY.get(firm)
    if fn:
        ex = fn(msg, ex)
        ex["parser"] = firm
    else:
        ex["parser"] = "heuristics"
    if firm and ex.get("kind") == "payout" and not ex.get("method"):
        ex["method"] = CFG.firm(firm).get("payout_method")
    return ex


from . import example_firm  # noqa: E402,F401  (registers itself)
