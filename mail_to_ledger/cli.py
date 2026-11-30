"""Setup and maintenance: `python -m mail_to_ledger <command>` (or the `mail-to-ledger` script).

  demo                    the app with the invented sample mails, offline, in a demo database (no setup needed)
  serve                   run the web app and the scheduler (one process, one worker)
  mcp                     a read-only MCP server on stdio for an AI assistant (needs the `mcp` extra)
  init                    create the data dir and the database
  set-passphrase          the web login (typed at a hidden prompt; stored only as a hash)
  auth-google             Gmail read-only + Drive app files, once, in a browser
                          (--token-out FILE writes the token to a file for a container instead of the keyring)
  set-backup-passphrase   the key of the Drive backups, into the keyring (hidden prompt)
  secrets-selftest        where each secret comes from, and whether the keyring works (never prints a value)
  test-telegram           send one test message
  status                  what each job last did
  sync-mail               one Gmail sync step now
  fx                      fetch ECB rates now
  backup                  run the Drive backup now
  restore DIR             decrypt the newest Drive backup into DIR (a restore drill: never over the live data)
  digest                  print the morning message without sending it
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from . import auth, paths
from . import db as DB
from . import secretstore as SECRETS

NEEDS_DB = ("init", "set-passphrase", "test-telegram", "status", "sync-mail", "fx", "backup", "digest")


def _ask_twice(what: str) -> str:
    a = getpass.getpass(f"{what}: ")
    b = getpass.getpass(f"{what} again: ")
    if a != b:
        raise SystemExit("they differ; nothing changed")
    return a


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mail-to-ledger", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", metavar="command")
    s = sub.add_parser("serve", help="run the web app and the scheduler")
    s.add_argument("--host", default=None, help="default M2L_HOST or 127.0.0.1")
    s.add_argument("--port", type=int, default=None, help="default M2L_PORT or 8000")
    d = sub.add_parser("demo", help="load the sample mails into a demo database and serve it offline")
    d.add_argument("--host", default=None, help="default M2L_HOST or 127.0.0.1")
    d.add_argument("--port", type=int, default=None, help="default M2L_PORT or 8000")
    d.add_argument("--load-only", action="store_true", help="load the demo database and exit")
    sub.add_parser("mcp", help="a read-only MCP server on stdio")
    for name in ("init", "set-passphrase", "set-backup-passphrase", "secrets-selftest", "test-telegram", "status",
                 "sync-mail", "fx", "backup", "digest"):
        sub.add_parser(name)
    a = sub.add_parser("auth-google")
    a.add_argument("--token-out", type=Path, default=None, help="write the token to this file, not the keyring")
    a.add_argument("--no-browser", action="store_true", help="print the consent URL instead of opening a browser")
    r = sub.add_parser("restore")
    r.add_argument("dir", type=Path)
    return p


def _serve(args) -> None:
    import uvicorn
    host = args.host or os.environ.get("M2L_HOST") or "127.0.0.1"
    port = args.port or int(os.environ.get("M2L_PORT") or 8000)
    uvicorn.run("mail_to_ledger.app:create_app", factory=True, host=host, port=port, workers=1, proxy_headers=False)


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    cmd = args.cmd
    if not cmd:
        print(__doc__)
        return 0
    if cmd in NEEDS_DB:
        paths.ensure_dirs()
        DB.migrate()
    if cmd == "demo":
        from . import demo
        if not os.environ.get("M2L_DATA_DIR"):
            os.environ["M2L_DATA_DIR"] = str(Path("demo-data").absolute())
        os.environ.update(demo.DEMO_ENV)
        try:
            info = demo.prepare()
        except demo.NotADemoDatabase as e:
            raise SystemExit(str(e)) from None
        what = f"loaded {info['mails']} sample mails" if info["loaded"] else "reusing the demo database"
        print(f"DEMO: {what} in {info['data_dir']}. Everything is offline and invented.")
        print(f"DEMO: log in with the passphrase {demo.PASSPHRASE}")
        if args.load_only:
            return 0
        _serve(args)
    elif cmd == "serve":
        _serve(args)
    elif cmd == "mcp":
        try:
            from .mcp_server import main as mcp_main
        except ImportError:
            raise SystemExit('the MCP server needs the extra: pip install "mail-to-ledger[mcp]"') from None
        mcp_main()
    elif cmd == "init":
        print(f"data dir {paths.data_dir()}\ndatabase {paths.db_path()} (schema {DB.migrate()})\n"
              f"config   {paths.config_dir()}")
    elif cmd == "set-passphrase":
        auth.set_passphrase(_ask_twice("New login passphrase (12+ characters)"))
        print("login passphrase set")
    elif cmd == "auth-google":
        from .mail import google_auth
        print("Sign in with the Gmail account that receives the mails, and allow read-only Gmail and the app's own "
              "Drive files.")
        print(google_auth.authorize(token_out=args.token_out, open_browser=not args.no_browser))
    elif cmd == "set-backup-passphrase":
        if not SECRETS.writable(SECRETS.BACKUP_PASS):
            raise SystemExit(f"the backup passphrase comes from {SECRETS.source(SECRETS.BACKUP_PASS)} "
                             f"({SECRETS.ENV[SECRETS.BACKUP_PASS]}) or there is no keyring: change it there")
        p = _ask_twice("Backup passphrase (20+ characters; keep it in your password manager)")
        if len(p) < 20:
            raise SystemExit("use at least 20 characters")
        if not SECRETS.put(SECRETS.BACKUP_PASS, p):
            raise SystemExit("the keyring refused the write")
        print("backup passphrase stored in the keyring")
    elif cmd == "secrets-selftest":
        st = SECRETS.selftest()
        print(f"keyring: {st['keyring']}" + ("" if st["ok"] is None else f" ({'ok' if st['ok'] else 'FAILED'})"))
        print(f"{'secret':18s} {'variable':24s} {'source':8s} {'set':4s} writable")
        for r in SECRETS.describe():
            extra = f"  {r['detail']}" if r["detail"] else ""
            print(f"{r['name']:18s} {r['env']:24s} {r['source']:8s} {'yes' if r['set'] else 'no':4s} "
                  f"{'yes' if r['writable'] else 'no'}{extra}")
        return 1 if st["ok"] is False else 0
    elif cmd == "test-telegram":
        from .notify import telegram
        with DB.session() as db:
            print("sent" if telegram.send(db, "test message from mail-to-ledger", kind="test", force=True)
                  else "NOT sent (check M2L_TELEGRAM_TOKEN / M2L_TELEGRAM_CHAT_ID, and M2L_TELEGRAM_OFF)")
    elif cmd == "status":
        with DB.session() as db:
            for r in DB.rows(db.execute("SELECT * FROM job_runs ORDER BY name")):
                print(f"{r['name']:18s} ok {r['last_ok'] or '-':25s} error {r['last_error'] or '-'}")
            print("mail:", DB.one(db.execute("SELECT * FROM email_sync WHERE id=1")))
            print("fx newest:", db.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()[0])
    elif cmd == "sync-mail":
        from .mail import ingest
        with DB.session() as db:
            print(ingest.sync(db))
    elif cmd == "fx":
        from .books import fx, ledger
        with DB.session() as db:
            print(fx.refresh(db), "resolved", ledger.resolve_pending(db))
    elif cmd == "backup":
        from .backup import job
        with DB.session() as db:
            print(job.run(db))
    elif cmd == "restore":
        target = args.dir.resolve()
        if target == paths.data_dir().resolve() or paths.data_dir().resolve() in target.parents:
            raise SystemExit("restore into an empty folder elsewhere, never over the live data dir")
        if target.exists() and any(target.iterdir()):
            raise SystemExit(f"{target} is not empty")
        from .backup import job
        from .backup.drive import Drive
        from .mail import google_auth
        sess = google_auth.session()
        if sess is None:
            raise SystemExit("authorise Google first (auth-google)")
        pw = SECRETS.get(SECRETS.BACKUP_PASS) or getpass.getpass("Backup passphrase: ")
        print(job.restore(Drive(sess), pw, target))
    elif cmd == "digest":
        from .notify import alerts, digest
        with DB.session() as db:
            alerts.evaluate(db)
            print(digest.text(db))
    return 0


if __name__ == "__main__":
    sys.exit(main())
