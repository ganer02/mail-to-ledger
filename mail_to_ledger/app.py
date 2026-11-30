"""The web app: the API under /api and the static pages, on one port.

Bound to 127.0.0.1 by default; put HTTPS in front of it (a reverse proxy, or a private network such as a VPN) before
anything else reaches it. Only requests for a known Host are served: localhost, 127.0.0.1, and the names in
`M2L_ALLOWED_HOSTS` (comma-separated; an entry starting with a dot allows that suffix). Everything except /healthz and
the login needs a session. Requests that change something must carry the header `X-M2L: 1`, which a cross-site form
cannot send; with a SameSite=Strict cookie that closes CSRF.

DELIBERATE EXCEPTIONS for the webhook inbox, `/api/hooks/` (mail_to_ledger/webhook.py): no session and no `X-M2L`
header, because every request there carries an HMAC signature over its body and a fresh timestamp instead. The host
check still applies; `M2L_WEBHOOK_HOSTS` adds host names accepted for that path only.
"""
from __future__ import annotations

import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import auth, paths
from . import db as DB

STARTED_AT = time.time()
OPEN_PATHS = ("/healthz", "/api/login", "/api/session", "/login", "/static/", "/favicon.ico", "/api/hooks/")
HOOK_PREFIX = "/api/hooks/"


def host_of(header: str) -> str:
    """The host name of a Host header, without the port ("[::1]:8000" -> "::1")."""
    h = (header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h[1:]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def host_allowed(host: str, allowed: set) -> bool:
    if host in ("127.0.0.1", "localhost", "::1") or host in allowed:
        return True
    return any(a.startswith(".") and host.endswith(a) for a in allowed)


def create_app() -> FastAPI:
    paths.ensure_dirs()
    DB.migrate()
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        sched = None
        if os.environ.get("M2L_SCHEDULER", "1") != "0":
            from .jobs import all_jobs
            from .sched import Scheduler
            sched = Scheduler(all_jobs())
            sched.start()
        yield
        if sched:
            sched.stop()

    app = FastAPI(title="Mail to ledger", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    allowed_hosts = {h.strip().lower() for h in (os.environ.get("M2L_ALLOWED_HOSTS") or "").split(",") if h.strip()}
    hook_hosts = {h.strip().lower() for h in (os.environ.get("M2L_WEBHOOK_HOSTS") or "").split(",") if h.strip()}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        resp = await _check(request)
        if resp is None:
            resp = await call_next(request)
        # on every response, the refusals too: a cached login page once stood in for the app after logging in
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self' "
                                                   "'unsafe-inline'; frame-ancestors 'none'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def _check(request: Request):
        path = request.url.path
        allowed = allowed_hosts | hook_hosts if path.startswith(HOOK_PREFIX) else allowed_hosts
        if not host_allowed(host_of(request.headers.get("host") or ""), allowed):
            return PlainTextResponse("unknown host", status_code=421)
        if any(path == p or (p.endswith("/") and path.startswith(p)) for p in OPEN_PATHS):
            return None
        token = request.cookies.get(auth.COOKIE)
        with DB.session() as db:
            ok = auth.valid_session(db, token)
        if not ok:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "log in first"}, status_code=401)
            return FileResponse(paths.STATIC_DIR / "login.html")
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-m2l") != "1":
            return JSONResponse({"detail": "missing X-M2L header"}, status_code=403)
        return None

    from .api import alerts_api, books, core, hooks, inbox_api, register
    for mod in (core, register, books, inbox_api, alerts_api, hooks):
        app.include_router(mod.router)

    @app.get("/healthz")
    def healthz():
        """For a container healthcheck: says only whether the database answers."""
        try:
            with DB.session() as db:
                db.execute("SELECT 1").fetchone()
        except Exception:
            return PlainTextResponse("database unavailable", status_code=503)
        return PlainTextResponse("ok")

    @app.get("/")
    def index():
        return FileResponse(paths.STATIC_DIR / "index.html")

    @app.get("/login")
    def login_page():
        return FileResponse(paths.STATIC_DIR / "login.html")

    app.mount("/static", StaticFiles(directory=str(paths.STATIC_DIR)), name="static")
    return app

