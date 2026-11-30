"""Payments, receipts, FX, the year's export."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from .. import db as DB
from ..books import export, fx, ledger, receipts

router = APIRouter()


@router.get("/api/payments")
def payments(year: Optional[int] = None, status: Optional[str] = None):
    q, args = "SELECT id FROM payments WHERE 1=1", []
    if year:
        q += " AND paid_on >= ? AND paid_on < ?"
        args += [f"{year}-01-01", f"{year + 1}-01-01"]
    if status:
        q += " AND status=?"
        args.append(status)
    q += " ORDER BY paid_on DESC, id DESC"
    with DB.session() as db:
        return [ledger.payment(db, r[0]) for r in db.execute(q, args).fetchall()]


class LineIn(BaseModel):
    category: str
    amount: Optional[str] = None
    purchase_id: Optional[int] = None
    account_id: Optional[int] = None
    description: Optional[str] = None


class PaymentIn(BaseModel):
    direction: str
    paid_on: str
    method: str
    currency: str = "USD"
    amount: str
    lines: list[LineIn]
    event_on: Optional[str] = None
    counterparty_firm: Optional[str] = None
    reference: Optional[str] = None
    method_detail: Optional[dict] = None
    crypto: Optional[dict] = None
    eur_actual: Optional[str] = None
    note: Optional[str] = None
    confirm: bool = True
    receipt_ids: list[int] = []


@router.post("/api/payments")
def create_payment(body: PaymentIn):
    with DB.session() as db:
        try:
            with DB.tx(db):
                pid = ledger.create_payment(
                    db, direction=body.direction, paid_on=body.paid_on, method=body.method, currency=body.currency,
                    amount=body.amount, lines=[l.model_dump() for l in body.lines], event_on=body.event_on,
                    counterparty_firm=body.counterparty_firm, reference=body.reference,
                    method_detail=body.method_detail, crypto=body.crypto, eur_actual=body.eur_actual,
                    status="confirmed" if body.confirm else "proposed", source="manual", note=body.note)
                for rid in body.receipt_ids:
                    receipts.attach(db, pid, rid)
        except (ledger.LedgerError, ValueError) as e:
            raise HTTPException(400, str(e))
        return ledger.payment(db, pid)


@router.patch("/api/payments/{pid}")
def edit_payment(pid: int, body: dict):
    with DB.session() as db:
        try:
            with DB.tx(db):
                ledger.edit(db, pid, body)
        except KeyError:
            raise HTTPException(404, "no such payment")
        except ledger.LedgerError as e:
            raise HTTPException(400, str(e))
        return ledger.payment(db, pid)


@router.post("/api/payments/{pid}/confirm")
def confirm_payment(pid: int):
    with DB.session() as db:
        try:
            with DB.tx(db):
                ledger.confirm(db, pid)
        except KeyError:
            raise HTTPException(404, "no such payment")
        except ledger.LedgerError as e:
            raise HTTPException(400, str(e))
        return ledger.payment(db, pid)


class VoidIn(BaseModel):
    reason: str


@router.post("/api/payments/{pid}/void")
def void_payment(pid: int, body: VoidIn):
    with DB.session() as db:
        try:
            with DB.tx(db):
                ledger.void(db, pid, body.reason)
        except KeyError:
            raise HTTPException(404, "no such payment")
        except ledger.LedgerError as e:
            raise HTTPException(400, str(e))
        return ledger.payment(db, pid)


@router.post("/api/payments/{pid}/receipts/{rid}")
def attach_receipt(pid: int, rid: int):
    with DB.session() as db:
        with DB.tx(db):
            receipts.attach(db, pid, rid)
        return ledger.payment(db, pid)


@router.post("/api/receipts")
async def upload_receipt(file: UploadFile = File(...), year: Optional[str] = Form(None)):
    data = await file.read()
    with DB.session() as db:
        try:
            with DB.tx(db):
                rid = receipts.save(db, data, kind="upload", filename=file.filename, mime=file.content_type, year=year)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": rid}


@router.get("/api/receipts/{rid}")
def get_receipt(rid: int):
    with DB.session() as db:
        try:
            path, rec = receipts.path_of(db, rid)
        except KeyError:
            raise HTTPException(404, "no such receipt")
    return FileResponse(path, media_type=rec["mime"], filename=rec["filename"],
                        headers={"Content-Disposition": f'attachment; filename="{rec["filename"]}"'})


@router.get("/api/fx/{day}")
def fx_for(day: str):
    with DB.session() as db:
        got = fx.rate_for(db, day)
        return {"day": day, "usd_per_eur": got[0] if got else None, "rate_date": got[1] if got else None,
                "pending": got is None}


@router.post("/api/fx/refresh")
def fx_refresh():
    from .. import demo
    with DB.session() as db:
        if demo.active() or demo.is_demo(db):
            raise HTTPException(409, "demo: offline, the bundled sample rates are all there is")
        try:
            res = fx.refresh(db)
        except Exception as e:
            raise HTTPException(502, f"ECB fetch failed: {e}")
        res["resolved"] = ledger.resolve_pending(db)
        return res


@router.get("/api/books/{year}")
def year_view(year: int):
    with DB.session() as db:
        return {"totals": ledger.year_totals(db, year), "problems": export.problems(db, year)}


@router.get("/api/export/{year}.csv")
def export_csv(year: int, variant: str = "std"):
    if variant not in ("std", "de"):
        raise HTTPException(400, "variant is std or de")
    with DB.session() as db:
        data = export.csv_bytes(export.rows_for_year(db, year), variant)
    name = f"books_{year}{'_excel_de' if variant == 'de' else ''}.csv"
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/export/{year}/crypto.csv")
def export_crypto(year: int, variant: str = "std"):
    with DB.session() as db:
        data = export.crypto_csv(export.crypto_rows(db, year), variant)
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="crypto_{year}.csv"'})


@router.get("/api/export/{year}/summary.html")
def export_summary(year: int):
    with DB.session() as db:
        return HTMLResponse(export.summary_html(db, year))


@router.get("/api/export/{year}/bundle.zip")
def export_bundle(year: int):
    with DB.session() as db:
        data = export.bundle(db, year)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="books_{year}.zip"'})
