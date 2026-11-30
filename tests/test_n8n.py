"""examples/n8n: the Code node's signing (sign.js, run with node) matches the server, end to end; the workflow file
uses exactly that code and the header names the server reads."""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mail_to_ledger import inbox, webhook

REPO = Path(__file__).resolve().parents[1]
N8N = REPO / "examples" / "n8n"
SECRET = "whsec-n8n-test-0123456789"  # gitleaks:allow (an invented test value)
MAIL = (REPO / "mail_to_ledger" / "samples" / "mail" / "quillmark_purchase_3.eml").read_bytes()

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def node_sign(raw: bytes, ts: int) -> tuple[str, bytes]:
    """What the n8n Code node computes for this mail: (signature, the body bytes it forwards)."""
    b64url = base64.urlsafe_b64encode(raw).decode().rstrip("=")                  # n8n's RAW format
    script = ("const s = require(process.argv[1]); let d = ''; process.stdin.on('data', c => d += c);"
              "process.stdin.on('end', () => { const b = s.fromBase64url(d.trim());"
              "console.log(JSON.stringify({sig: s.m2lSign(process.argv[2], Number(process.argv[3]), b),"
              "body: b.toString('base64')})); });")
    out = subprocess.run(["node", "-e", script, str(N8N / "sign.js"), SECRET, str(ts)], input=b64url,
                         capture_output=True, text=True, check=True, timeout=30)
    j = json.loads(out.stdout)
    return j["sig"], base64.b64decode(j["body"])


def test_node_and_python_sign_the_same_bytes_the_same_way():
    ts = 1748000000
    sig, body = node_sign(MAIL, ts)
    assert body == MAIL                                                          # base64url round trip is exact
    assert sig == webhook.sign(SECRET, ts, MAIL)


def test_a_mail_signed_by_the_n8n_code_reaches_the_inbox(env, monkeypatch):
    monkeypatch.setenv("M2L_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("M2L_WEBHOOK_HOSTS", "mail-to-ledger")
    from mail_to_ledger.app import create_app
    ts = int(time.time())
    sig, body = node_sign(MAIL, ts)
    r = TestClient(create_app()).post("/api/hooks/mail", content=body, headers={
        "Host": "mail-to-ledger", "content-type": "message/rfc822",
        "x-m2l-timestamp": str(ts), "x-m2l-signature": sig})                    # n8n lowercases header names
    assert r.status_code == 200, r.text
    card = inbox.get(env["db"], r.json()["proposal_id"])
    assert card["kind"] == "purchase" and card["payload"]["amount"] == "944.10"


def test_the_workflow_uses_sign_js_and_the_servers_headers():
    wf = json.loads((N8N / "mail-to-ledger-webhook.json").read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in wf["nodes"]}
    code = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.code")
    assert code["parameters"]["jsCode"] == (N8N / "sign.js").read_text(encoding="utf-8")
    http = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    hdrs = {h["name"]: h["value"] for h in http["parameters"]["headerParameters"]["parameters"]}
    assert hdrs == {"Content-Type": "message/rfc822", "X-M2L-Timestamp": "={{ $json.timestamp }}",
                    "X-M2L-Signature": "={{ $json.signature }}"}
    assert http["parameters"]["url"].endswith("/api/hooks/mail")
    assert http["parameters"]["inputDataFieldName"] == "mail" and "binary: { mail:" in code["parameters"]["jsCode"]
    imap = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.emailReadImap")
    assert imap["parameters"]["format"] == "raw"
    chain = [wf["connections"][a]["main"][0][0]["node"] for a in (imap["name"], code["name"])]
    assert chain == [code["name"], http["name"]] and set(nodes) == {imap["name"], code["name"], http["name"]}
