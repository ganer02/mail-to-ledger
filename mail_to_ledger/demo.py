"""The demo mode: the app with the invented sample mails, offline, in a throwaway database.

`python -m mail_to_ledger demo` loads the 29 sample mails (mail_to_ledger/samples/mail) through the real ingest path,
with a fake Gmail transport instead of Google, into a fresh database marked as a demo. Every date is moved by the
same whole number of weeks so the newest mail lies in the last week: the inbox, the alerts and the books then look
current, and weekdays stay weekdays (the ECB rate logic depends on them). The bundled rates
(samples/ecb_rates_sample.csv) are INVENTED, not ECB data, and are shifted the same way.

Offline by construction: no scheduler, no Gmail, no Telegram, no backup, no keyring, and the ECB refresh answers
"demo: offline". The login passphrase is fixed and printed. The demo refuses a data dir that holds a real database,
and `serve` on a demo database shows the DEMO banner.
"""
from __future__ import annotations

import base64
import os
import re
from datetime import date, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Optional

from . import auth, paths
from . import db as DB

PASSPHRASE = "demo-ledger-2025"
SAMPLES = Path(__file__).resolve().parent / "samples"
DEMO_ENV = {"M2L_DEMO": "1", "M2L_SCHEDULER": "0", "M2L_TELEGRAM_OFF": "1", "M2L_KEYRING": "0", "M2L_AI": "0"}
_DATE_RE = re.compile(rb"^Date: (.+)$", re.M)


class NotADemoDatabase(RuntimeError):
    pass


def is_demo(db) -> bool:
    return bool(DB.get_setting(db, "demo", False))


def active() -> bool:
    return os.environ.get("M2L_DEMO") == "1"


def sample_mails() -> dict[str, bytes]:
    return {p.stem: p.read_bytes() for p in sorted((SAMPLES / "mail").glob("*.eml"))}


def sample_rates() -> dict[str, str]:
    out = {}
    for line in (SAMPLES / "ecb_rates_sample.csv").read_text(encoding="ascii").splitlines():
        if line and not line.startswith(("#", "date")):
            d, r = line.split(",")
            out[d] = r
    return out


def _mail_date(raw: bytes) -> datetime:
    return parsedate_to_datetime(_DATE_RE.search(raw).group(1).decode("ascii").strip())


def shift_days(mails: dict[str, bytes], today: date) -> int:
    """Whole weeks that move the newest mail into the week before today."""
    newest = max(_mail_date(r) for r in mails.values()).date()
    return 7 * ((today - timedelta(days=1) - newest).days // 7)


def shifted(raw: bytes, days: int) -> bytes:
    m = _DATE_RE.search(raw)
    new = format_datetime(_mail_date(raw) + timedelta(days=days)).encode("ascii")
    return raw[:m.start(1)] + new + raw[m.end(1):]


class _Transport:
    """A stand-in for Gmail: one label holding the sample mails."""
    def __init__(self, mails: dict[str, bytes]):
        self.mails = mails

    def __call__(self, url: str, params: dict) -> dict:
        from .mail import gmail, ingest
        path = url.removeprefix(gmail.BASE)
        if path == "/labels":
            return {"labels": [{"id": "DEMO", "name": ingest.LABEL}]}
        if path == "/profile":
            return {"historyId": "1"}
        if path == "/messages":
            return {"messages": [{"id": i} for i in self.mails]}
        if path == "/history":
            return {"historyId": "1"}
        mid = path.split("/")[-1]
        ms = int(_mail_date(self.mails[mid]).timestamp() * 1000)
        return {"id": mid, "threadId": "t-" + mid, "internalDate": str(ms), "historyId": "1", "labelIds": ["DEMO"],
                "raw": base64.urlsafe_b64encode(self.mails[mid]).decode("ascii").rstrip("=")}


def prepare(today: Optional[date] = None) -> dict:
    """Make the data dir a demo: load the samples into a fresh database, or reuse an existing demo database.
    Raises NotADemoDatabase for a data dir that holds a real one."""
    today = today or date.today()
    existed = paths.db_path().exists()
    paths.ensure_dirs()
    DB.migrate()
    with DB.session() as db:
        if existed and not is_demo(db):
            raise NotADemoDatabase(f"{paths.db_path()} is not a demo database: point M2L_DATA_DIR at an empty folder")
        if existed:
            return {"loaded": False, "data_dir": str(paths.data_dir())}
        with DB.tx(db):
            DB.put_setting(db, "demo", True)
        mails = sample_mails()
        days = shift_days(mails, today)
        from .books import fx, ledger
        rates = {(date.fromisoformat(d) + timedelta(days=days)).isoformat(): r for d, r in sample_rates().items()}
        rates = {d: r for d, r in rates.items() if d < today.isoformat()}
        fx.store(db, rates, "demo (invented sample rates)")
        DB.put_setting(db, "fx_last_fetch_at", f"{today.isoformat()}T15:00:00+00:00")
        from .mail import ingest
        res = ingest.sync(db, transport=_Transport({k: shifted(v, days) for k, v in mails.items()}))
        ledger.resolve_pending(db)
        from .notify import alerts
        alerts.evaluate(db, today)
    auth.set_passphrase(PASSPHRASE)
    return {"loaded": True, "mails": res.get("new"), "shift_days": days, "rates": len(rates),
            "data_dir": str(paths.data_dir())}
