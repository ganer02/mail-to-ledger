"""The webhook inbox endpoint (see mail_to_ledger.webhook for the checks and the deliberate exceptions)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from .. import db as DB
from .. import webhook

router = APIRouter()


@router.post("/api/hooks/mail")
async def hook_mail(request: Request):
    if not webhook.configured():
        raise HTTPException(404, "not found")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > webhook.MAX_BYTES:
        raise HTTPException(413, "body over 5 MB")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > webhook.MAX_BYTES:
            raise HTTPException(413, "body over 5 MB")
    headers = {k.lower(): v for k, v in request.headers.items()}
    with DB.session() as db:
        try:
            return webhook.receive(db, bytes(body), request.headers.get("content-type") or "", headers)
        except webhook.WebhookError as e:
            raise HTTPException(e.status, e.detail) from None
