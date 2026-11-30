"""The nightly backup: an encrypted DB snapshot and every receipt not yet uploaded, to Google Drive.

  db-YYYYMMDD.m2l        the database, as SQLite's own online backup made it (consistent while the app runs)
  r-<sha256>.m2l         each receipt once (receipts never change; their name is their content hash)
  manifest.m2l           which receipt files belong to which receipt row, for a restore

Kept: 30 daily and 12 monthly (the 1st of each month) database snapshots. Receipts are never deleted.
NOT backed up: the Google token, the backup passphrase and the OAuth client file (secrets live elsewhere).
Without the passphrase a backup cannot be read; the operator keeps it in their password manager too.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from .. import db as DB
from .. import paths
from .. import secretstore as SECRETS
from . import crypto

KEEP_DAILY, KEEP_MONTHLY = 30, 12


def snapshot_bytes() -> bytes:
    """A consistent copy of the live database, via sqlite3's backup API."""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "snap.sqlite"
        src = sqlite3.connect(str(paths.db_path()))
        dst = sqlite3.connect(str(out))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return out.read_bytes()


def run(db, drive=None, passphrase: Optional[str] = None, today: Optional[date] = None) -> dict:
    today = today or date.today()
    passphrase = passphrase or SECRETS.get(SECRETS.BACKUP_PASS)
    started = DB.now_utc()
    with DB.tx(db):
        cur = db.execute("INSERT INTO backup_runs(started_at, ok) VALUES (?, 0)", (started,))
        run_id = cur.lastrowid
    try:
        if not passphrase:
            raise RuntimeError("no backup passphrase: set M2L_BACKUP_PASSPHRASE (or _FILE), or run "
                               "python -m mail_to_ledger set-backup-passphrase")
        if drive is None:
            from ..mail import google_auth
            from .drive import Drive
            sess = google_auth.session()
            if sess is None:
                raise RuntimeError("Google is not authorised: python -m mail_to_ledger auth-google "
                                   "(or M2L_GOOGLE_TOKEN_FILE)")
            drive = Drive(sess)
        total, files = 0, 0
        name = f"db-{today.strftime('%Y%m%d')}.m2l"
        blob = crypto.encrypt_bytes(snapshot_bytes(), passphrase)
        prev = db.execute("SELECT drive_id FROM drive_files WHERE name=?", (name,)).fetchone()
        did = drive.upload(name, blob, prev[0] if prev else None)
        _record(db, name, did, "db", None)
        total += len(blob)
        files += 1
        known = {r[0] for r in db.execute("SELECT name FROM drive_files WHERE kind='receipt'")}
        manifest = []
        for r in DB.rows(db.execute("SELECT * FROM receipts ORDER BY id")):
            rname = f"r-{r['sha256']}.m2l"
            manifest.append({"id": r["id"], "sha256": r["sha256"], "rel_path": r["rel_path"], "file": rname,
                             "filename": r["filename"], "mime": r["mime"], "kind": r["kind"]})
            if rname in known:
                continue
            p = paths.receipts_dir() / r["rel_path"]
            if not p.exists():
                continue
            b = crypto.encrypt_bytes(p.read_bytes(), passphrase)
            _record(db, rname, drive.upload(rname, b), "receipt", r["sha256"])
            total += len(b)
            files += 1
        mb = crypto.encrypt_bytes(json.dumps({"made": started, "receipts": manifest}).encode(), passphrase)
        prev = db.execute("SELECT drive_id FROM drive_files WHERE name='manifest.m2l'").fetchone()
        _record(db, "manifest.m2l", drive.upload("manifest.m2l", mb, prev[0] if prev else None), "manifest", None)
        pruned = prune(db, drive, today)
        with DB.tx(db):
            db.execute("UPDATE backup_runs SET finished_at=?, ok=1, bytes=?, files=? WHERE id=?",
                       (DB.now_utc(), total, files, run_id))
        return {"ok": True, "bytes": total, "files": files, "pruned": pruned}
    except Exception as e:
        with DB.tx(db):
            db.execute("UPDATE backup_runs SET finished_at=?, ok=0, error=? WHERE id=?",
                       (DB.now_utc(), f"{type(e).__name__}: {e}"[:300], run_id))
        raise


def _record(db, name: str, drive_id: str, kind: str, sha: Optional[str]) -> None:
    with DB.tx(db):
        db.execute("INSERT INTO drive_files(name, drive_id, kind, sha256, uploaded_at) VALUES (?,?,?,?,?) "
                   "ON CONFLICT(name) DO UPDATE SET drive_id=excluded.drive_id, uploaded_at=excluded.uploaded_at",
                   (name, drive_id, kind, sha, DB.now_utc()))


def prune(db, drive, today: date) -> int:
    snaps = sorted(DB.rows(db.execute("SELECT * FROM drive_files WHERE kind='db'")), key=lambda r: r["name"])
    keep = set()
    days = [(r, datetime.strptime(r["name"][3:11], "%Y%m%d").date()) for r in snaps]
    for r, d in days:
        if (today - d).days < KEEP_DAILY:
            keep.add(r["name"])
    monthly = sorted({(d.year, d.month) for _, d in days})[-KEEP_MONTHLY:]
    for ym in monthly:
        firsts = [r for r, d in days if (d.year, d.month) == ym]
        keep.add(min(firsts, key=lambda r: r["name"])["name"])
    n = 0
    for r, _ in days:
        if r["name"] not in keep:
            drive.delete(r["drive_id"])
            with DB.tx(db):
                db.execute("DELETE FROM drive_files WHERE name=?", (r["name"],))
            n += 1
    return n


def restore(drive, passphrase: str, target_dir: Path, snapshot: Optional[str] = None) -> dict:
    """Download and decrypt the newest (or the named) DB snapshot and every receipt into `target_dir`."""
    target_dir = Path(target_dir)
    files = {f["name"]: f for f in drive.list()}
    dbs = sorted(n for n in files if n.startswith("db-"))
    if not dbs:
        raise RuntimeError("no database snapshot in the Drive folder")
    name = snapshot or dbs[-1]
    (target_dir / "db").mkdir(parents=True, exist_ok=True)
    (target_dir / "db" / "ledger.sqlite").write_bytes(crypto.decrypt_bytes(drive.download(files[name]["id"]),
                                                                            passphrase))
    man = json.loads(crypto.decrypt_bytes(drive.download(files["manifest.m2l"]["id"]), passphrase))
    n = 0
    for r in man["receipts"]:
        f = files.get(r["file"])
        if not f:
            continue
        p = target_dir / "receipts" / r["rel_path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(crypto.decrypt_bytes(drive.download(f["id"]), passphrase))
        n += 1
    return {"snapshot": name, "receipts": n}
