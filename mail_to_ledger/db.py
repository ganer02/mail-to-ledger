"""The app's own database: one SQLite file, WAL, migrations by `PRAGMA user_version`.

MONEY IS INTEGER CENTS. A tax export that sums floats is off by a cent somewhere, and a cent that cannot be explained
is a line an accountant asks about. Coin amounts and FX rates are decimal TEXT for the same reason.

TIMES ARE UTC ISO TEXT, except the business dates (`paid_on`, `ordered_on`, `rate_date`, ...), which are calendar
dates in Berlin time, because that is the day the payment shows on a statement and the year it is taxed in.

One connection per call. FastAPI runs sync routes on a thread pool and the scheduler has its own thread, so a shared
connection would need its own locking anyway; WAL lets readers run beside the one writer, and `WRITE_LOCK` keeps two
writers in this process from queueing on SQLite's busy timeout.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from . import paths

WRITE_LOCK = threading.RLock()

MIGRATIONS: list[str] = [
    # ── 1: the whole schema ─────────────────────────────────────────────────────────────────────────────────────
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT);
    CREATE TABLE audit_log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT, tbl TEXT, row_id INTEGER,
        action TEXT NOT NULL, before_json TEXT, after_json TEXT);
    CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, created_at TEXT, last_seen_at TEXT, expires_at TEXT);
    CREATE TABLE login_attempts (id INTEGER PRIMARY KEY, at TEXT NOT NULL, ok INTEGER NOT NULL);
    CREATE TABLE job_runs (name TEXT PRIMARY KEY, last_start TEXT, last_ok TEXT, last_error TEXT,
        last_error_at TEXT, last_duration_s REAL);

    -- THE REGISTER. A purchase is one order at a firm. It becomes an evaluation account, which on passing becomes a
    -- funded account under a NEW login (parent_account_id points back), and so on until the chain ends.
    CREATE TABLE purchases (id INTEGER PRIMARY KEY, firm_key TEXT NOT NULL, product_key TEXT, size_usd REAL,
        order_ref TEXT, ordered_on TEXT, status TEXT NOT NULL DEFAULT 'ordered',
        source TEXT, source_ref TEXT, note TEXT, created_at TEXT, updated_at TEXT);
    CREATE TABLE accounts (id INTEGER PRIMARY KEY, purchase_id INTEGER REFERENCES purchases(id),
        parent_account_id INTEGER REFERENCES accounts(id), firm_key TEXT NOT NULL, server TEXT, login TEXT,
        phase TEXT NOT NULL DEFAULT 'evaluation', state TEXT NOT NULL DEFAULT 'awaiting_credentials',
        size_usd REAL, opened_on TEXT, ended_on TEXT, end_reason TEXT, label TEXT, note TEXT,
        created_at TEXT, updated_at TEXT);
    CREATE UNIQUE INDEX accounts_login ON accounts(firm_key, login) WHERE login IS NOT NULL;
    CREATE TABLE account_events (id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
        kind TEXT NOT NULL, occurred_at TEXT, source TEXT, source_ref TEXT, detail_json TEXT, created_at TEXT);

    -- THE BOOKS. A payment is money that moved; its lines say what it was for and always sum to it.
    CREATE TABLE payments (id INTEGER PRIMARY KEY, direction TEXT NOT NULL CHECK (direction IN ('out','in')),
        paid_on TEXT NOT NULL, event_on TEXT, method TEXT NOT NULL, currency TEXT NOT NULL, amount_orig TEXT NOT NULL,
        usd_cents INTEGER, fx_usd_per_eur TEXT, fx_rate_date TEXT, fx_source TEXT, eur_cents_ecb INTEGER,
        eur_cents_actual INTEGER, counterparty_firm TEXT, reference TEXT, method_detail_json TEXT,
        status TEXT NOT NULL DEFAULT 'proposed', void_reason TEXT, source TEXT, source_ref TEXT, note TEXT,
        confirmed_at TEXT, created_at TEXT, updated_at TEXT);
    CREATE INDEX payments_paid_on ON payments(paid_on);
    -- amount_cents is in the payment's own currency for USD/EUR payments, and in USD for coin payments (the coin's
    -- USD value at the time); usd_cents is the same line in USD, NULL while an EUR payment's rate is pending.
    CREATE TABLE payment_lines (id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES payments(id),
        category TEXT NOT NULL, amount_cents INTEGER NOT NULL, usd_cents INTEGER,
        purchase_id INTEGER REFERENCES purchases(id),
        account_id INTEGER REFERENCES accounts(id), description TEXT);
    CREATE TABLE crypto_legs (id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES payments(id),
        coin TEXT NOT NULL, amount TEXT NOT NULL, coin_usd_rate TEXT, rate_source TEXT, network TEXT,
        wallet_label TEXT, wallet_address TEXT, tx_hash TEXT, network_fee TEXT);
    CREATE TABLE receipts (id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, filename TEXT,
        mime TEXT, bytes INTEGER, rel_path TEXT NOT NULL, gmail_msg_id TEXT, created_at TEXT);
    CREATE TABLE payment_receipts (payment_id INTEGER NOT NULL REFERENCES payments(id),
        receipt_id INTEGER NOT NULL REFERENCES receipts(id), PRIMARY KEY (payment_id, receipt_id));
    CREATE TABLE fx_rates (rate_date TEXT PRIMARY KEY, usd_per_eur TEXT NOT NULL, source TEXT, fetched_at TEXT);

    -- EMAIL: metadata and a redacted snippet only. Bodies are never stored.
    CREATE TABLE email_messages (gmail_id TEXT PRIMARY KEY, thread_id TEXT, internal_at TEXT, from_addr TEXT,
        from_domain TEXT, subject TEXT, snippet_redacted TEXT, password_like INTEGER DEFAULT 0, kind_guess TEXT,
        firm_guess TEXT, parser TEXT, confidence REAL, extracted_json TEXT, status TEXT NOT NULL DEFAULT 'new',
        error TEXT, fetched_at TEXT);
    CREATE TABLE email_sync (id INTEGER PRIMARY KEY CHECK (id = 1), label_name TEXT, label_id TEXT,
        last_history_id TEXT, backfill_page_token TEXT, backfill_done_at TEXT, backfill_count INTEGER DEFAULT 0,
        last_sync_at TEXT, token_ok_at TEXT, token_error TEXT);

    -- THE INBOX: everything the app found and the operator has not decided on. Unique per source, so a
    -- re-sync or a re-read never makes the same proposal twice.
    CREATE TABLE proposals (id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_ref TEXT NOT NULL,
        kind TEXT NOT NULL, summary TEXT, payload_json TEXT NOT NULL, confidence REAL,
        status TEXT NOT NULL DEFAULT 'open', snooze_until TEXT, decided_at TEXT, result_tbl TEXT, result_id INTEGER,
        created_at TEXT, UNIQUE (source, source_ref, kind));

    -- ALERTS, TELEGRAM, BACKUP.
    CREATE TABLE alerts (key TEXT PRIMARY KEY, kind TEXT NOT NULL, severity TEXT NOT NULL, title TEXT, body TEXT,
        first_seen_at TEXT, last_seen_at TEXT, resolved_at TEXT, acked_at TEXT, last_sent_at TEXT,
        sent_count INTEGER DEFAULT 0, payload_json TEXT);
    CREATE TABLE telegram_log (id INTEGER PRIMARY KEY, at TEXT, kind TEXT, ok INTEGER, http_status INTEGER,
        error TEXT, alert_keys_json TEXT);
    CREATE TABLE backup_runs (id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, ok INTEGER, bytes INTEGER,
        files INTEGER, error TEXT);
    CREATE TABLE drive_files (name TEXT PRIMARY KEY, drive_id TEXT, kind TEXT, sha256 TEXT, uploaded_at TEXT);
    """,
    # ── 2: the AI tiers. One row per model call: what it cost and whether its answer passed the checks ────────────
    """
    CREATE TABLE ai_runs (id INTEGER PRIMARY KEY, gmail_id TEXT NOT NULL, tier TEXT NOT NULL, model TEXT, at TEXT,
        input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, stop_reason TEXT, ok INTEGER NOT NULL DEFAULT 0,
        problems_json TEXT, result_json TEXT, error TEXT);
    CREATE INDEX ai_runs_gmail ON ai_runs(gmail_id);
    """,
    # ── 3: the webhook inbox. One row per accepted POST: its signature (replay guard) and what it became ─────────
    """
    CREATE TABLE webhook_events (id INTEGER PRIMARY KEY, at TEXT, signature_sha TEXT NOT NULL UNIQUE, message_id TEXT,
        source_ref TEXT, content_type TEXT, bytes INTEGER, result TEXT);
    CREATE INDEX webhook_events_message ON webhook_events(message_id);
    """,
]


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(path or paths.db_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=15, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    return db


def migrate(path: Optional[Path] = None) -> int:
    """Bring the file to the newest schema. Idempotent; returns the version it is now at."""
    db = connect(path)
    try:
        ver = db.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[ver:], start=ver + 1):
            with WRITE_LOCK:
                db.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in _split(sql):
                        db.execute(stmt)
                    db.execute(f"PRAGMA user_version={i}")
                    db.execute("COMMIT")
                except Exception:
                    db.execute("ROLLBACK")
                    raise
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


def _split(sql: str) -> list[str]:
    """`executescript` commits on its own, which would leave a half-applied migration; run statement by statement."""
    out, cur = [], []
    for line in sql.splitlines():
        s = line.split("--", 1)[0] if line.strip().startswith("--") else line
        cur.append(s)
        if s.rstrip().endswith(";"):
            stmt = "\n".join(cur).strip()
            if stmt.strip(";").strip():
                out.append(stmt)
            cur = []
    rest = "\n".join(cur).strip()
    if rest:
        out.append(rest)
    return out


@contextmanager
def session(path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    db = connect(path)
    try:
        yield db
    finally:
        db.close()


@contextmanager
def tx(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One write transaction, serialised with every other writer in this process."""
    with WRITE_LOCK:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        else:
            db.execute("COMMIT")


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def one(cur) -> Optional[dict]:
    r = cur.fetchone()
    return dict(r) if r is not None else None


def audit(db: sqlite3.Connection, tbl: str, row_id: Optional[int], action: str, before=None, after=None,
          actor: str = "operator") -> None:
    db.execute("INSERT INTO audit_log(at, actor, tbl, row_id, action, before_json, after_json) VALUES (?,?,?,?,?,?,?)",
               (now_utc(), actor, tbl, row_id, action,
                None if before is None else json.dumps(before, default=str),
                None if after is None else json.dumps(after, default=str)))


def get_setting(db: sqlite3.Connection, key: str, default=None):
    r = db.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
    return default if r is None else json.loads(r[0])


def put_setting(db: sqlite3.Connection, key: str, value) -> None:
    db.execute("INSERT INTO settings(key, value_json, updated_at) VALUES (?,?,?) "
               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
               (key, json.dumps(value, default=str), now_utc()))


def job_started(db: sqlite3.Connection, name: str) -> None:
    db.execute("INSERT INTO job_runs(name, last_start) VALUES (?,?) "
               "ON CONFLICT(name) DO UPDATE SET last_start=excluded.last_start", (name, now_utc()))


def job_finished(db: sqlite3.Connection, name: str, ok: bool, error: str = "", duration_s: float = 0.0) -> None:
    if ok:
        db.execute("UPDATE job_runs SET last_ok=?, last_duration_s=? WHERE name=?", (now_utc(), duration_s, name))
    else:
        db.execute("UPDATE job_runs SET last_error=?, last_error_at=?, last_duration_s=? WHERE name=?",
                   (error[:500], now_utc(), duration_s, name))
