# How this repository was built

mail-to-ledger began as one folder of a private monorepo. There it runs beside other tools of mine and does the bookkeeping for my own prop-firm accounts. This repository is a public cut of that tool's core.

The cut was made with AI assistance, in a fixed order with a check after each step. This page says what actually happened, so the code can be read with that in mind.

## Roles

- **Planning:** Claude (Fable) read the private folder read-only and mapped which modules belong to the core and which are coupled to private parts (a trading-fleet collector, firm-specific rules). It also listed every place that held secrets, personal data or machine paths, and wrote a staged plan.
- **Review:** an independent AI review checked the plan before most of the work was done. It added a demo mode, packaged sample mails, a socket-level network block in the tests, a local run on the lowest supported Python, an earlier start for the secrets module, and a scan before the first commit.
- **Implementation:** Claude (Opus) carried out the plan stage by stage.
- **Decisions:** I made every decision that changes behaviour or what gets published. Examples: which features stay, how a stablecoin payout is booked, the license, the name in the license, and every download, commit and push.

## Rules the work followed

- **The private repository was only read.** Nothing in it was changed.
- **Copy by allow-list, never copy-and-delete.** Exactly the files of the core were exported from the committed state (`git archive`), then cut further. A folder copy with deletions afterwards could have carried something along unnoticed.
- **No real mail.** The private tool's tests used redacted real mails. Here every sample mail is invented from scratch: the firm, its payment services, the person, every login, order number, amount and date. A script writes them byte for byte, and a test checks that the committed files match it.
- **Secrets were never handled.** No secret value was read or copied. The code reads secrets only from the environment, a file or the OS keyring.
- **A scan before the first commit.** The whole tree was searched before anything was committed, and the hits went to me:
  - against a deny-list built from the private source (firm names and domains, account-like numbers, author names, local paths);
  - for e-mail addresses, URL hosts, token shapes, IBAN and phone shapes, and German words outside the sample mails.
- **No history.** The repository starts with a fresh history. The private history holds other projects and a personal address.

## Stages, each with its check

| Stage | What | Check |
|---|---|---|
| 0 | new folder, fresh `git init`, repo-local identity | the identity is set only for this repository |
| 1 | allow-list export | file count matches; no excluded file; the source repository unchanged |
| 2 | rename the package and settings, packaging | no old name left; every module imports |
| 2a | secrets module (environment → file → keyring) | its own tests |
| 3 | register and books without the fleet tables | books and backup tests |
| 4 | alerts, jobs, API, app, CLI | API, notification and guard tests |
| 5 | mail engine, parser registry, invented sample mails | every sample extracts as expected; no password survives |
| 6 | the trimmed web UI | a test that the UI calls only existing routes; every page opened in a browser |
| 7 | the review's additions | socket-level network block, packaged samples, Python 3.12 run, wheel installed in a fresh venv outside the repository |
| 8 | demo mode | demo tests; opened in a browser |
| 9 | Docker, CI, docs | first CI run green on every job: lint, gitleaks, tests on Ubuntu (3.12, 3.14) and Windows (3.14), Docker healthcheck and demo smoke test |
| 10 | scan, then the first commit | I reviewed the scan's hits |
| 11a | AI tiers for mails the rules cannot place (Claude Haiku → Claude Sonnet → human review) | 20 tests with the SDK mocked; a dry run of the evaluation script; real API runs only with my approval |
| 11a, measured | two live runs of `scripts/evaluate_ai.py` on the sample mails, approved by me; the API key came from a file I wrote, never through the chat | the first run found three weaknesses (number format, an account size taken as a price, a too lenient score); fixed with tests, then measured again |
| 11b | webhook inbox for mails and receipts (HMAC over the body, timestamp window, replay and duplicate guards, size cap) | 15 tests, including that the deliberate exceptions hold for this one path only |
| 12–14 | n8n example, read-only MCP server, SQL analyses | the n8n signing code run with Node against the server; the MCP tools called through the SDK, each annotated read-only, on a `mode=ro` connection; every SQL query run on the demo database |

## What was left out, and why

- **The trading-fleet collector** read live trading processes on a server; it has no meaning outside that setup.
- **Strategy-specific advice and performance pages** describe private research.
- **Storing trading passwords from mails in the OS keyring** fed a private deployment tool. The redaction that keeps passwords out of the database stayed, with its tests.
- **Firm-specific states and rules** (accounts on hold beyond a firm's cap, a promotional pay-later product) belonged to the firms I trade with.
