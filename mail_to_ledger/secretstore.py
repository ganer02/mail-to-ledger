"""Secrets: from the environment, from a file, or from the OS keyring, in that order. Never from the repo, the
database, a log or a backup.

Each secret has one environment variable `M2L_<NAME>` and a file variant `M2L_<NAME>_FILE` (the Docker / Compose
secrets pattern: the variable names a file whose content is the secret).

  1. `M2L_<NAME>`        set and not empty: that value.
  2. `M2L_<NAME>_FILE`   set: the file's content (trailing newline stripped). A missing or unreadable file gives
                         NOTHING; it does not fall through to the keyring, because explicit configuration wins.
  3. the OS keyring      (Windows Credential Manager, macOS Keychain, Secret Service), under the service
                         "mail-to-ledger", only if a usable backend exists and `M2L_KEYRING` is not "0".

A secret from the environment or a file is READ-ONLY: `put` returns False and changes nothing. That matters for the
Google token, which is refreshed every hour: in a container the refreshed access token lives in the process only,
and the refresh token from the environment keeps working.

No function here ever returns or logs a value except `get`.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

SERVICE = "mail-to-ledger"
GOOGLE_TOKEN = "google_token"
BACKUP_PASS = "backup_passphrase"
TELEGRAM_TOKEN = "telegram_token"
TELEGRAM_CHAT_ID = "telegram_chat_id"
ANTHROPIC_KEY = "anthropic_api_key"
WEBHOOK_SECRET = "webhook_secret"

ENV = {
    GOOGLE_TOKEN: "M2L_GOOGLE_TOKEN",
    BACKUP_PASS: "M2L_BACKUP_PASSPHRASE",
    TELEGRAM_TOKEN: "M2L_TELEGRAM_TOKEN",
    TELEGRAM_CHAT_ID: "M2L_TELEGRAM_CHAT_ID",
    ANTHROPIC_KEY: "M2L_ANTHROPIC_API_KEY",  # gitleaks:allow (a variable name, not a key)
    WEBHOOK_SECRET: "M2L_WEBHOOK_SECRET",  # gitleaks:allow (a variable name, not a secret)
}


def _keyring():
    """The keyring module when a real backend is usable, else None."""
    if os.environ.get("M2L_KEYRING") == "0":
        return None
    try:
        import keyring
        backend = keyring.get_keyring()
    except Exception:
        return None
    mod = type(backend).__module__ or ""
    if mod.startswith("keyring.backends.fail") or mod.startswith("keyring.backends.null"):
        return None
    return keyring


def _env_name(name: str) -> str:
    try:
        return ENV[name]
    except KeyError:
        raise KeyError(f"unknown secret {name!r}") from None


def source(name: str) -> str:
    """Where `get(name)` would read from: "env", "file", "keyring" or "none"."""
    var = _env_name(name)
    if os.environ.get(var):
        return "env"
    if os.environ.get(var + "_FILE"):
        return "file"
    kr = _keyring()
    if kr is not None:
        try:
            if kr.get_password(SERVICE, name):
                return "keyring"
        except Exception:
            pass
    return "none"


def _read_file(path: str) -> Optional[str]:
    try:
        v = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except OSError:
        return None
    return v or None


def get(name: str) -> Optional[str]:
    var = _env_name(name)
    v = os.environ.get(var)
    if v:
        return v
    fp = os.environ.get(var + "_FILE")
    if fp:
        return _read_file(fp)
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(SERVICE, name) or None
    except Exception:
        return None


def writable(name: str) -> bool:
    var = _env_name(name)
    if os.environ.get(var) or os.environ.get(var + "_FILE"):
        return False
    return _keyring() is not None


def put(name: str, value: str) -> bool:
    """Store in the keyring. False (and nothing changed) when the secret comes from the environment or a file, or
    when there is no keyring. Never raises."""
    if not writable(name):
        log.info("secret %s is read-only here (%s); not stored", name, source(name))
        return False
    try:
        _keyring().set_password(SERVICE, name, value)
        return True
    except Exception as e:
        log.warning("secret %s: the keyring write failed (%s)", name, type(e).__name__)
        return False


def delete(name: str) -> bool:
    _env_name(name)
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.delete_password(SERVICE, name)
        return True
    except Exception:
        return False


def describe() -> list[dict]:
    """One row per secret: its variables, where it comes from, whether it is set and writable. Never a value."""
    out = []
    for name, var in ENV.items():
        src = source(name)
        detail = ""
        if src == "file":
            fp = os.environ.get(var + "_FILE") or ""
            detail = "file readable" if _read_file(fp) is not None else "file missing or empty"
        out.append({"name": name, "env": var, "file_env": var + "_FILE", "source": src,
                    "set": get(name) is not None, "writable": writable(name), "detail": detail})
    return out


def backend_name() -> str:
    kr = _keyring()
    if kr is None:
        return "none"
    try:
        return type(kr.get_keyring()).__name__
    except Exception:
        return "none"


def selftest() -> dict:
    """Can the keyring store and read back a value? Uses a throwaway entry and always removes it."""
    kr = _keyring()
    if kr is None:
        return {"keyring": "none", "ok": None}
    probe = "selftest"
    try:
        kr.set_password(SERVICE, probe, "ok")
        ok = kr.get_password(SERVICE, probe) == "ok"
    except Exception as e:
        return {"keyring": backend_name(), "ok": False, "error": type(e).__name__}
    finally:
        try:
            kr.delete_password(SERVICE, probe)
        except Exception:
            pass
    return {"keyring": backend_name(), "ok": ok}
