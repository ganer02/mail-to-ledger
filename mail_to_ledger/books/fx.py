"""The ECB's euro reference rates: how many US dollars one euro buys, per business day.

The books keep every amount as paid and add the EUR value at the rate of the payment's date. The ECB publishes
around 16:00 CET on TARGET business days only, so a weekend or holiday payment uses the latest EARLIER rate, and the
rate date is stored beside the rate, so the export shows which day's rate was applied. A payment dated today before
publication is `pending` and resolved by the evening job.

Sources (free, no key): the full history once (eurofxref-hist.zip, a CSV with one column per currency), then the
daily XML.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date, datetime, time, timedelta
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from .. import db as DB

HIST_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
NINETY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
BERLIN = ZoneInfo("Europe/Berlin")
PUBLISHED_BY = time(16, 30)                 # Berlin; the ECB says "around 16:00 CET"


def _http_get(url: str) -> bytes:
    import requests
    r = requests.get(url, timeout=30, headers={"User-Agent": "mail-to-ledger (personal bookkeeping)"})
    r.raise_for_status()
    return r.content


def parse_hist_zip(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        text = z.read(name).decode("utf-8-sig")
    out = {}
    rd = csv.DictReader(io.StringIO(text))
    for row in rd:
        d = (row.get("Date") or "").strip()
        v = (row.get("USD") or "").strip()
        if d and v and v.upper() != "N/A":
            out[d] = v
    return out


def parse_xml(data: bytes) -> dict[str, str]:
    """Both the daily and the 90-day XML: <Cube time='YYYY-MM-DD'> ... <Cube currency='USD' rate='1.0812'/>."""
    text = data.decode("utf-8", errors="replace")
    out = {}
    for m in re.finditer(r"<Cube\s+time=['\"](\d{4}-\d{2}-\d{2})['\"]\s*>(.*?)</Cube>\s*(?=<Cube\s+time|</Cube>)",
                         text, flags=re.S):
        u = re.search(r"currency=['\"]USD['\"]\s+rate=['\"]([\d.]+)['\"]", m.group(2))
        if u:
            out[m.group(1)] = u.group(1)
    if not out:                              # a simpler single-day shape
        t = re.search(r"time=['\"](\d{4}-\d{2}-\d{2})['\"]", text)
        u = re.search(r"currency=['\"]USD['\"]\s+rate=['\"]([\d.]+)['\"]", text)
        if t and u:
            out[t.group(1)] = u.group(1)
    return out


def store(db, rates: dict[str, str], source: str) -> int:
    n = 0
    now = DB.now_utc()
    with DB.tx(db):
        for d, v in rates.items():
            cur = db.execute("INSERT INTO fx_rates(rate_date, usd_per_eur, source, fetched_at) VALUES (?,?,?,?) "
                             "ON CONFLICT(rate_date) DO NOTHING", (d, v, source, now))
            n += cur.rowcount
        DB.put_setting(db, "fx_last_fetch_at", now)
    return n


def refresh(db, get: Callable[[str], bytes] = _http_get) -> dict:
    """The history once (when the table is nearly empty), else the 90-day file (it also fills missed days)."""
    have = db.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0]
    if have < 100:
        n = store(db, parse_hist_zip(get(HIST_URL)), "ecb-hist")
    else:
        n = store(db, parse_xml(get(NINETY_URL)), "ecb-90d")
    newest = db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0]
    return {"added": n, "newest": newest}


def rate_for(db, day: str, now: Optional[datetime] = None) -> Optional[tuple[str, str]]:
    """(usd_per_eur, rate_date) for a payment dated `day`, or None while it is pending.

    The latest rate on or before the day. If the table's newest rate is OLDER than the day, the day may simply not
    have been published yet: that is final only once a fetch ran after the day's publication time (then the day was
    a holiday or weekend and the earlier rate is right); before that it is pending."""
    r = db.execute("SELECT rate_date, usd_per_eur FROM fx_rates WHERE rate_date <= ? ORDER BY rate_date DESC LIMIT 1",
                   (day,)).fetchone()
    if r is None:
        return None
    if r["rate_date"] == day:
        return r["usd_per_eur"], r["rate_date"]
    newest = db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0]
    if newest and newest > day:
        return r["usd_per_eur"], r["rate_date"]
    # the newest known rate is before `day`: was the day's rate due by the last fetch?
    fetched = DB.get_setting(db, "fx_last_fetch_at")
    if not fetched:
        return None
    fetched_b = datetime.fromisoformat(fetched).astimezone(BERLIN)
    due = datetime.combine(date.fromisoformat(day), PUBLISHED_BY, tzinfo=BERLIN)
    if date.fromisoformat(day).weekday() >= 5:      # Sat/Sun: never a rate, Friday's is final at once
        return r["usd_per_eur"], r["rate_date"]
    if fetched_b >= due:
        return r["usd_per_eur"], r["rate_date"]
    return None


def berlin_today(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(BERLIN)).astimezone(BERLIN).date().isoformat()


def stale_days(db) -> Optional[int]:
    newest = db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0]
    if not newest:
        return None
    return (date.fromisoformat(berlin_today()) - date.fromisoformat(newest)).days


def previous_business_day(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d
