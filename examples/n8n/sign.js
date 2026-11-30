// mail-to-ledger: sign a raw mail for POST /api/hooks/mail.
//
// This file is the whole code of the workflow's Code node (mode "Run Once for Each Item"). n8n's Email Trigger
// (IMAP) in format "RAW" puts the message into `raw` as a base64url string; this turns it back into bytes, signs
// "<timestamp>." + the bytes with HMAC-SHA256 and the webhook secret, and hands the bytes on as binary `mail` for
// the HTTP Request node. tests/test_n8n.py runs the functions below with node and checks the signature against
// mail_to_ledger.webhook.sign.
//
// Self-hosted n8n: allow the built-in module with NODE_FUNCTION_ALLOW_BUILTIN=crypto, and give the secret to the
// n8n process as M2L_WEBHOOK_SECRET (the Code node reads it from $env).
const crypto = require('crypto');

function m2lSign(secret, timestamp, body) {
  const mac = crypto.createHmac('sha256', secret);
  mac.update(Buffer.concat([Buffer.from(`${timestamp}.`, 'ascii'), body]));
  return 'sha256=' + mac.digest('hex');
}

function fromBase64url(s) {
  return Buffer.from(String(s).replace(/-/g, '+').replace(/_/g, '/'), 'base64');
}

if (typeof $json !== 'undefined') {            // running inside n8n
  const body = fromBase64url($json.raw);
  const timestamp = Math.floor(Date.now() / 1000);
  return {
    json: { timestamp: String(timestamp), signature: m2lSign($env.M2L_WEBHOOK_SECRET, timestamp, body) },
    binary: { mail: { data: body.toString('base64'), mimeType: 'message/rfc822', fileName: 'mail.eml' } },
  };
}

module.exports = { m2lSign, fromBase64url };
