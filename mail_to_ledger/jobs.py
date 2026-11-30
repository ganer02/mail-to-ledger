"""The background jobs and their times. Run by mail_to_ledger.sched inside the web process (one process, one writer)."""
from __future__ import annotations

import logging

from .sched import Job

log = logging.getLogger(__name__)


def ecb(db):
    from .books import fx, ledger
    fx.refresh(db)
    ledger.resolve_pending(db)


def alerts_eval(db):
    from .notify import alerts, telegram
    alerts.evaluate(db)
    if telegram.configured():
        telegram.send_urgent(db)


def digest(db):
    from .notify import alerts, telegram
    from .notify import digest as D
    alerts.evaluate(db)
    if telegram.configured():
        D.send(db)


def gmail_sync(db):
    from .mail import ingest
    ingest.sync(db)


def gmail_token_check(db):
    from .mail import ingest
    ingest.token_check(db)


def backup(db):
    from .backup import job
    job.run(db)


def all_jobs() -> list[Job]:
    return [
        Job("alerts", alerts_eval, every_s=300, offset_s=50),
        Job("gmail_sync", gmail_sync, every_s=600, offset_s=20),
        Job("gmail_token_check", gmail_token_check, at="07:30"),
        Job("digest", digest, at="08:00"),
        Job("ecb_fx", ecb, at="16:45", run_at_start=True),
        Job("backup", backup, at="22:15"),
    ]
