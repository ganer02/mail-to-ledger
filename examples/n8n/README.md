# n8n: from an IMAP mailbox to the webhook inbox

An example for mailboxes that are not Gmail: n8n watches an IMAP folder and hands each new mail to mail-to-ledger's [webhook inbox](../../README.md#webhook-inbox). There the mail takes the same path as one from Gmail.

```
Email Trigger (IMAP), format RAW  →  Code: sign.js  →  HTTP Request: POST /api/hooks/mail
```

| File | What |
|---|---|
| `mail-to-ledger-webhook.json` | the workflow to import |
| `sign.js` | the Code node's whole code. It decodes the raw mail, signs `"<timestamp>."` + the bytes with HMAC-SHA256, and passes the bytes on as the binary field `mail` |

## Setup

**On the n8n host (self-hosted)**, set two environment variables:

- `NODE_FUNCTION_ALLOW_BUILTIN=crypto`, so the Code node may `require('crypto')`;
- `M2L_WEBHOOK_SECRET`, the same secret mail-to-ledger has. The Code node reads it from `$env`.

**In n8n:**

1. Import the workflow.
2. Add an IMAP credential to the first node, and set the mailbox to the folder your mail filter fills.
3. Point the HTTP Request node's URL at your mail-to-ledger.

**In mail-to-ledger:**

- Set `M2L_WEBHOOK_SECRET`.
- Add the host name n8n uses for it to `M2L_WEBHOOK_HOSTS` (accepted for the webhook path only).

## What is tested, and what is not

`tests/test_n8n.py` covers the signing:

- it runs `sign.js` with Node on a sample mail, encoded the way n8n's RAW format delivers it (base64url);
- it checks that the signature equals the server's;
- it posts the signed mail to the app and checks that the right inbox card comes out.

It also checks that the workflow file embeds exactly `sign.js` and sends the three headers the server reads.

**Not tested:** the workflow has **not** been imported into a running n8n. n8n's documentation names its fields by their labels, not by the JSON keys the export uses, so the node parameters (`format`, `postProcessAction`, `contentType`, `inputDataFieldName`) follow the usual export shape and may need a fix after import. Check each node once before switching the workflow on.
