from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


class NetworkBlocked(RuntimeError):
    """A test tried to leave the machine."""


def _loopback(host) -> bool:
    h = str(host or "").strip("[]").lower()
    return h in ("", "localhost", "::1") or h.startswith("127.")


def _block_network(monkeypatch) -> None:
    """No test may reach the network, whatever library it goes through (urllib, requests, google-auth, an SDK).

    Blocked at the socket: name lookups and connects to anything but loopback raise NetworkBlocked. Loopback stays
    open because asyncio on Windows builds its self-pipe with a loopback connect; FastAPI's TestClient calls the app
    in-process and opens no socket at all."""
    import socket
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def target(addr):
        return addr[0] if isinstance(addr, tuple) and addr else None

    def connect(self, addr):
        if isinstance(addr, tuple) and not _loopback(target(addr)):
            raise NetworkBlocked(f"a test tried to connect to {target(addr)}")
        return real_connect(self, addr)

    def connect_ex(self, addr):
        if isinstance(addr, tuple) and not _loopback(target(addr)):
            raise NetworkBlocked(f"a test tried to connect to {target(addr)}")
        return real_connect_ex(self, addr)

    def getaddrinfo(host, *a, **kw):
        if not _loopback(host):
            raise NetworkBlocked(f"a test tried to resolve {host}")
        return real_getaddrinfo(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch) -> dict:
    """Every test runs sealed off from this machine:

    - an in-memory keyring, so nothing reaches (or reads) a real Credential Manager / Keychain / Secret Service;
    - no M2L_* variable from the outside world, only the ones set here;
    - a fresh data dir, the repo's sample config, no scheduler, Telegram switched off;
    - no network: any name lookup or connect beyond loopback raises (see _block_network).

    Returns the fake keyring's store, {(service, name): value}."""
    store: dict = {}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, name: store.get((service, name))
    fake.set_password = lambda service, name, value: store.__setitem__((service, name), value)

    def delete_password(service, name):
        store.pop((service, name))
    fake.delete_password = delete_password
    fake.get_keyring = lambda: fake
    monkeypatch.setitem(sys.modules, "keyring", fake)

    for k in list(os.environ):
        if k.startswith("M2L_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("M2L_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("M2L_CONFIG_DIR", str(REPO / "config"))
    monkeypatch.setenv("M2L_SCHEDULER", "0")
    monkeypatch.setenv("M2L_TELEGRAM_OFF", "1")
    monkeypatch.setenv("M2L_ALLOWED_HOSTS", "testserver,ledger.example.com,.tailnet.example")

    _block_network(monkeypatch)

    try:
        from mail_to_ledger.mail import google_auth
        google_auth._CACHE.clear()
    except (ImportError, AttributeError):
        pass
    return store


@pytest.fixture
def keyring_store(isolated) -> dict:
    return isolated


@pytest.fixture
def env(tmp_path):
    """A fresh data dir with the database migrated."""
    from mail_to_ledger import db as DB
    DB.migrate()
    db = DB.connect()
    yield {"db": db, "data": tmp_path / "data", "tmp": tmp_path}
    db.close()


def add_rates(db, rates: dict):
    from mail_to_ledger.books import fx
    fx.store(db, rates, "test")


@pytest.fixture
def client(env):
    """A logged-in TestClient."""
    from fastapi.testclient import TestClient

    from mail_to_ledger import auth
    from mail_to_ledger.app import create_app
    auth.set_passphrase("correct horse battery")
    c = TestClient(create_app())
    r = c.post("/api/login", json={"passphrase": "correct horse battery"}, headers={"X-M2L": "1"})
    assert r.status_code == 200, r.text
    c.headers.update({"X-M2L": "1"})
    env["client"] = c
    return c
