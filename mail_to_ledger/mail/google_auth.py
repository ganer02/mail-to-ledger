"""Google OAuth for the operator's own account: Gmail READ-ONLY and Drive files this app creates.

Setup, once (README.md): a small Google Cloud project with the Gmail and Drive APIs, an External consent screen with
the two scopes below, and a "Desktop app" OAuth client whose JSON goes to `M2L_GOOGLE_CLIENT_FILE` (default
<data dir>/secrets/client_secret.json). Publish it "In production" (unverified, used only by you); left in "Testing",
Google expires the refresh token every 7 days and the 07:30 token check raises an alert.

`auth-google` runs the consent in a browser and stores the token in the keyring, or, with `--token-out`, writes it to
a file that a container reads through `M2L_GOOGLE_TOKEN_FILE`. The token JSON carries the client id, the client
secret and the refresh token, so a container needs the token only, not the client file.

`gmail.readonly` can read all mail; the limit to one label exists in this code (mail_to_ledger.mail.gmail.LabelBoundGmail),
which is why that class is the only Gmail client here and its tests pin every URL it may call.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Optional

from .. import paths
from .. import secretstore as SECRETS

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/drive.file"]
_CACHE: dict = {}          # sha256(stored token) -> Credentials, so a read-only token is not refreshed every job


def client_file() -> Path:
    return paths.google_client_file()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def authorize(token_out: Optional[Path] = None, open_browser: bool = True) -> str:
    """Run the browser consent once and keep the token: in the keyring, or in `token_out`. Returns where it went."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not client_file().exists():
        raise SystemExit(f"put the OAuth client JSON at {client_file()} first (see README.md)")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file()), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=open_browser, prompt="consent", access_type="offline")
    if token_out is not None:
        _write_private(Path(token_out), creds.to_json())
        return f"token written to {token_out}; point M2L_GOOGLE_TOKEN_FILE at it"
    if not SECRETS.put(SECRETS.GOOGLE_TOKEN, creds.to_json()):
        raise SystemExit("no writable keyring here (or M2L_GOOGLE_TOKEN is set): use auth-google --token-out <file>")
    return "token stored in the keyring"


def credentials():
    """The stored credentials, refreshed when needed, or None when not set up."""
    raw = SECRETS.get(SECRETS.GOOGLE_TOKEN)
    if not raw:
        return None
    key = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    creds = _CACHE.get(key)
    if creds is None:
        try:
            info = json.loads(raw)
        except ValueError:
            raise ValueError("the Google token is not the JSON that auth-google wrote") from None
        from google.oauth2.credentials import Credentials
        creds = Credentials.from_authorized_user_info(info, SCOPES)
        _CACHE.clear()
        _CACHE[key] = creds
    if not creds.valid:
        from google.auth.transport.requests import Request
        creds.refresh(Request())
        SECRETS.put(SECRETS.GOOGLE_TOKEN, creds.to_json())     # False for an env/file token: kept in memory only
    return creds


def session():
    """An AuthorizedSession, or None when Google is not set up here."""
    creds = credentials()
    if creds is None:
        return None
    from google.auth.transport.requests import AuthorizedSession
    return AuthorizedSession(creds)
