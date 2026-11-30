"""Lines the app must never cross, checked on its own source and on the whole repository."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PKG = REPO / "mail_to_ledger"
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "build", "dist", "data", "secrets"}
TEXT_SUFFIXES = {".py", ".js", ".html", ".css", ".md", ".yaml", ".yml", ".toml", ".txt", ".eml", ".cfg", ".ini",
                 ".example", "", ".json"}


def _src():
    for p in PKG.rglob("*.py"):
        yield p, p.read_text(encoding="utf-8")


def _code(s: str) -> str:
    s = re.sub(r'"""[\s\S]*?"""', "", s)          # docstrings may explain why
    return re.sub(r"#.*", "", s)


def _repo_files():
    for p in REPO.rglob("*"):
        if not p.is_file() or SKIP_DIRS & set(p.relative_to(REPO).parts):
            continue
        if p.suffix.lower() in TEXT_SUFFIXES or p.name in ("Dockerfile", "LICENSE", ".gitignore", ".dockerignore",
                                                          ".gitattributes"):
            yield p, p.read_bytes().decode("utf-8", errors="replace")


def test_never_polls_telegram():
    # another process may own getUpdates: a second reader would swallow its updates
    for p, s in _src():
        assert "getUpdates" not in _code(s), p


def test_no_process_is_started():
    for p, s in _src():
        for bad in ("subprocess", "os.system", "os.startfile", "Popen", "ShellExecute"):
            assert bad not in _code(s), (p, bad)


def test_gmail_scopes_are_read_only():
    from mail_to_ledger.mail import google_auth
    assert set(google_auth.SCOPES) == {"https://www.googleapis.com/auth/gmail.readonly",
                                       "https://www.googleapis.com/auth/drive.file"}


def test_keyring_only_in_the_secret_store():
    for p, s in _src():
        if p.name == "secretstore.py":
            continue
        assert not re.search(r"^\s*(import keyring|from keyring)", s, re.M), p
        assert "keyring." not in _code(s), p


def test_no_windows_specifics_in_the_package():
    reg = "win" + "reg"
    hive = "HK" + "CU"
    for p, s in _src():
        code = _code(s)
        assert reg not in code and hive not in code, p
        assert not re.search(r"[A-Za-z]:\\\\", code), p                  # no drive-letter paths


def test_only_known_hosts_in_the_package():
    allowed = {"gmail.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com", "accounts.google.com",
               "api.telegram.org", "www.ecb.europa.eu"}
    for p, s in _src():
        for host in re.findall(r"https?://([A-Za-z0-9.-]+)", s):
            assert host in allowed or host.endswith(".example"), (p, host)


def test_no_address_outside_example_domains():
    """Every e-mail address anywhere in the repository is on a reserved example domain."""
    pat = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})")
    ok = re.compile(r"(?:^|\.)(?:example|example\.com|example\.org|example\.net)$|"
                    r"^users\.noreply\.github\.com$|^anthropic\.com$", re.I)
    bad = []
    for p, s in _repo_files():
        for m in pat.finditer(s):
            if not ok.search(m.group(1)):
                bad.append(f"{p.relative_to(REPO)}: {m.group(0)}")
    assert not bad, bad


def test_tests_cannot_reach_the_network():
    """The conftest blocks the network at the socket, so no library (urllib, requests, google-auth, an SDK) gets out."""
    import socket
    import urllib.request

    import requests
    from conftest import NetworkBlocked
    with pytest.raises(NetworkBlocked):
        urllib.request.urlopen("https://www.ecb.europa.eu/", timeout=2)
    with pytest.raises(NetworkBlocked):
        requests.get("https://api.telegram.org/", timeout=2)
    s = socket.socket()
    try:
        with pytest.raises(NetworkBlocked):
            s.connect(("192.0.2.10", 443))                    # TEST-NET-1, never routable
    finally:
        s.close()
    a, b = socket.socketpair()                                # loopback stays open (asyncio needs it)
    a.close()
    b.close()


def test_a_failing_ecb_fetch_does_not_make_the_app_unhealthy(env, monkeypatch):
    """The ECB job runs at start; when it fails, /healthz (the container healthcheck) still answers 200."""
    from fastapi.testclient import TestClient

    from mail_to_ledger import jobs
    from mail_to_ledger.app import create_app
    from mail_to_ledger.sched import Scheduler
    s = Scheduler([j for j in jobs.all_jobs() if j.name == "ecb_fx"])
    s.run_job(s.jobs[0])                                      # the network is blocked: the fetch fails
    row = env["db"].execute("SELECT last_error FROM job_runs WHERE name='ecb_fx'").fetchone()
    assert row and row[0]
    assert TestClient(create_app()).get("/healthz").status_code == 200
