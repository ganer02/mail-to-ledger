"""Measure the AI tiers on the sample mails: who decided each mail, how often the answer was right, what it cost.

Two passes over all sample mails (mail_to_ledger/samples/mail), each in a throwaway database:

  rules on   the normal pipeline: the rules decide what they can, the AI tiers get the rest
  rules off  every mail goes to the AI tiers, to see how they do on their own

The truth per mail is the expected extraction in tests/test_mail.py (EXPECT), plus the true reading of the mails
written for the AI tiers (TRUTH below).

    python scripts/evaluate_ai.py             # dry run: a stub model that always answers "unknown"; no network
    python scripts/evaluate_ai.py --live      # real API calls (needs M2L_ANTHROPIC_API_KEY); costs money

Prints a Markdown table.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

# the true reading of the mails the rules are not meant to place
TRUTH = {
    "quillmark_newwording_purchase_1": {"kind": "purchase", "amount": "219.00", "currency": "EUR"},
    "quillmark_newwording_payout_1": {"kind": "payout", "amount": "812.40", "currency": "USD"},
    "unknown_injection_1": {"kind": "needs_review"},
    "quillmark_amount_in_words_1": {"kind": "needs_review"},     # no amount in digits: a human has to read it
}
SAME = {"trial": "notice"}                                       # the AI schema has no separate trial kind


class StubClient:
    def __init__(self):
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kw):
        from mail_to_ledger.ai.schema import AISuggestion
        out = AISuggestion(kind="unknown", firm_key=None, amount=None, currency=None, order_ref=None, login=None,
                           confidence=0.0, reason="dry run")
        return SimpleNamespace(model=kw["model"], usage=SimpleNamespace(input_tokens=0, output_tokens=0),
                               stop_reason="end_turn", parsed_output=out)


def expected() -> dict:
    spec = importlib.util.spec_from_file_location("test_mail", REPO / "tests" / "test_mail.py")
    sys.path.insert(0, str(REPO / "tests"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = {n: {k: v for k, v in e.items() if k in ("kind", "amount", "currency")} for n, e in mod.EXPECT.items()}
    out.update(TRUTH)
    return out


def run(rules_on: bool, live: bool) -> list[dict]:
    from mail_to_ledger import ai
    from mail_to_ledger import db as DB
    from mail_to_ledger.mail import heuristics, parse, parsers
    os.environ["M2L_DATA_DIR"] = tempfile.mkdtemp(prefix="m2l-eval-")
    DB.migrate()
    client = None if live else StubClient()
    rows = []
    with DB.session() as db:
        for p in sorted((REPO / "mail_to_ledger" / "samples" / "mail").glob("*.eml")):
            msg = parse.parse(p.read_bytes())
            ex = parsers.refine(msg, heuristics.extract(msg))
            if not rules_on:
                ex = dict(ex, kind="unknown")
            out = ai.classify(db, p.stem, msg, ex, client=client)
            decided = (out.get("ai") or {}).get("decided_by") or "rules"
            rows.append({"name": p.stem, "decided": decided, "kind": out["kind"], "amount": out.get("amount"),
                         "currency": out.get("currency")})
        cost = db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_runs").fetchone()[0]
    return rows, cost


def score(rows: list[dict], truth: dict) -> dict:
    hit = 0
    for r in rows:
        t = truth.get(r["name"], {})
        kind = SAME.get(r["kind"], r["kind"])
        ok = kind == SAME.get(t.get("kind"), t.get("kind"))
        if ok and t.get("amount") is not None:
            ok = r["amount"] == t["amount"] and r["currency"] == t.get("currency")
        elif ok and "amount" in t and r["amount"] is not None:
            ok = False                           # an amount where the mail has none (e.g. the account size)
        hit += ok
    n = len(rows)
    by = {k: sum(1 for r in rows if r["decided"] == k) for k in ("rules", "fast", "strong", "review")}
    return {"n": n, "by": by, "hit": hit}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="call the real API (needs a key; costs money)")
    args = ap.parse_args()
    os.environ.setdefault("M2L_CONFIG_DIR", str(REPO / "config"))
    if args.live:
        from mail_to_ledger import secretstore as SECRETS
        if not SECRETS.get(SECRETS.ANTHROPIC_KEY):
            raise SystemExit("--live needs M2L_ANTHROPIC_API_KEY (or its _FILE variant, or the keyring)")
    else:
        os.environ["M2L_ANTHROPIC_API_KEY"] = "dry-run"
    truth = expected()
    print(f"{'LIVE' if args.live else 'DRY RUN (stub model, no network)'}\n")
    print("| pass | mails | rules | fast | strong | review | right | cost (USD) |")
    print("|---|---|---|---|---|---|---|---|")
    for rules_on in (True, False):
        rows, cost = run(rules_on, args.live)
        s = score(rows, truth)
        pct = {k: f"{v} ({100 * v / s['n']:.0f} %)" for k, v in s["by"].items()}
        print(f"| rules {'on' if rules_on else 'off'} | {s['n']} | {pct['rules']} | {pct['fast']} | {pct['strong']} "
              f"| {pct['review']} | {s['hit']} of {s['n']} ({100 * s['hit'] / s['n']:.0f} %) | {cost:.4f} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
