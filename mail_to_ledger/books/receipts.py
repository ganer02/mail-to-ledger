"""Receipt files, stored once by content hash under the data dir: receipts/<year>/<sha256>.<ext>.

A receipt is evidence, so it is kept exactly as it came (a PDF attachment, an upload). An email that is itself the
receipt gets a small text PDF made from its redacted text, so every booked payment can carry a PDF even when the firm
sent none (mail_to_ledger.mail.ingest).
"""
from __future__ import annotations

import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Optional

from .. import db as DB
from .. import paths

ALLOWED_MIME = ("application/pdf", "image/png", "image/jpeg", "image/webp", "text/plain", "message/rfc822",
                "text/csv")
MAX_BYTES = 20 * 1024 * 1024


def _ext(filename: Optional[str], mime: str) -> str:
    if filename and "." in filename:
        e = filename.rsplit(".", 1)[1].lower()
        if re.fullmatch(r"[a-z0-9]{1,5}", e):
            return e
    return (mimetypes.guess_extension(mime) or ".bin").lstrip(".")


def save(db, data: bytes, *, kind: str, filename: Optional[str], mime: Optional[str], year: Optional[str] = None,
         gmail_msg_id: Optional[str] = None) -> int:
    """Store the bytes (once) and return the receipt id."""
    if len(data) > MAX_BYTES:
        raise ValueError("a receipt is at most 20 MB")
    mime = (mime or mimetypes.guess_type(filename or "")[0] or "application/octet-stream").lower()
    if mime not in ALLOWED_MIME:
        raise ValueError(f"receipts are PDF, images, text or email; not {mime}")
    sha = hashlib.sha256(data).hexdigest()
    hit = db.execute("SELECT id FROM receipts WHERE sha256=?", (sha,)).fetchone()
    if hit:
        return hit[0]
    yr = year or DB.now_utc()[:4]
    rel = Path(yr) / f"{sha}.{_ext(filename, mime)}"
    full = paths.receipts_dir() / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    if not full.exists():
        tmp = full.with_suffix(full.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(full)
    safe_name = re.sub(r"[^\w.\- ]", "_", filename or f"receipt.{_ext(filename, mime)}")[:120]
    cur = db.execute("INSERT INTO receipts(sha256, kind, filename, mime, bytes, rel_path, gmail_msg_id, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (sha, kind, safe_name, mime, len(data), rel.as_posix(), gmail_msg_id, DB.now_utc()))
    return cur.lastrowid


def attach(db, payment_id: int, receipt_id: int) -> None:
    db.execute("INSERT OR IGNORE INTO payment_receipts(payment_id, receipt_id) VALUES (?,?)", (payment_id, receipt_id))


def path_of(db, receipt_id: int) -> tuple[Path, dict]:
    r = DB.one(db.execute("SELECT * FROM receipts WHERE id=?", (receipt_id,)))
    if r is None:
        raise KeyError(receipt_id)
    p = (paths.receipts_dir() / r["rel_path"]).resolve()
    if paths.receipts_dir().resolve() not in p.parents:
        raise KeyError(receipt_id)
    return p, r


def text_pdf(title: str, lines: list[str]) -> bytes:
    """A plain PDF of an email's redacted text, for a receipt that came as the email itself."""
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 12)
    pdf.multi_cell(0, 7, _latin(title), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Helvetica", "", 9)
    for ln in lines:
        pdf.multi_cell(0, 5, _latin(ln) or " ", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _latin(s: str) -> str:
    """The core PDF fonts are Latin-1; replace what they cannot draw rather than fail."""
    s = (s or "").replace("€", "EUR").replace("–", "-").replace("—", "-").replace("’", "'")
    return s.encode("latin-1", errors="replace").decode("latin-1")
