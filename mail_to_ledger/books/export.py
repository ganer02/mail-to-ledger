"""The year's books for the tax return: CSV (standard and Excel-DE), a crypto sheet, a printable summary, and a zip
with all of it plus the receipts.

NO TAX LOGIC. The export lists every confirmed money movement with its category, the USD and the EUR (ECB rate of
the payment date, or the actual amount charged), the method and the receipt, and leaves the treatment to the
accountant. The tax year is the payment date (Berlin), and the event date (the day of the purchase it belongs to)
is exported beside it.
"""
from __future__ import annotations

import csv
import html
import io
import json
import zipfile

from .. import config as CFG
from .. import db as DB
from ..money import allocate, cents_to_str, to_cents
from . import ledger, receipts

COLUMNS = ("paid_on", "event_on", "direction", "category", "description", "firm", "product", "logins", "chain",
           "currency", "amount_orig", "usd", "ecb_usd_per_eur", "ecb_rate_date", "eur_ecb", "eur_actual",
           "eur_used", "eur_signed", "method", "method_detail", "receipts", "payment_id", "line_id", "confirmed_at",
           "note")
NUMERIC = ("amount_orig", "usd", "ecb_usd_per_eur", "eur_ecb", "eur_actual", "eur_used", "eur_signed")
TEXT_FROM_OUTSIDE = ("description", "method_detail", "note", "logins", "product", "firm")


def _esc(v):
    """A text cell that starts with = + - @ is a formula to Excel; descriptions come from emails."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def rows_for_year(db, year: int) -> list[dict]:
    out = []
    pays = DB.rows(db.execute("SELECT * FROM payments WHERE status='confirmed' AND paid_on >= ? AND paid_on < ? "
                              "ORDER BY paid_on, id", (f"{year}-01-01", f"{year + 1}-01-01")))
    for p in pays:
        lines = DB.rows(db.execute("SELECT * FROM payment_lines WHERE payment_id=? ORDER BY id", (p["id"],)))
        w = [l["amount_cents"] for l in lines]
        eur_e = allocate(p["eur_cents_ecb"], w) if p.get("eur_cents_ecb") is not None else [None] * len(lines)
        eur_a = allocate(p["eur_cents_actual"], w) if p.get("eur_cents_actual") is not None else [None] * len(lines)
        orig_c = allocate(to_cents(p["amount_orig"]), w) if p["currency"] in ("USD", "EUR") \
            else [None] * len(lines)
        recs = [r["filename"] for r in DB.rows(db.execute(
            "SELECT r.filename FROM receipts r JOIN payment_receipts pr ON pr.receipt_id=r.id WHERE pr.payment_id=?",
            (p["id"],)))]
        md = json.loads(p.get("method_detail_json") or "{}")
        for ln, e, a, o in zip(lines, eur_e, eur_a, orig_c):
            ctx = _context(db, ln)
            used = a if a is not None else e
            sign = 1 if p["direction"] == "in" else -1
            out.append({
                "paid_on": p["paid_on"], "event_on": p.get("event_on") or ctx.get("event_on") or "",
                "direction": p["direction"], "category": ln["category"], "description": ln.get("description") or "",
                "firm": CFG.firm(p.get("counterparty_firm") or ctx.get("firm") or "").get("name")
                        or p.get("counterparty_firm") or ctx.get("firm") or "",
                "product": ctx.get("product") or "", "logins": ctx.get("logins") or "",
                "chain": ctx.get("chain") or "", "currency": p["currency"],
                "amount_orig": cents_to_str(o) if o is not None else p["amount_orig"],
                "usd": cents_to_str(ln.get("usd_cents")), "ecb_usd_per_eur": p.get("fx_usd_per_eur") or "",
                "ecb_rate_date": p.get("fx_rate_date") or "", "eur_ecb": cents_to_str(e), "eur_actual": cents_to_str(a),
                "eur_used": cents_to_str(used), "eur_signed": cents_to_str(None if used is None else sign * used),
                "method": p["method"], "method_detail": ", ".join(f"{k}: {v}" for k, v in md.items() if v),
                "receipts": "; ".join(recs), "payment_id": p["id"], "line_id": ln["id"],
                "confirmed_at": p.get("confirmed_at") or "", "note": p.get("note") or "",
            })
    return out


def _context(db, ln: dict) -> dict:
    out: dict = {}
    if ln.get("purchase_id"):
        pu = DB.one(db.execute("SELECT * FROM purchases WHERE id=?", (ln["purchase_id"],)))
        if pu:
            prod = (CFG.firm(pu["firm_key"]).get("products") or {}).get(pu.get("product_key") or "", {})
            size = f" {int(pu['size_usd']) // 1000}K" if pu.get("size_usd") else ""
            out.update(firm=pu["firm_key"], product=(prod.get("name") or pu.get("product_key") or "") + size,
                       event_on=pu.get("ordered_on"), chain=f"P{pu['id']}")
            logins = [r[0] for r in db.execute("SELECT login FROM accounts WHERE purchase_id=? AND login IS NOT NULL",
                                               (pu["id"],))]
            out["logins"] = " ".join(logins)
    if ln.get("account_id"):
        a = DB.one(db.execute("SELECT * FROM accounts WHERE id=?", (ln["account_id"],)))
        if a:
            out.setdefault("firm", a["firm_key"])
            out["logins"] = " ".join(x for x in (out.get("logins"), a.get("login")) if x)
            out.setdefault("chain", f"A{a['id']}")
    return out


def csv_bytes(rows: list[dict], variant: str = "std") -> bytes:
    buf = io.StringIO()
    delim = ";" if variant == "de" else ","
    wr = csv.writer(buf, delimiter=delim, lineterminator="\r\n")
    wr.writerow(COLUMNS)
    for r in rows:
        out = []
        for c in COLUMNS:
            v = r.get(c, "")
            if c in NUMERIC and variant == "de" and v not in (None, ""):
                v = str(v).replace(".", ",")
            elif c in TEXT_FROM_OUTSIDE:
                v = _esc(v)
            out.append(v)
        wr.writerow(out)
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if variant == "de" else data


def crypto_rows(db, year: int) -> list[dict]:
    out = []
    for r in DB.rows(db.execute(
            "SELECT p.paid_on, p.direction, p.id AS payment_id, p.usd_cents, p.eur_cents_ecb, p.eur_cents_actual, "
            "c.* FROM crypto_legs c JOIN payments p ON p.id=c.payment_id WHERE p.status='confirmed' AND "
            "p.paid_on >= ? AND p.paid_on < ? ORDER BY p.paid_on, p.id", (f"{year}-01-01", f"{year + 1}-01-01"))):
        cats = ",".join(x[0] for x in db.execute("SELECT DISTINCT category FROM payment_lines WHERE payment_id=?",
                                                 (r["payment_id"],)))
        out.append({"paid_on": r["paid_on"], "direction": "received" if r["direction"] == "in" else "sent",
                    "categories": cats, "coin": r["coin"], "amount": r["amount"], "coin_usd_rate": r["coin_usd_rate"],
                    "rate_source": r["rate_source"], "usd": cents_to_str(r["usd_cents"]),
                    "eur_used": cents_to_str(r["eur_cents_actual"] if r["eur_cents_actual"] is not None
                                             else r["eur_cents_ecb"]),
                    "network": r.get("network") or "", "network_fee": r.get("network_fee") or "",
                    "wallet": r.get("wallet_label") or r.get("wallet_address") or "", "tx_hash": r.get("tx_hash") or "",
                    "payment_id": r["payment_id"]})
    return out


def crypto_csv(rows: list[dict], variant: str = "std") -> bytes:
    cols = ("paid_on", "direction", "categories", "coin", "amount", "coin_usd_rate", "rate_source", "usd",
            "eur_used", "network", "network_fee", "wallet", "tx_hash", "payment_id")
    buf = io.StringIO()
    wr = csv.writer(buf, delimiter=";" if variant == "de" else ",", lineterminator="\r\n")
    wr.writerow(cols)
    for r in rows:
        wr.writerow([str(r[c]).replace(".", ",") if variant == "de" and c in ("amount", "coin_usd_rate", "usd",
                                                                              "eur_used", "network_fee") and r[c]
                     else _esc(r[c]) if c == "wallet" else r[c] for c in cols])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if variant == "de" else data


def problems(db, year: int) -> dict:
    lo, hi = f"{year}-01-01", f"{year + 1}-01-01"
    unconfirmed = DB.rows(db.execute("SELECT id, paid_on, direction, currency, amount_orig, counterparty_firm FROM "
                                     "payments WHERE status='proposed' AND paid_on >= ? AND paid_on < ?", (lo, hi)))
    no_receipt = DB.rows(db.execute(
        "SELECT p.id, p.paid_on, p.direction, p.currency, p.amount_orig, p.counterparty_firm FROM payments p WHERE "
        "p.status='confirmed' AND p.paid_on >= ? AND p.paid_on < ? AND NOT EXISTS (SELECT 1 FROM payment_receipts r "
        "WHERE r.payment_id=p.id)", (lo, hi)))
    pending_fx = DB.rows(db.execute("SELECT id, paid_on FROM payments WHERE status='confirmed' AND paid_on >= ? AND "
                                    "paid_on < ? AND (fx_source='pending' OR fx_source IS NULL)", (lo, hi)))
    from ..inbox import count_open
    return {"unconfirmed": unconfirmed, "no_receipt": no_receipt, "pending_fx": pending_fx,
            "inbox_open": count_open(db)}


def summary_html(db, year: int) -> str:
    yt = ledger.year_totals(db, year)
    pr = problems(db, year)
    rows = rows_for_year(db, year)
    by_firm: dict = {}
    by_month: dict = {}
    for r in rows:
        v = int(round(float(r["eur_signed"] or 0) * 100))
        by_firm.setdefault(r["firm"] or "-", 0)
        by_firm[r["firm"] or "-"] += v
        by_month.setdefault(r["paid_on"][:7], 0)
        by_month[r["paid_on"][:7]] += v
    e = html.escape

    def eur(c):
        return f"{c / 100:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")

    cat_rows = "".join(f"<tr><td>{e(k)}</td><td class=n>{v['n']}</td><td class=n>{v['usd_cents'] / 100:,.2f}</td>"
                       f"<td class=n>{eur(v['eur_cents'])}</td></tr>" for k, v in sorted(yt["by_category"].items()))
    firm_rows = "".join(f"<tr><td>{e(k)}</td><td class=n>{eur(v)}</td></tr>" for k, v in sorted(by_firm.items()))
    month_rows = "".join(f"<tr><td>{e(k)}</td><td class=n>{eur(v)}</td></tr>" for k, v in sorted(by_month.items()))

    def lst(items, what):
        if not items:
            return f"<p>No {what}.</p>"
        return "<ul>" + "".join(f"<li>#{i['id']} {e(str(i.get('paid_on')))} {e(str(i.get('direction', '')))} "
                                f"{e(str(i.get('amount_orig', '')))} {e(str(i.get('currency', '')))} "
                                f"{e(str(i.get('counterparty_firm') or ''))}</li>" for i in items) + "</ul>"

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Books {year}</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;max-width:860px;margin:24px auto;padding:0 16px;color:#111}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}td,th{{border-bottom:1px solid #ddd;padding:5px 8px;
text-align:left}}.n{{text-align:right;font-variant-numeric:tabular-nums}}h1{{font-size:22px}}h2{{font-size:16px;
margin-top:26px}}.big{{font-size:18px}}</style></head><body>
<h1>Prop-firm books {year}</h1>
<p>Confirmed payments only, by payment date (Berlin). EUR at the ECB reference rate of the payment date, or the
amount actually charged where entered. This is a record, not tax advice.</p>
<p class=big>Fees paid: <b>{eur(yt['fees_eur_cents'])}</b> &nbsp; Payouts received: <b>{eur(yt['income_eur_cents'])}</b>
&nbsp; Net: <b>{eur(yt['net_eur_cents'])}</b></p>
<h2>By category</h2><table><tr><th>Category</th><th class=n>Lines</th><th class=n>USD</th><th class=n>EUR</th></tr>
{cat_rows}</table>
<h2>By firm (EUR, in minus out)</h2><table>{firm_rows}</table>
<h2>By month (EUR, in minus out)</h2><table>{month_rows}</table>
<h2>Still open</h2>
<p>Unconfirmed payments dated {year}:</p>{lst(pr['unconfirmed'], 'unconfirmed payments')}
<p>Confirmed payments without a receipt:</p>{lst(pr['no_receipt'], 'payments without a receipt')}
<p>Payments waiting for an ECB rate:</p>{lst(pr['pending_fx'], 'pending rates')}
<p>Inbox items not decided yet (all years): {pr['inbox_open']}</p>
</body></html>"""


def bundle(db, year: int) -> bytes:
    buf = io.BytesIO()
    rows = rows_for_year(db, year)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"books_{year}.csv", csv_bytes(rows, "std"))
        z.writestr(f"books_{year}_excel_de.csv", csv_bytes(rows, "de"))
        z.writestr(f"crypto_{year}.csv", crypto_csv(crypto_rows(db, year), "std"))
        z.writestr(f"summary_{year}.html", summary_html(db, year))
        seen = set()
        for r in DB.rows(db.execute(
                "SELECT DISTINCT r.id, r.filename, pr.payment_id FROM receipts r JOIN payment_receipts pr ON "
                "pr.receipt_id=r.id JOIN payments p ON p.id=pr.payment_id WHERE p.status='confirmed' AND p.paid_on >= ? "
                "AND p.paid_on < ?", (f"{year}-01-01", f"{year + 1}-01-01"))):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            try:
                path, rec = receipts.path_of(db, r["id"])
                z.write(path, f"receipts/payment{r['payment_id']}_{rec['filename']}")
            except (KeyError, OSError):
                continue
    return buf.getvalue()
