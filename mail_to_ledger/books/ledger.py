"""Payments and their lines: the books.

A PAYMENT is money that moved, once, on one date, by one method: a card charge for a challenge, a payout that landed
on the bank, USDT that arrived in a wallet. Its LINES say what it was for and always sum to it: a payout is a gross
`payout` line and a negative `payout_fee` line, so the payment is the net that arrived; a first payout that also
returns the challenge fee is a `payout` line plus a `refund` line.

Nothing is booked without the operator: a payment found in an email starts `proposed` and counts only
once `confirmed`. A wrong one is `void` with a reason, never deleted, so the audit log and the export agree.

EUR: `eur_cents_ecb` is USD / ECB rate of the payment date (`fx_rate_date` says which day's rate); a payment made in
EUR keeps its own amount. `eur_cents_actual`, if set, is what the bank actually charged and is the one used.
"""
from __future__ import annotations

import json
from typing import Optional

from .. import db as DB
from ..money import allocate, dec, eur_to_usd_cents, to_cents, usd_to_eur_cents
from . import fx

CATEGORIES = ("challenge_fee", "reset_addon", "activation_fee", "discount", "refund", "payout", "payout_fee",
              "crypto_conversion", "other_fee", "other_income")
METHODS = ("card", "crypto", "bank", "wallet", "other")
FIAT = ("USD", "EUR")
STABLE = ("USDT", "USDC")
COINS = ("USDT", "USDC", "BTC", "ETH")
FEE_CATS = ("challenge_fee", "reset_addon", "activation_fee", "discount", "other_fee")   # spent (discount < 0)
INCOME_CATS = ("payout", "payout_fee", "other_income")                   # money earned (payout_fee is negative)


class LedgerError(ValueError):
    pass


def _usd_value(currency: str, amount_cents_or_coin, crypto: Optional[dict]) -> Optional[int]:
    """USD cents of a payment's amount, where it is knowable without an FX rate."""
    if currency == "USD":
        return int(amount_cents_or_coin)
    if currency in COINS:
        rate = (crypto or {}).get("coin_usd_rate")
        if rate in (None, "") and currency in STABLE:
            rate = "1"
        if rate in (None, ""):
            raise LedgerError(f"a {currency} payment needs the coin's USD rate (coin_usd_rate)")
        return to_cents(dec(amount_cents_or_coin) * dec(rate))
    return None                                         # EUR: needs the ECB rate


def create_payment(db, *, direction: str, paid_on: str, method: str, currency: str, amount,
                   lines: list[dict], event_on: Optional[str] = None, counterparty_firm: Optional[str] = None,
                   reference: Optional[str] = None, method_detail: Optional[dict] = None,
                   crypto: Optional[dict] = None, eur_actual=None, status: str = "proposed", source: str = "manual",
                   source_ref: Optional[str] = None, note: Optional[str] = None) -> int:
    """`amount` is in `currency` (a coin amount for coins). Each line: {category, amount?, purchase_id?, account_id?,
    description?}; a line's amount is in the payment's currency (USD for coin payments, its USD
    value). One line may omit its amount and takes the rest."""
    if direction not in ("out", "in"):
        raise LedgerError("direction is 'out' or 'in'")
    if method not in METHODS:
        raise LedgerError(f"method {method!r}; one of {METHODS}")
    currency = currency.upper()
    if currency not in FIAT + COINS:
        raise LedgerError(f"currency {currency!r}")
    if status not in ("proposed", "confirmed"):
        raise LedgerError("a new payment is proposed or confirmed")
    if currency in COINS and method not in ("crypto", "wallet"):
        # on chain ('crypto') or a payout service's balance ('wallet'); either way the coin leg is recorded
        raise LedgerError("a coin payment has method 'crypto' or 'wallet'")
    if currency in FIAT:
        base_cents = to_cents(amount)
        usd = base_cents if currency == "USD" else None
    else:
        usd = _usd_value(currency, amount, crypto)
        base_cents = usd
    if base_cents <= 0:
        raise LedgerError("the amount is positive; the direction says which way it moved")
    line_amounts = _line_amounts(lines, base_cents)
    now = DB.now_utc()
    cur = db.execute(
        "INSERT INTO payments(direction, paid_on, event_on, method, currency, amount_orig, usd_cents, "
        "eur_cents_actual, counterparty_firm, reference, method_detail_json, status, source, source_ref, note, "
        "confirmed_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (direction, paid_on, event_on, method, currency, str(dec(amount)), usd,
         None if eur_actual in (None, "") else to_cents(eur_actual), counterparty_firm, reference,
         json.dumps(method_detail or {}), status, source, source_ref, note,
         now if status == "confirmed" else None, now, now))
    pid = cur.lastrowid
    for ln, amt in zip(lines, line_amounts):
        cat = ln.get("category")
        if cat not in CATEGORIES:
            raise LedgerError(f"line category {cat!r}; one of {CATEGORIES}")
        db.execute("INSERT INTO payment_lines(payment_id, category, amount_cents, purchase_id, account_id, "
                   "description) VALUES (?,?,?,?,?,?)",
                   (pid, cat, amt, ln.get("purchase_id"), ln.get("account_id"), ln.get("description")))
    if currency in COINS:
        c = dict(crypto or {})
        db.execute("INSERT INTO crypto_legs(payment_id, coin, amount, coin_usd_rate, rate_source, network, "
                   "wallet_label, wallet_address, tx_hash, network_fee) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (pid, currency, str(dec(amount)), str(c.get("coin_usd_rate") or ("1" if currency in STABLE else "")),
                    c.get("rate_source") or ("par" if currency in STABLE and not c.get("coin_usd_rate") else "manual"),
                    c.get("network"), c.get("wallet_label"), _public_address(c.get("wallet_address")),
                    c.get("tx_hash"), None if c.get("network_fee") in (None, "") else str(dec(c["network_fee"]))))
    resolve_fx(db, pid)
    DB.audit(db, "payments", pid, "create", after=dict(direction=direction, paid_on=paid_on, currency=currency,
                                                       amount=str(amount), status=status, source=source))
    return pid


def _public_address(addr: Optional[str]) -> Optional[str]:
    """A wallet ADDRESS only. A seed phrase is 12-24 plain words; refuse anything that looks like one."""
    if not addr:
        return None
    words = str(addr).split()
    if len(words) >= 12 and all(w.isalpha() for w in words):
        raise LedgerError("that looks like a seed phrase, not an address. Never store a seed phrase here.")
    return str(addr).strip()


def _line_amounts(lines: list[dict], total: int) -> list[int]:
    if not lines:
        raise LedgerError("a payment needs at least one line")
    given = [None if ln.get("amount") in (None, "") else to_cents(ln["amount"]) for ln in lines]
    missing = [i for i, g in enumerate(given) if g is None]
    if len(missing) > 1:
        raise LedgerError("only one line may leave its amount out")
    if missing:
        given[missing[0]] = total - sum(g for g in given if g is not None)
    if sum(given) != total:
        raise LedgerError(f"the lines sum to {sum(given) / 100:.2f}, the payment is {total / 100:.2f}")
    return given


def resolve_fx(db, payment_id: int) -> bool:
    """Fill the ECB rate, the EUR value and the USD of each line. False while the rate is pending."""
    p = DB.one(db.execute("SELECT * FROM payments WHERE id=?", (payment_id,)))
    if p is None:
        raise KeyError(payment_id)
    got = fx.rate_for(db, p["paid_on"])
    base_lines = DB.rows(db.execute("SELECT id, amount_cents FROM payment_lines WHERE payment_id=? ORDER BY id",
                                    (payment_id,)))
    if p["currency"] == "EUR":
        eur = to_cents(p["amount_orig"])
        if got is None:
            db.execute("UPDATE payments SET fx_source='pending', eur_cents_ecb=?, updated_at=? WHERE id=?",
                       (eur, DB.now_utc(), payment_id))
            return False
        rate, rdate = got
        usd = eur_to_usd_cents(eur, rate)
        db.execute("UPDATE payments SET usd_cents=?, fx_usd_per_eur=?, fx_rate_date=?, fx_source='ecb', "
                   "eur_cents_ecb=?, updated_at=? WHERE id=?", (usd, rate, rdate, eur, DB.now_utc(), payment_id))
        for ln, u in zip(base_lines, allocate(usd, [l["amount_cents"] for l in base_lines])):
            db.execute("UPDATE payment_lines SET usd_cents=? WHERE id=?", (u, ln["id"]))
        return True
    # USD and coins: the lines are already in USD
    for ln in base_lines:
        db.execute("UPDATE payment_lines SET usd_cents=amount_cents WHERE id=?", (ln["id"],))
    if got is None:
        db.execute("UPDATE payments SET fx_source='pending', updated_at=? WHERE id=?", (DB.now_utc(), payment_id))
        return False
    rate, rdate = got
    db.execute("UPDATE payments SET fx_usd_per_eur=?, fx_rate_date=?, fx_source='ecb', eur_cents_ecb=?, "
               "updated_at=? WHERE id=?",
               (rate, rdate, usd_to_eur_cents(p["usd_cents"], rate), DB.now_utc(), payment_id))
    return True


def resolve_pending(db) -> int:
    n = 0
    ids = [r[0] for r in db.execute("SELECT id FROM payments WHERE fx_source IS NULL OR fx_source='pending'")]
    for pid in ids:
        with DB.tx(db):
            n += int(resolve_fx(db, pid))
    return n


def eur_used(p: dict) -> Optional[int]:
    return p["eur_cents_actual"] if p.get("eur_cents_actual") is not None else p.get("eur_cents_ecb")


def confirm(db, payment_id: int) -> None:
    before = DB.one(db.execute("SELECT status FROM payments WHERE id=?", (payment_id,)))
    if before is None:
        raise KeyError(payment_id)
    if before["status"] == "void":
        raise LedgerError("a void payment cannot be confirmed; enter it again")
    db.execute("UPDATE payments SET status='confirmed', confirmed_at=COALESCE(confirmed_at, ?), updated_at=? "
               "WHERE id=?", (DB.now_utc(), DB.now_utc(), payment_id))
    DB.audit(db, "payments", payment_id, "confirm", before=before, after={"status": "confirmed"})


def void(db, payment_id: int, reason: str) -> None:
    if not reason or not reason.strip():
        raise LedgerError("say why it is void")
    before = DB.one(db.execute("SELECT status FROM payments WHERE id=?", (payment_id,)))
    if before is None:
        raise KeyError(payment_id)
    db.execute("UPDATE payments SET status='void', void_reason=?, updated_at=? WHERE id=?",
               (reason.strip(), DB.now_utc(), payment_id))
    DB.audit(db, "payments", payment_id, "void", before=before, after={"status": "void", "reason": reason})


EDITABLE = ("paid_on", "event_on", "method", "counterparty_firm", "reference", "note", "eur_actual",
            "method_detail")


def edit(db, payment_id: int, changes: dict) -> None:
    """Fields that do not change the amount. A wrong amount is a void and a new entry, so the trail shows it."""
    p = DB.one(db.execute("SELECT * FROM payments WHERE id=?", (payment_id,)))
    if p is None:
        raise KeyError(payment_id)
    if p["status"] == "void":
        raise LedgerError("a void payment is not edited")
    bad = set(changes) - set(EDITABLE)
    if bad:
        raise LedgerError(f"not editable here: {', '.join(sorted(bad))} (void it and enter it again)")
    sets = {}
    for k, v in changes.items():
        if k == "eur_actual":
            sets["eur_cents_actual"] = None if v in (None, "") else to_cents(v)
        elif k == "method_detail":
            sets["method_detail_json"] = json.dumps(v or {})
        elif k == "method" and v not in METHODS:
            raise LedgerError(f"method {v!r}")
        else:
            sets[k] = v
    sets["updated_at"] = DB.now_utc()
    db.execute(f"UPDATE payments SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), payment_id))
    DB.audit(db, "payments", payment_id, "edit", before={k: p.get(k) for k in sets}, after=sets)
    if "paid_on" in changes:
        resolve_fx(db, payment_id)


def link_line(db, line_id: int, *, purchase_id: Optional[int] = None, account_id: Optional[int] = None) -> None:
    db.execute("UPDATE payment_lines SET purchase_id=COALESCE(?, purchase_id), account_id=COALESCE(?, account_id) "
               "WHERE id=?", (purchase_id, account_id, line_id))


def payment(db, payment_id: int) -> Optional[dict]:
    p = DB.one(db.execute("SELECT * FROM payments WHERE id=?", (payment_id,)))
    if p is None:
        return None
    p["lines"] = DB.rows(db.execute("SELECT * FROM payment_lines WHERE payment_id=? ORDER BY id", (payment_id,)))
    p["crypto"] = DB.one(db.execute("SELECT * FROM crypto_legs WHERE payment_id=?", (payment_id,)))
    p["receipts"] = DB.rows(db.execute("SELECT r.id, r.filename, r.kind, r.mime, r.bytes FROM receipts r JOIN "
                                       "payment_receipts pr ON pr.receipt_id=r.id WHERE pr.payment_id=?",
                                       (payment_id,)))
    p["eur_used_cents"] = eur_used(p)
    p["method_detail"] = json.loads(p.pop("method_detail_json") or "{}")
    return p


def line_eur(p: dict, lines: list[dict]) -> list[Optional[int]]:
    """Each line's share of the payment's EUR, summing to it exactly."""
    total = eur_used(p)
    if total is None:
        return [None] * len(lines)
    w = [l["amount_cents"] for l in lines]
    return allocate(total, w)


def totals_for(db, *, purchase_ids: list, account_ids: list) -> dict:
    """Confirmed money linked to a purchase or any of its accounts: fees paid (net of refunds and discounts) and
    payouts received (net of payout fees), in USD and EUR."""
    if not purchase_ids and not account_ids:
        return {"fees_usd_cents": 0, "payouts_usd_cents": 0, "fees_eur_cents": 0, "payouts_eur_cents": 0}
    conds, args = [], []
    if purchase_ids:
        conds.append(f"l.purchase_id IN ({','.join('?' * len(purchase_ids))})")
        args += purchase_ids
    if account_ids:
        conds.append(f"l.account_id IN ({','.join('?' * len(account_ids))})")
        args += account_ids
    q = (f"SELECT DISTINCT p.id FROM payments p JOIN payment_lines l ON l.payment_id=p.id "
         f"WHERE p.status='confirmed' AND ({' OR '.join(conds)})")
    fees_u = pay_u = fees_e = pay_e = 0
    for (pid,) in db.execute(q, args).fetchall():
        p = DB.one(db.execute("SELECT * FROM payments WHERE id=?", (pid,)))
        lines = DB.rows(db.execute("SELECT * FROM payment_lines WHERE payment_id=? ORDER BY id", (pid,)))
        eurs = line_eur(p, lines)
        for ln, e in zip(lines, eurs):
            linked = (ln["purchase_id"] in purchase_ids) or (ln["account_id"] in account_ids)
            if not linked:
                continue
            u = ln["usd_cents"] or 0
            e = e or 0
            if ln["category"] in FEE_CATS:
                fees_u += u
                fees_e += e
            elif ln["category"] == "refund":
                fees_u -= u
                fees_e -= e
            elif ln["category"] in INCOME_CATS:
                pay_u += u
                pay_e += e
    return {"fees_usd_cents": fees_u, "payouts_usd_cents": pay_u, "fees_eur_cents": fees_e,
            "payouts_eur_cents": pay_e}


def year_totals(db, year: int) -> dict:
    """Confirmed EUR (and USD) by category for one calendar year of payment dates."""
    out: dict = {}
    for p in DB.rows(db.execute("SELECT * FROM payments WHERE status='confirmed' AND paid_on >= ? AND paid_on < ? "
                                "ORDER BY paid_on, id", (f"{year}-01-01", f"{year + 1}-01-01"))):
        lines = DB.rows(db.execute("SELECT * FROM payment_lines WHERE payment_id=? ORDER BY id", (p["id"],)))
        for ln, e in zip(lines, line_eur(p, lines)):
            c = out.setdefault(ln["category"], {"usd_cents": 0, "eur_cents": 0, "n": 0, "eur_missing": 0})
            c["usd_cents"] += ln["usd_cents"] or 0
            if e is None:
                c["eur_missing"] += 1
            else:
                c["eur_cents"] += e
            c["n"] += 1
    fees = sum(v["eur_cents"] for k, v in out.items() if k in FEE_CATS) - out.get("refund", {}).get("eur_cents", 0)
    income = sum(v["eur_cents"] for k, v in out.items() if k in INCOME_CATS)
    return {"by_category": out, "fees_eur_cents": fees, "income_eur_cents": income,
            "net_eur_cents": income - fees}
