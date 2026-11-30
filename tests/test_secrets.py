"""Secrets from the environment, a file or the keyring; read-only where they come from outside; never shown."""
from __future__ import annotations

import json
import os
import sys
from datetime import date

import pytest

from mail_to_ledger import cli, paths
from mail_to_ledger import secretstore as SECRETS

SERVICE = "mail-to-ledger"
MARKERS = ("env-marker-7Hq", "file-marker-3Zp", "keyring-marker-9Lw")


def test_env_wins_over_file_and_keyring(tmp_path, monkeypatch, keyring_store):
    f = tmp_path / "pass.txt"
    f.write_text("file-marker-3Zp\n", encoding="utf-8")
    keyring_store[(SERVICE, SECRETS.BACKUP_PASS)] = "keyring-marker-9Lw"
    monkeypatch.setenv("M2L_BACKUP_PASSPHRASE_FILE", str(f))
    monkeypatch.setenv("M2L_BACKUP_PASSPHRASE", "env-marker-7Hq")
    assert SECRETS.get(SECRETS.BACKUP_PASS) == "env-marker-7Hq" and SECRETS.source(SECRETS.BACKUP_PASS) == "env"
    monkeypatch.delenv("M2L_BACKUP_PASSPHRASE")
    assert SECRETS.get(SECRETS.BACKUP_PASS) == "file-marker-3Zp" and SECRETS.source(SECRETS.BACKUP_PASS) == "file"
    monkeypatch.delenv("M2L_BACKUP_PASSPHRASE_FILE")
    assert SECRETS.get(SECRETS.BACKUP_PASS) == "keyring-marker-9Lw"
    assert SECRETS.source(SECRETS.BACKUP_PASS) == "keyring"


def test_file_is_read_without_its_trailing_newline(tmp_path, monkeypatch):
    f = tmp_path / "chat"
    f.write_text("-100200300\r\n", encoding="utf-8")
    monkeypatch.setenv("M2L_TELEGRAM_CHAT_ID_FILE", str(f))
    assert SECRETS.get(SECRETS.TELEGRAM_CHAT_ID) == "-100200300"


def test_missing_file_never_falls_through_to_keyring(tmp_path, monkeypatch, keyring_store):
    keyring_store[(SERVICE, SECRETS.GOOGLE_TOKEN)] = "keyring-marker-9Lw"
    monkeypatch.setenv("M2L_GOOGLE_TOKEN_FILE", str(tmp_path / "nowhere.json"))
    assert SECRETS.get(SECRETS.GOOGLE_TOKEN) is None
    row = next(r for r in SECRETS.describe() if r["name"] == SECRETS.GOOGLE_TOKEN)
    assert row["source"] == "file" and row["set"] is False and "missing" in row["detail"]


def test_keyring_is_last_and_writable(keyring_store):
    assert SECRETS.writable(SECRETS.BACKUP_PASS)
    assert SECRETS.put(SECRETS.BACKUP_PASS, "keyring-marker-9Lw") is True
    assert keyring_store == {(SERVICE, SECRETS.BACKUP_PASS): "keyring-marker-9Lw"}
    assert SECRETS.delete(SECRETS.BACKUP_PASS) and keyring_store == {}


def test_put_on_env_or_file_secret_is_a_noop(tmp_path, monkeypatch, keyring_store):
    monkeypatch.setenv("M2L_TELEGRAM_TOKEN", "env-marker-7Hq")
    assert SECRETS.put(SECRETS.TELEGRAM_TOKEN, "other") is False
    assert os.environ["M2L_TELEGRAM_TOKEN"] == "env-marker-7Hq" and keyring_store == {}
    f = tmp_path / "tok"
    f.write_text("file-marker-3Zp", encoding="utf-8")
    monkeypatch.setenv("M2L_GOOGLE_TOKEN_FILE", str(f))
    assert SECRETS.put(SECRETS.GOOGLE_TOKEN, "other") is False
    assert f.read_text(encoding="utf-8") == "file-marker-3Zp" and keyring_store == {}


def test_no_keyring_backend_is_not_an_error(monkeypatch):
    monkeypatch.setenv("M2L_KEYRING", "0")
    assert SECRETS.get(SECRETS.BACKUP_PASS) is None
    assert SECRETS.put(SECRETS.BACKUP_PASS, "x") is False
    assert SECRETS.selftest() == {"keyring": "none", "ok": None}
    monkeypatch.delenv("M2L_KEYRING")
    import keyring

    def broken(*a):
        raise RuntimeError("backend exploded")
    monkeypatch.setattr(keyring, "set_password", broken)
    monkeypatch.setattr(keyring, "get_password", broken)
    assert SECRETS.get(SECRETS.BACKUP_PASS) is None
    assert SECRETS.put(SECRETS.BACKUP_PASS, "x") is False
    assert SECRETS.selftest()["ok"] is False
    monkeypatch.setitem(sys.modules, "keyring", None)                  # not installed at all
    assert SECRETS.backend_name() == "none" and SECRETS.get(SECRETS.BACKUP_PASS) is None


def test_describe_and_selftest_never_show_a_value(tmp_path, monkeypatch, keyring_store, capsys):
    f = tmp_path / "tok"
    f.write_text("file-marker-3Zp", encoding="utf-8")
    monkeypatch.setenv("M2L_TELEGRAM_TOKEN", "env-marker-7Hq")
    monkeypatch.setenv("M2L_GOOGLE_TOKEN_FILE", str(f))
    keyring_store[(SERVICE, SECRETS.BACKUP_PASS)] = "keyring-marker-9Lw"
    rows = SECRETS.describe()
    assert {r["name"]: r["source"] for r in rows} == {"google_token": "file", "backup_passphrase": "keyring",
                                                      "telegram_token": "env", "telegram_chat_id": "none",
                                                      "anthropic_api_key": "none", "webhook_secret": "none"}
    assert cli.main(["secrets-selftest"]) == 0
    out = capsys.readouterr().out + json.dumps(rows) + json.dumps(SECRETS.selftest())
    for m in MARKERS:
        assert m not in out
    assert "M2L_TELEGRAM_TOKEN" in out


class FakeCreds:
    refreshes = 0

    def __init__(self, info):
        self.info = dict(info)
        self.valid = False

    def refresh(self, request):
        FakeCreds.refreshes += 1
        self.valid = True
        self.info["token"] = "fresh-access-token"

    def to_json(self):
        return json.dumps(self.info)


@pytest.fixture
def fake_google(monkeypatch):
    from google.oauth2 import credentials
    FakeCreds.refreshes = 0
    monkeypatch.setattr(credentials.Credentials, "from_authorized_user_info",
                        classmethod(lambda cls, info, scopes=None: FakeCreds(info)))
    import google.auth.transport.requests as gtr
    monkeypatch.setattr(gtr, "Request", lambda *a, **kw: object())
    return FakeCreds


TOKEN = json.dumps({"refresh_token": "refresh-marker-1", "client_id": "cid.apps.example", "client_secret": "cs"})


def test_google_refresh_with_env_token_neither_crashes_nor_persists(monkeypatch, keyring_store, fake_google):
    from mail_to_ledger.mail import google_auth
    monkeypatch.setenv("M2L_GOOGLE_TOKEN", TOKEN)
    c1 = google_auth.credentials()
    c2 = google_auth.credentials()
    assert c1 is c2 and fake_google.refreshes == 1                   # cached in the process: one refresh
    assert os.environ["M2L_GOOGLE_TOKEN"] == TOKEN and keyring_store == {}


def test_google_refresh_with_keyring_token_is_persisted(keyring_store, fake_google):
    from mail_to_ledger.mail import google_auth
    keyring_store[(SERVICE, SECRETS.GOOGLE_TOKEN)] = TOKEN
    google_auth.credentials()
    assert "fresh-access-token" in keyring_store[(SERVICE, SECRETS.GOOGLE_TOKEN)]


def test_bad_token_json_error_hides_the_value(monkeypatch):
    from mail_to_ledger.mail import google_auth
    monkeypatch.setenv("M2L_GOOGLE_TOKEN", "not-json-marker-5Rt")
    with pytest.raises(ValueError) as e:
        google_auth.credentials()
    assert "not-json-marker-5Rt" not in str(e.value)


def test_auth_google_token_out_writes_the_file_only(tmp_path, monkeypatch, keyring_store, capsys):
    from mail_to_ledger.mail import google_auth
    client = paths.google_client_file()
    client.parent.mkdir(parents=True, exist_ok=True)
    client.write_text("{}", encoding="utf-8")

    class Flow:
        @classmethod
        def from_client_secrets_file(cls, path, scopes):
            assert scopes == google_auth.SCOPES
            return cls()

        def run_local_server(self, **kw):
            assert kw["open_browser"] is False
            return FakeCreds({"refresh_token": "refresh-marker-2"})
    import google_auth_oauthlib.flow as flow_mod
    monkeypatch.setattr(flow_mod, "InstalledAppFlow", Flow)
    out = tmp_path / "secrets" / "google_token.json"
    assert cli.main(["auth-google", "--token-out", str(out), "--no-browser"]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["refresh_token"] == "refresh-marker-2"
    assert keyring_store == {}
    assert "refresh-marker-2" not in capsys.readouterr().out
    if os.name != "nt":
        assert (out.stat().st_mode & 0o777) == 0o600


def test_google_client_file_is_configurable(tmp_path, monkeypatch):
    assert paths.google_client_file() == paths.data_dir() / "secrets" / "client_secret.json"
    monkeypatch.setenv("M2L_GOOGLE_CLIENT_FILE", str(tmp_path / "c.json"))
    assert paths.google_client_file() == tmp_path / "c.json"


def test_telegram_from_each_backend_and_the_off_switch(tmp_path, monkeypatch, keyring_store):
    from mail_to_ledger.notify import telegram
    monkeypatch.delenv("M2L_TELEGRAM_OFF")
    assert not telegram.configured()
    monkeypatch.setenv("M2L_TELEGRAM_TOKEN", "1:x")
    f = tmp_path / "chat"
    f.write_text("-1", encoding="utf-8")
    monkeypatch.setenv("M2L_TELEGRAM_CHAT_ID_FILE", str(f))
    assert telegram.configured()
    monkeypatch.delenv("M2L_TELEGRAM_TOKEN")
    keyring_store[(SERVICE, SECRETS.TELEGRAM_TOKEN)] = "2:y"
    assert telegram.configured() and telegram._creds() == ("2:y", "-1")
    monkeypatch.setenv("M2L_TELEGRAM_OFF", "1")
    assert not telegram.configured() and telegram._creds() == ("", "")


def test_backup_passphrase_from_env_and_cli_refuses_to_overwrite(env, monkeypatch):
    from test_backup import FakeDrive

    from mail_to_ledger.backup import job
    with pytest.raises(RuntimeError) as e:
        job.run(env["db"], drive=FakeDrive(), today=date(2025, 6, 2))
    assert "M2L_BACKUP_PASSPHRASE" in str(e.value)
    monkeypatch.setenv("M2L_BACKUP_PASSPHRASE", "a long backup passphrase from env")
    assert job.run(env["db"], drive=FakeDrive(), today=date(2025, 6, 2))["ok"]
    with pytest.raises(SystemExit) as e:
        cli.main(["set-backup-passphrase"])
    assert "M2L_BACKUP_PASSPHRASE" in str(e.value)


def test_tests_cannot_see_real_secrets():
    import keyring
    assert type(keyring).__name__ == "module" and keyring.get_keyring() is keyring      # the in-memory fake
    m2l = {k for k in os.environ if k.startswith("M2L_")}
    assert m2l == {"M2L_DATA_DIR", "M2L_CONFIG_DIR", "M2L_SCHEDULER", "M2L_TELEGRAM_OFF", "M2L_ALLOWED_HOSTS"}


def test_data_dir_default_and_override(tmp_path, monkeypatch):
    monkeypatch.delenv("M2L_DATA_DIR")
    monkeypatch.chdir(tmp_path)
    assert paths.data_dir() == tmp_path / "data"
    monkeypatch.setenv("M2L_DATA_DIR", str(tmp_path / "elsewhere"))
    assert paths.db_path() == tmp_path / "elsewhere" / "db" / "ledger.sqlite"
