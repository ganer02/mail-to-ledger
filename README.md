# mail-to-ledger

[![ci](https://github.com/ganer02/mail-to-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/ganer02/mail-to-ledger/actions/workflows/ci.yml)

Built for managing my own prop-firm trading accounts. Today that is 9 live accounts at four firms, and the number grows as my campaign plans.

- **Mail volume:** 236 firm mails so far. Since October that is between 5 and 69 a week; buying weeks are the busy ones, and a quiet week brings about a dozen.
- **Time saved (estimate):** I never did this bookkeeping by hand, so I can only estimate it at 5 to 10 hours a week.

Prop firms sell trading evaluations ("challenges"). Every account produces a stream of mail:

- a purchase receipt, and often a second one from the card checkout;
- the login of the evaluation, later a pass or a breach;
- a funded login, then a payout request, its approval, and the payout service's own "you received".

For the tax return, each of these has to end up as a line in EUR, with its receipt.

**mail-to-ledger** reads one Gmail label and works out what each mail is about. It turns each mail into **one inbox card you confirm**; two mails about the same money become one card. Confirmed payments are kept in integer cents and converted to EUR at the ECB reference rate of the payment date. Per tax year it exports a CSV (standard and Excel-DE), a crypto sheet, a printable summary and a zip with every receipt.

Everything in this repository (the firm "Quillmark Funded", its payment services, the 25 sample mails and the demo data) is **invented**, on the reserved `.example` domain.

```mermaid
flowchart LR
  G[Gmail label<br/>read-only] --> P[parse + redact<br/>passwords]
  P --> R[rules: generic classifier<br/>+ per-firm parser]
  R --> I[inbox card]
  I -->|you accept| B[books: payments, lines<br/>EUR at ECB rate]
  I -->|you accept| A[register: purchase →<br/>evaluation → funded]
  B --> X[tax-year export<br/>CSV · crypto · summary · zip]
  B -.-> T[Telegram alerts<br/>send-only]
  B -.-> D[nightly encrypted<br/>backup to Drive]
```

## Quickstart: the demo

The demo loads the 25 sample mails through the real ingest path into a throwaway database. It runs completely offline: no Google, no Telegram, no backup, bundled sample rates. It moves every date so the newest mail is from last week.

```sh
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -e .
python -m mail_to_ledger demo     # prints the demo passphrase; open http://127.0.0.1:8000
```

With Docker:

```sh
docker build -t mail-to-ledger .
docker run --rm -p 127.0.0.1:8000:8000 mail-to-ledger python -m mail_to_ledger demo --host 0.0.0.0
```

The demo writes to `./demo-data` (or `M2L_DATA_DIR`). It refuses to start on a folder that holds a real database, and every page shows a DEMO banner.

## What it does and does not do

- **Nothing is booked without you.** The rules only propose. A wrong payment is voided with a reason, never deleted; the audit log keeps both.
- **Two mails, one card.** A firm's order mail and the card checkout's receipt for the same money become one card. So do a payout request, its approval and the payout service's "you received".
- **Accounts as chains.** A purchase becomes an evaluation login, which becomes a funded login, and so on until the chain ends. Fees and payouts add up per chain.
- **ECB rates.** Each payment uses the rate of its payment date (Berlin time). Weekends and holidays fall back to the previous publication day. A payment before 16:00 waits for that day's rate. An actual EUR amount from the card statement overrides the converted one.
- **Telegram, send-only.** Urgent alerts go out at once, then at most one reminder a day; a digest goes out at 08:00. Sending is rate-limited.
- **Encrypted backup.** Every night the database and each new receipt are encrypted with AES-256-GCM (scrypt key) before upload to Google Drive. `restore` is a drill into an empty folder.

## Security

- **Passwords from mails never reach the database or the logs.** A credentials mail may carry a trading password. Every text is redacted before it is stored, and a mail in which a password was found is never kept in raw form. Tests plant passwords in sample mails and check every database byte (main file and WAL), every receipt, every log record and the console.
- **Read-only Google scopes.** `gmail.readonly` and `drive.file` (only files the app created). The Gmail client is bound to one label in code, refuses every other URL, and drops a mail that lost the label.
- **Secrets** come from the environment, a file (`*_FILE`, for Docker secrets) or the OS keyring, never from the repo or the database. Health pages and `secrets-selftest` show where a secret comes from, never its value.
- **Web app.** It binds to `127.0.0.1` by default. Requests for an unknown Host get 421. There is a passphrase login (scrypt hash, lockout after 5 tries). Every write needs an `X-M2L` header, which with a `SameSite=Strict` cookie closes CSRF. The CSP allows no inline script.
- **No side effects.** It never sends mail, moves money or starts a process. `tests/test_guards.py` checks the source for this.
- **Tests are sealed.** No test can reach the network: the socket layer refuses everything but loopback. No test can touch a real keyring or real environment secrets.

## Known limitations

- **Gmail OAuth in "Testing" mode** expires the refresh token after 7 days. Publish the consent screen ("In production", unverified, used only by you) to avoid that.
- **Time zone:** business dates and job times are fixed to Europe/Berlin.
- **One process per database:** the scheduler runs inside the web process.
- **Unknown firms:** the rules know only the firms in `config/firms.yaml`. A mail from anyone else becomes a card that asks what it is.

## Glossary

| Term | Meaning |
|---|---|
| evaluation | the paid test account; reach the profit target without breaking a rule |
| verification | a second test phase some products have |
| funded | the account the firm pays profit from, after passing |
| target reached | the target is hit; the firm reviews before confirming the pass |
| breached | a rule was broken (e.g. daily loss); the account ends |
| payout request / approval | the trader asks for the profit (gross); the firm approves and pays the net after its fee |

## What you'd change for another domain

The engine is not specific to trading. The pieces that are:

- `config/firms.yaml`: who sends mail (`email_domains`, `match` words), their products and payment services.
- `mail_to_ledger/mail/parsers/`: per-sender wording (fixed subjects, a login only in a link).
- `inbox.py` and `register/chains.py`: what accepting a card does. Purchases and account chains are prop-firm concepts.
- `books/ledger.py`: the categories (`challenge_fee`, `payout`, …).

It is a working tool for one job, not a general framework.

## Running it for real

```sh
pip install -e ".[test]" && python -m pytest -q
python -m mail_to_ledger set-passphrase    # the web login
python -m mail_to_ledger serve             # http://127.0.0.1:8000
```

Data (the SQLite database, receipts, the login hash) goes to `M2L_DATA_DIR`, by default `./data`. `python -m mail_to_ledger --help` lists every command.

### Google setup

1. In the Google Cloud console, create a project and enable the **Gmail API** and the **Google Drive API**.
2. Add an External consent screen with the scopes `gmail.readonly` and `drive.file`, and publish it.
3. Create an OAuth client of type **Desktop app**. Save its JSON as `data/secrets/client_secret.json`, or point `M2L_GOOGLE_CLIENT_FILE` at it.
4. In Gmail, create the label the app reads (`Ledger`, or set `M2L_GMAIL_LABEL`). Add a filter that puts the firms' mail there.
5. Run `python -m mail_to_ledger auth-google`. The token goes into the OS keyring. For a container, add `--token-out secrets/google_token.json`; add `--no-browser` to print the URL instead of opening a browser.

### Secrets and settings

Each secret is read from the first of these that is set: the variable, the file named by `<VARIABLE>_FILE`, or the OS keyring (service `mail-to-ledger`). A secret from the environment or a file is read-only: a refreshed Google access token then lives in the process only.

| Secret | Variable |
|---|---|
| Google token (JSON from `auth-google`) | `M2L_GOOGLE_TOKEN` |
| Backup passphrase | `M2L_BACKUP_PASSPHRASE` |
| Telegram bot token | `M2L_TELEGRAM_TOKEN` |
| Telegram chat id | `M2L_TELEGRAM_CHAT_ID` |

Other switches:

| Variable | Default | Purpose |
|---|---|---|
| `M2L_DATA_DIR` | `./data` | database, receipts, login hash |
| `M2L_CONFIG_DIR` | `./config` | `firms.yaml` |
| `M2L_GOOGLE_CLIENT_FILE` | `<data>/secrets/client_secret.json` | the OAuth client JSON |
| `M2L_GMAIL_LABEL` | `Ledger` | the one label the app reads |
| `M2L_HOST`, `M2L_PORT` | `127.0.0.1`, `8000` | where `serve` listens |
| `M2L_ALLOWED_HOSTS` | (none) | host names served besides localhost; `.example.org` allows a suffix |
| `M2L_SCHEDULER` | `1` | `0` runs the web app without background jobs |
| `M2L_KEYRING` | `1` | `0` turns the keyring off (the image does) |
| `M2L_TELEGRAM_OFF` | (unset) | `1` stops all sending |

### Docker

```sh
mkdir secrets
python -m mail_to_ledger auth-google --token-out secrets/google_token.json   # on a machine with a browser
printf '%s' 'a long random backup passphrase' > secrets/backup_passphrase
chmod 0444 secrets/*                                                         # readable by the container user
cp .env.example .env                                                         # Telegram, allowed hosts
docker compose run --rm app python -m mail_to_ledger set-passphrase
docker compose up -d app
```

- **User and filesystem:** the image runs as uid 10001 with a read-only root filesystem. Data lives in the `m2l-data` volume.
- **Port:** compose publishes it on `127.0.0.1` only. Put a reverse proxy with HTTPS in front before anything else reaches it.
- **Healthcheck:** `/healthz` says only whether the database answers. A failing ECB fetch does not make the container unhealthy.
- **Demo:** `docker compose --profile demo up demo` runs it on port 8001.

## Layout

| Path | What |
|---|---|
| `mail_to_ledger/mail/` | Gmail client, MIME parsing and redaction, the generic classifier, per-firm parsers, ingest |
| `mail_to_ledger/inbox.py` | proposals and what accepting each kind does |
| `mail_to_ledger/books/` | ledger, ECB rates, receipts, tax-year export |
| `mail_to_ledger/register/chains.py` | purchase → evaluation → funded account chains |
| `mail_to_ledger/notify/` | alerts, Telegram, the morning digest |
| `mail_to_ledger/backup/` | encryption, Drive client, nightly job and restore |
| `mail_to_ledger/secretstore.py` | secrets from the environment, a file or the keyring |
| `mail_to_ledger/demo.py`, `samples/` | the offline demo and its invented mails and rates |
| `mail_to_ledger/app.py`, `api/`, `static/` | FastAPI app and a plain-JS UI |
| `config/firms.yaml` | firms, products and payment services (invented example) |
| `scripts/build_mail_fixtures.py` | writes the sample mails byte for byte |
| `docs/how-it-was-built.md` | how this repository was made |

### Adding a firm

1. Add it to `config/firms.yaml`: `name`, `email_domains`, `match` words, `currency`, `payout_window_days`, `payout_method`, and `products` with their `match` words and sizes. Add its card checkout or payout service under `processors`.
2. If its wording needs more than the generic classifier, copy `mail_to_ledger/mail/parsers/example_firm.py` and change the key in `@parser(...)`.
3. Add an invented sample mail to `scripts/build_mail_fixtures.py` and its expected extraction to `tests/test_mail.py`. Never commit a real mail.

## Status

CI (`.github/workflows/ci.yml`) runs on every push:

- **Lint and secrets:** ruff, and gitleaks over the full history.
- **Tests:** the test suite on Ubuntu (Python 3.12 and 3.14) and Windows (Python 3.14).
- **Docker:**
  - builds the image and waits for its healthcheck;
  - checks that the API refuses requests without a login and that the container does not run as root;
  - runs the demo and logs in with the printed passphrase;
  - expects the 23 inbox cards.

## License

MIT, © 2026 Jens Kalden
