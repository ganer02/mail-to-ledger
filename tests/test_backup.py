"""The Drive backup: encryption round trip, a wrong passphrase, retention, restore."""
from __future__ import annotations

import os
from datetime import date

import pytest

from mail_to_ledger import db as DB
from mail_to_ledger.backup import crypto, job
from mail_to_ledger.books import receipts


def test_round_trip_and_tamper():
    data = os.urandom(9 * 1024 * 1024 + 123)          # three chunks
    blob = crypto.encrypt_bytes(data, "a long backup passphrase")
    assert crypto.decrypt_bytes(blob, "a long backup passphrase") == data
    with pytest.raises(crypto.BadBackup):
        crypto.decrypt_bytes(blob, "the wrong passphrase!!")
    with pytest.raises(crypto.BadBackup):
        crypto.decrypt_bytes(blob[: len(blob) // 2], "a long backup passphrase")     # cut short


class FakeDrive:
    def __init__(self):
        self.files, self.n = {}, 0

    def upload(self, name, data, existing_id=None):
        fid = existing_id or f"id{self.n}"
        self.n += 1
        self.files[fid] = (name, data)
        return fid

    def list(self):
        return [{"id": k, "name": v[0]} for k, v in self.files.items()]

    def download(self, fid):
        return self.files[fid][1]

    def delete(self, fid):
        self.files.pop(fid, None)


def test_backup_and_restore(env, tmp_path):
    db = env["db"]
    with DB.tx(db):
        receipts.save(db, b"%PDF-1.4 a receipt", kind="upload", filename="r.pdf", mime="application/pdf")
    d = FakeDrive()
    res = job.run(db, drive=d, passphrase="a long backup passphrase", today=date(2025, 6, 2))
    assert res["ok"] and res["files"] == 2
    res2 = job.run(db, drive=d, passphrase="a long backup passphrase", today=date(2025, 6, 2))
    assert res2["files"] == 1                                  # the receipt is not uploaded twice
    names = {v[0] for v in d.files.values()}
    assert "db-20250602.m2l" in names and "manifest.m2l" in names
    assert not any(b"%PDF-1.4 a receipt" in v[1] for v in d.files.values())       # nothing in the clear
    out = tmp_path / "restore"
    r = job.restore(d, "a long backup passphrase", out)
    assert r["receipts"] == 1 and (out / "db" / "ledger.sqlite").exists()
    import sqlite3
    c = sqlite3.connect(out / "db" / "ledger.sqlite")
    assert c.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    c.close()


def test_retention(env):
    db = env["db"]
    d = FakeDrive()
    with DB.tx(db):
        for i in range(60):
            day = date.fromordinal(date(2025, 4, 1).toordinal() + i)
            fid = d.upload(f"db-{day.strftime('%Y%m%d')}.m2l", b"x")
            db.execute("INSERT INTO drive_files(name, drive_id, kind) VALUES (?,?,'db')",
                       (f"db-{day.strftime('%Y%m%d')}.m2l", fid))
    n = job.prune(db, d, today=date(2025, 5, 30))
    left = sorted(v[0] for v in d.files.values())
    assert "db-20250401.m2l" in left and "db-20250501.m2l" in left                  # monthly firsts kept
    assert "db-20250415.m2l" not in left and n > 0
    assert "db-20250530.m2l" in left and "db-20250501.m2l" in left
