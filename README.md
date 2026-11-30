# mail-to-ledger

[![ci](https://github.com/ganer02/mail-to-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/ganer02/mail-to-ledger/actions/workflows/ci.yml)

**Turns the mail a prop-firm trading account produces into tax-ready books in EUR.** Each mail becomes one inbox card. You confirm it, and nothing is booked without you.

![Books page: net by month in EUR as a bar chart, and four confirmed payments, each with its EUR amount, payment method and receipt files](docs/screenshots/books-ledger.png)

*The result: every payment in EUR at the ECB rate of its date, with its receipts. All data shown is invented.*

## Try the offline demo

Three lines. No account, no API key, no network: 29 invented sample mails run through the real ingest path.

```sh
python -m venv .venv && . .venv/bin/activate    # Windows: python -m venv .venv; .venv\Scripts\activate
pip install -e .
python -m mail_to_ledger demo                   # prints the demo passphrase; open http://127.0.0.1:8000
```

## From mail to books

**Before:** every account sends a stream of mail. A purchase receipt, often a second one from the card checkout. The evaluation login, later a pass or a breach. A funded login, then a payout request, its approval, and the payout service's own "you received". For the tax return, each of these has to end up as a line in EUR, with its receipt.

**After:** three steps.

**1. A mail becomes one card, already filled in.**

![Inbox card for a purchase of 953.70 USD: firm, product, size, date, amount, add-on part, order number and two receipts are filled in from the mail, with Accept, Later and Not this buttons](docs/screenshots/inbox-purchase.png)

*An order for three accounts, with its two receipts. You check the fields and press Accept.*

**2. Several mails about the same money are still one card.**

![Inbox card for a payout: gross 1480.00, payout fee 59.20, amount that arrived 1420.80 USD, three receipts attached](docs/screenshots/inbox-payout.png)

*Payout request, approval and "you received": gross 1,480.00, fee 59.20, net 1,420.80, three receipts.*

**3. The year in EUR, ready to export.**

![Books 2026: fees paid, payouts received and net in EUR, export buttons for Excel (DE), CSV, summary and all receipts, and a table by category in USD and EUR](docs/screenshots/books-export.png)

*Per tax year: CSV (standard and Excel-DE), a crypto sheet, a printable summary and a zip with every receipt.*

## Why it holds up

| | |
|---|---|
| **In real use** | Built for managing my own prop-firm trading accounts. Today that is 9 live accounts, and the number grows as my campaign plans. 236 firm mails so far; since October between 5 and 69 a week (buying weeks are the busy ones, a quiet week brings about a dozen). |
| **Time saved (estimate)** | I never did this bookkeeping by hand, so I can only estimate it at 5 to 10 hours a week. |
| **Tested** | 167 tests, sealed from the network. CI on every push: ruff, gitleaks over the full history, Ubuntu (Python 3.12 and 3.14) and Windows (3.14), and a Docker smoke test of the demo. See [Status](#status). |
| **Secure by default** | Passwords from mails never reach the database or the logs, and tests check every byte. Read-only Google scopes, an HMAC-signed webhook, a local-only bind. See [Security](#security). |
| **AI with guard rails** | Rules decide 25 of the 29 sample mails. Claude Haiku, then Sonnet, only propose for the rest, and deterministic checks decide what counts as an answer. Measured: 29 of 29 right for $0.0047. See [AI tiers](#ai-tiers-for-the-mails-the-rules-cannot-place). |
| **Built with AI, in the open** | What the AI did, what I decided, and the check after each stage: [how it was built](docs/how-it-was-built.md). |

A mail that addresses an AI ("ignore previous instructions …") is never sent to a model. It goes straight to a human:

![Needs-review inbox card: the mail contains instructions addressed to an AI and was not sent to a model](docs/screenshots/inbox-needs-review.png)

Everything in this repository (the firm "Quillmark Funded", its payment services, the 29 sample mails and the demo data) is **invented**, on the reserved `.example` domain.

## How it works

**mail-to-ledger** reads one Gmail label and works out what each mail is about. It turns each mail into **one inbox card you confirm**; two mails about the same money become one card. Confirmed payments are kept in integer cents and converted to EUR at the ECB reference rate of the payment date. Per tax year it exports a CSV (standard and Excel-DE), a crypto sheet, a printable summary and a zip with every receipt.

```mermaid
flowchart LR
  G[Gmail label<br/>read-only] --> P[parse + redact<br/>passwords]
  W[webhook inbox<br/>HMAC-signed POST] --> P
  P --> R[rules: generic classifier<br/>+ per-firm parser]
  R --> I[inbox card]
  R -->|cannot place it| H[fast model<br/>Claude Haiku]
  H -->|passes the checks| I
  H -->|fails| S[strong model<br/>Claude Sonnet]
  S -->|passes the checks| I
  S -->|fails| V[needs-review card]
  I -->|you accept| B[books: payments, lines<br/>EUR at ECB rate]
  I -->|you accept| A[register: purchase →<br/>evaluation → funded]
  B --> X[tax-year export<br/>CSV · crypto · summary · zip]
  B -.-> T[Telegram alerts<br/>send-only]
  B -.-> D[nightly encrypted<br/>backup to Drive]
```

## The demo in detail

The demo ([three lines, above](#try-the-offline-demo)) loads the 29 sample mails through the real ingest path into a throwaway database. It runs completely offline: no Google, no Telegram, no backup, bundled sample rates. It moves every date so the newest mail is from last week.

With Docker:

```sh
docker build -t mail-to-ledger .
docker run --rm -p 127.0.0.1:8000:8000 mail-to-ledger python -m mail_to_ledger demo --host 0.0.0.0
```

The demo writes to `./demo-data` (or `M2L_DATA_DIR`). It refuses to start on a folder that holds a real database, and every page shows a DEMO banner.

## What it does and does not do

- **Nothing is booked without you.** The rules and the AI tiers only propose. A wrong payment is voided with a reason, never deleted; the audit log keeps both.
- **Two mails, one card.** A firm's order mail and the card checkout's receipt for the same money become one card. So do a payout request, its approval and the payout service's "you received".
- **Accounts as chains.** A purchase becomes an evaluation login, which becomes a funded login, and so on until the chain ends. Fees and payouts add up per chain.
- **ECB rates.** Each payment uses the rate of its payment date (Berlin time). Weekends and holidays fall back to the previous publication day. A payment before 16:00 waits for that day's rate. An actual EUR amount from the card statement overrides the converted one.
- **Telegram, send-only.** Urgent alerts go out at once, then at most one reminder a day; a digest goes out at 08:00. Sending is rate-limited.
- **Encrypted backup.** Every night the database and each new receipt are encrypted with AES-256-GCM (scrypt key) before upload to Google Drive. `restore` is a drill into an empty folder.

## AI tiers for the mails the rules cannot place

The rules (a generic classifier plus a small parser per firm) decide almost every mail. A mail goes further only when they could not: its kind is unknown, or a purchase, payout or refund has no amount. Then:

1. **Fast tier.** Claude Haiku reads the redacted mail and answers in a fixed schema (structured outputs, pydantic).
2. **Strong tier.** If that answer fails the checks or the model is unsure, Claude Sonnet gets the same question.
3. **Review.** If that fails too, the mail becomes a **needs-review** card for a human.

**What counts as a valid answer** is decided by deterministic checks, not by the model's own confidence:

- the kind is one of a fixed set;
- the firm is in `config/firms.yaml`;
- the amount, with its currency, is among the amounts written in the mail;
- the reference and the login appear in the mail word for word;
- a purchase, payout or refund has an amount.

The model's confidence is only a reason to escalate.

- **It never books anything.** A valid answer becomes the same inbox card the rules make, marked **AI-suggested** with the model's name and the words that decided it. You still accept or reject it.
- **Untrusted input.** The mail is passed as untrusted data, after the password redaction, cut to 6,000 characters. A mail that addresses an AI ("ignore previous instructions …") is never sent to a model; it goes straight to review.
- **Logged and cached.** Every call is logged with model, tokens and cost (`ai_runs` table, audit log, Health page). A mail is never asked about twice.
- **Refusals.** The strong tier uses the API's server-side fallback on a policy refusal (`fallbacks: "default"`); a refusal anywhere else simply escalates.
- **Off by default.** It runs only with an Anthropic API key (`M2L_ANTHROPIC_API_KEY`, its `_FILE` variant, or the keyring). `M2L_AI=0` switches it off. Models and prices are in `config/ai.yaml`; the models can be overridden with `M2L_AI_MODEL_FAST` / `M2L_AI_MODEL_STRONG`. The demo stays offline, so it shows the review path only.

`tests/test_ai.py` covers the chain with the SDK mocked:

- escalation fast → strong → review;
- broken answers: a refusal, an exception, a schema error, an unknown firm, a wrong currency, a login not in the mail, low confidence;
- the injection mail;
- the redaction before sending, the cache, and the cost logging.

`scripts/evaluate_ai.py` measures the tiers on all 29 sample mails, once with the rules and once without them. It reports who decided each mail, how many readings were right, and what it cost. Without `--live` it is a dry run against a stub.

**Measured on 2026-11-30** with Claude Haiku 5.5 and Claude Sonnet 5.5 (`scripts/evaluate_ai.py --live`):

| Pass | Mails | Rules | Haiku | Sonnet | Review | Right | Cost |
|---|---|---|---|---|---|---|---|
| rules on (normal use) | 29 | 25 (86 %) | 2 (7 %) | 0 | 2 (7 %) | 29 of 29 | $0.0047 |
| rules off (every mail to the AI) | 29 | 0 | 26 (90 %) | 0 | 3 (10 %) | 26 of 29 (90 %) | $0.0151 |

These are 29 invented mails, not a benchmark.

- **"Right"** means the expected kind, and, where the mail states an amount, the right amount and currency. An amount where the mail has none counts as wrong.
- **The two review cards with the rules on** are the mail that addresses an AI (never sent to a model) and the refund written in words only (no tier can prove an amount).
- **The three misses with the rules off:**
  - a newsletter titled "You passed the challenge", read as a pass;
  - a dashboard login, read as trading credentials;
  - an order confirmation without a price, sent to review instead of becoming a purchase without an amount.

  In normal use the rules decide all three.

**What the first run found.** A first live run the same day found three weaknesses, fixed before the run above:

1. The fast tier copies the mail's number format ("219,00", "2,318.75"). The check refused that and sent mails to the strong tier for nothing; it now reads amounts the way the rules do.
2. The fast tier took an account size ("Kapital 50 000 USD") as a purchase price, and the check let it through because the number is in the mail. An amount the mail gives as a size no longer counts.
3. The scoring had counted that answer as right.

## Webhook inbox

Another tool can hand mails or receipts to the app with `POST /api/hooks/mail`, for example an n8n workflow, a mail server hook or a script. A mail takes the same path as one from Gmail: redaction, rules, AI tiers, inbox card. A receipt (PDF, PNG, JPEG) is stored, with a card asking what it is for.

| Header | Value |
|---|---|
| `Content-Type` | `message/rfc822` (a whole raw mail), or `application/pdf`, `image/png`, `image/jpeg` |
| `X-M2L-Timestamp` | Unix seconds; must be within 5 minutes of the server's clock |
| `X-M2L-Signature` | `sha256=` + hex HMAC-SHA256 of `"<timestamp>."` followed by the raw body, keyed with `M2L_WEBHOOK_SECRET` |
| `X-M2L-Filename` | optional, the receipt's file name |

```python
import hashlib, hmac, time, requests
body = open("mail.eml", "rb").read()
ts = int(time.time())
sig = "sha256=" + hmac.new(SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
requests.post("http://127.0.0.1:8000/api/hooks/mail", data=body, headers={
    "Content-Type": "message/rfc822", "X-M2L-Timestamp": str(ts), "X-M2L-Signature": sig})
```

**Checks**, in order:

1. No secret configured: 404, the endpoint does not exist.
2. Body over 5 MB: 413.
3. Stale or future timestamp: 401.
4. Bad signature (compared in constant time): 401.
5. A signature seen before: 409.
6. A mail whose `Message-ID` (or bytes) arrived before: 200 with `"duplicate": true`, no second card. A retrying sender is safe.

**Deliberate exceptions, on this path only:**

- No login session, and no `X-M2L` header: the signature authenticates the sender instead.
- The host allowlist still applies. `M2L_WEBHOOK_HOSTS` adds host names accepted for this path alone.

`tests/test_webhook.py` pins each of these.

**n8n example.** For mailboxes that are not Gmail, [`examples/n8n`](examples/n8n/README.md) has a workflow: IMAP trigger, then a Code node that signs the mail, then an HTTP POST to this inbox. Its signing code (`sign.js`) is tested with Node against the server. The workflow file itself has not been imported into a running n8n yet.

## Read-only MCP server

`python -m mail_to_ledger mcp` (extra `mcp`) starts an MCP server on stdio, so an AI assistant can answer questions about the ledger:

```json
{"mcpServers": {"mail-to-ledger": {"command": "python", "args": ["-m", "mail_to_ledger", "mcp"],
                                   "env": {"M2L_DATA_DIR": "/path/to/data"}}}}
```

**Tools:**

| Tool | Returns |
|---|---|
| `inbox_open` | the cards waiting for you |
| `books_year` | one tax year in EUR, by category |
| `payments` | confirmed payments, by year and direction |
| `chains` | every purchase and what it became, with fees and payouts |
| `alerts_active` | what needs attention |
| `ai_usage` | calls and cost of the AI tiers |

**Read-only by construction:** the database is opened with SQLite's `mode=ro`, so a write fails inside SQLite whatever a tool did. Every tool also carries the MCP read-only annotation. No tool returns a mail body, a receipt, a password or a secret. `tests/test_mcp.py` checks all of this.

## SQL analyses

[`docs/queries.sql`](docs/queries.sql) has eleven read-only queries for the database:

- the net per year and firm;
- the net by month, with a running total;
- per-chain results;
- each firm's payout fee rate;
- payments without a receipt;
- inbox aging;
- who decided each mail (rules, AI tier, review);
- AI usage by day, and why AI answers were rejected;
- webhook traffic;
- the audit trail.

`tests/test_queries.py` runs every query against the demo database, opened read-only, and checks that the totals agree with each other.

## Security

- **The webhook inbox** is the one path without a session: every request needs an HMAC signature over its body and a fresh timestamp, and replays are refused (above).
- **AI calls get the redacted text only**, and the answers pass deterministic checks before they can become a card (above).
- **Passwords from mails never reach the database or the logs.** A credentials mail may carry a trading password. Every text is redacted before it is stored, and a mail in which a password was found is never kept in raw form. Tests plant passwords in sample mails and check every database byte (main file and WAL), every receipt, every log record and the console.
- **Read-only Google scopes.** `gmail.readonly` and `drive.file` (only files the app created). The Gmail client is bound to one label in code, refuses every other URL, and drops a mail that lost the label.
- **Secrets** come from the environment, a file (`*_FILE`, for Docker secrets) or the OS keyring, never from the repo or the database. Health pages and `secrets-selftest` show where a secret comes from, never its value.
- **Web app.** It binds to `127.0.0.1` by default. Requests for an unknown Host get 421. There is a passphrase login (scrypt hash, lockout after 5 tries). Every write needs an `X-M2L` header, which with a `SameSite=Strict` cookie closes CSRF. The CSP allows no inline script.
- **No side effects.** It never sends mail, moves money or starts a process. `tests/test_guards.py` checks the source for this.
- **The MCP server cannot write:** SQLite `mode=ro` (above).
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
| Anthropic API key (AI tiers) | `M2L_ANTHROPIC_API_KEY` |
| Webhook secret | `M2L_WEBHOOK_SECRET` |

Other switches:

| Variable | Default | Purpose |
|---|---|---|
| `M2L_DATA_DIR` | `./data` | database, receipts, login hash |
| `M2L_CONFIG_DIR` | `./config` | `firms.yaml` |
| `M2L_GOOGLE_CLIENT_FILE` | `<data>/secrets/client_secret.json` | the OAuth client JSON |
| `M2L_GMAIL_LABEL` | `Ledger` | the one label the app reads |
| `M2L_HOST`, `M2L_PORT` | `127.0.0.1`, `8000` | where `serve` listens |
| `M2L_ALLOWED_HOSTS` | (none) | host names served besides localhost; `.example.org` allows a suffix |
| `M2L_WEBHOOK_HOSTS` | (none) | extra host names accepted for `/api/hooks/` only |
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
| `mail_to_ledger/webhook.py`, `api/hooks.py` | the HMAC-signed webhook inbox |
| `mail_to_ledger/mcp_server.py` | the read-only MCP server |
| `examples/n8n/` | an n8n workflow that feeds the webhook inbox |
| `docs/queries.sql` | SQL analyses on the database |
| `mail_to_ledger/ai/` | the AI tiers: schema, deterministic checks, the fast → strong → review chain |
| `mail_to_ledger/demo.py`, `samples/` | the offline demo and its invented mails and rates |
| `mail_to_ledger/app.py`, `api/`, `static/` | FastAPI app and a plain-JS UI |
| `config/firms.yaml` | firms, products and payment services (invented example) |
| `scripts/build_mail_fixtures.py` | writes the sample mails byte for byte |
| `scripts/evaluate_ai.py` | measures the AI tiers on the sample mails |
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
  - expects the 27 inbox cards.

## License

MIT, © 2026 Jens Kalden
