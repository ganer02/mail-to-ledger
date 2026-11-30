"""Amounts as integer cents and decimal text, never floats."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Optional, Union

Num = Union[str, int, float, Decimal]


def dec(v: Num) -> Decimal:
    """A Decimal from text or a number. Accepts '1,234.56', '1.234,56', '164,45', '$12', ' 7 '."""
    if isinstance(v, Decimal):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        return Decimal(repr(v))
    s = str(v).strip().replace(" ", "").replace(" ", "")
    for sym in ("$", "€", "USD", "EUR", "US$"):
        s = s.replace(sym, "")
    if not s:
        raise ValueError("empty amount")
    if "," in s and "." in s:
        # whichever separator comes last is the decimal point
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        # '1,234' is a thousands separator, '164,45' a decimal comma
        s = s.replace(",", "") if len(tail) == 3 and head.lstrip("-").isdigit() else head.replace(",", "") + "." + tail
    try:
        return Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {v!r}") from e


def to_cents(v: Num) -> int:
    return int((dec(v) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_str(c: Optional[int]) -> str:
    if c is None:
        return ""
    sign = "-" if c < 0 else ""
    c = abs(int(c))
    return f"{sign}{c // 100}.{c % 100:02d}"


def usd_to_eur_cents(usd_cents: int, usd_per_eur: Num) -> int:
    """EUR = USD / (USD per EUR), half-up to the cent. The ECB quotes how many USD one EUR buys."""
    eur = Decimal(usd_cents) / dec(usd_per_eur)
    return int(eur.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def eur_to_usd_cents(eur_cents: int, usd_per_eur: Num) -> int:
    usd = Decimal(eur_cents) * dec(usd_per_eur)
    return int(usd.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def allocate(total: int, weights: list[int]) -> list[int]:
    """Split `total` cents over lines in proportion to `weights`, so the parts sum to `total` exactly
    (largest remainder). Used to give each payment line its share of the payment's EUR."""
    if not weights:
        return []
    wsum = sum(weights)
    if wsum == 0:
        return [0] * (len(weights) - 1) + [total]
    raw = [Decimal(total) * Decimal(w) / Decimal(wsum) for w in weights]
    base = [int(r.to_integral_value(rounding="ROUND_FLOOR")) for r in raw]
    rest = total - sum(base)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[:rest] if rest > 0 else []:
        base[i] += 1
    if rest < 0:
        for i in order[::-1][: -rest]:
            base[i] -= 1
    return base
