"""Where things are: the app's own data and its config.

THE DATA DIRECTORY IS OUTSIDE THE CODE. The books are the one thing here that cannot be rebuilt from anything else, so
the database, the receipts and any secret files live in `M2L_DATA_DIR` (default `./data`, relative to the working
directory; `/data` in the container), and the package only ever holds code and static files.
"""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"


def data_dir() -> Path:
    return Path(os.environ.get("M2L_DATA_DIR") or "data").expanduser().absolute()


def config_dir() -> Path:
    return Path(os.environ.get("M2L_CONFIG_DIR") or "config").expanduser().absolute()


def db_path() -> Path:
    return data_dir() / "db" / "ledger.sqlite"


def receipts_dir() -> Path:
    return data_dir() / "receipts"


def secrets_dir() -> Path:
    return data_dir() / "secrets"


def auth_file() -> Path:
    return data_dir() / "auth.json"


def google_client_file() -> Path:
    """The OAuth client JSON from the Google Cloud console ("Desktop app" client)."""
    return Path(os.environ.get("M2L_GOOGLE_CLIENT_FILE") or secrets_dir() / "client_secret.json")


def ensure_dirs() -> None:
    for p in (db_path().parent, receipts_dir(), secrets_dir()):
        p.mkdir(parents=True, exist_ok=True)
