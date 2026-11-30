"""A small job scheduler on one thread: interval jobs and daily-at jobs (Berlin time). Jobs never overlap; a job's
failure is recorded in job_runs and never stops the others."""
from __future__ import annotations

import logging
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from . import db as DB

BERLIN = ZoneInfo("Europe/Berlin")
log = logging.getLogger("mail_to_ledger.sched")


@dataclass
class Job:
    name: str
    fn: Callable
    every_s: Optional[float] = None        # interval job
    at: Optional[str] = None               # "HH:MM" Berlin, daily
    offset_s: float = 0.0                  # interval jobs: phase within the minute, so jobs do not start together
    run_at_start: bool = False
    next_at: float = field(default=0.0)


class Scheduler:
    def __init__(self, jobs: list[Job]):
        self.jobs = jobs
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        now = time.time()
        for j in jobs:
            j.next_at = now + 5 if j.run_at_start else self._next(j, now)

    def _next(self, j: Job, now: float) -> float:
        if j.every_s:
            base = (now // 60) * 60 + j.offset_s
            nxt = base
            while nxt <= now:
                nxt += j.every_s
            return nxt
        hh, mm = (int(x) for x in j.at.split(":"))
        d = datetime.fromtimestamp(now, BERLIN)
        cand = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand.timestamp() <= now:
            cand = (d + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        return cand.timestamp()

    def run_job(self, j: Job) -> None:
        t0 = time.monotonic()
        with DB.session() as db:
            with DB.tx(db):
                DB.job_started(db, j.name)
        ok, err = True, ""
        try:
            with DB.session() as db:
                j.fn(db)
        except Exception as e:                     # recorded, the scheduler goes on
            ok, err = False, f"{type(e).__name__}: {e}"
            log.error("job %s failed: %s\n%s", j.name, err, traceback.format_exc())
        with DB.session() as db:
            with DB.tx(db):
                DB.job_finished(db, j.name, ok, err, time.monotonic() - t0)

    def loop(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            due = sorted((j for j in self.jobs if j.next_at <= now), key=lambda j: j.next_at)
            for j in due:
                self.run_job(j)
                j.next_at = self._next(j, time.time())
            nxt = min(j.next_at for j in self.jobs) if self.jobs else now + 60
            self._stop.wait(max(0.5, min(30.0, nxt - time.time())))

    def start(self) -> None:
        self._thread = threading.Thread(target=self.loop, name="m2l-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
