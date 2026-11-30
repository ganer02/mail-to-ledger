"""An email's raw bytes -> headers, plain text, attachments; and the redaction that keeps passwords out.

CREDENTIAL EMAILS CARRY PASSWORDS. A firm may send the login, the server and the trading and investor passwords in
one mail. The app keeps the login and the server and never keeps a password in its database, a receipt, a log or a
backup. So every text that leaves this module is redacted: the value after any password-like key is replaced with
[redacted]; a message where such a key was found is flagged `password_like`, and then neither its raw form nor its
HTML is saved anywhere, only the redacted text.

The message's links come along for extraction only (some firms put the login only in a link, and the server in a
download link); a link with a password-, token- or key-like query parameter is dropped, and links are never stored.
"""
from __future__ import annotations

import email
import email.policy
import html
import re
from datetime import datetime
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Optional
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
_STRONG_KEYS = r"(?:master\s*password|investor\s*password|trading\s*password|passwor[dt]|passwort|kennwort|passcode|" \
               r"otp|2fa\s*code|verification\s*code|security\s*code)"
# words that are also plain English ("pay after you pass.", "the master account"): a key only before ':' or '='
_WEAK_KEYS = r"(?:pass|pin|investor|master)"
SECRET_KEYS = rf"(?:{_STRONG_KEYS}|{_WEAK_KEYS})"
# "Your password is: X": the separator may be 'is' AND a colon, so the colon is never taken as the value
_SECRET_RES = (re.compile(rf"(?i)\b({_STRONG_KEYS})\b(\s*(?:is\b|ist\b)?\s*[:=\-]?\s*)(\S+)"),
               re.compile(rf"(?i)\b({_WEAK_KEYS})\b(\s*[:=]\s*)(\S+)"))
_KEY_ONLY = re.compile(rf"(?i)^\s*({SECRET_KEYS})\s*[:=]?\s*$")


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag in ("td", "th"):
            self.out.append(" ")
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def _html(s: str) -> tuple[str, list[str]]:
    p = _Text()
    try:
        p.feed(s)
        p.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", s), []
    txt = html.unescape("".join(p.out))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln), p.links


def html_to_text(s: str) -> str:
    return _html(s)[0]


_TAG_RE = re.compile(r"(?i)<(?:html|head|body|table|tbody|tr|td|div|p|span|style|br)\b")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
_SECRET_URL = re.compile(r"(?i)[?&#](?:[a-z_]*pass[a-z_]*|pwd|pin|otp|token|key|secret)=")


def _looks_like_html(s: str) -> bool:
    """Some senders' text/plain part is their HTML source half-converted (tags, CSS, markdown links): read the HTML
    instead."""
    return len(_TAG_RE.findall(s)) >= 5


def redact(text: str) -> tuple[str, bool]:
    """(text with every password-like value replaced, whether any was found). Also catches a key on one line and its
    value on the next, which is how table-shaped credential mails come out of html_to_text."""
    found = False
    lines = text.splitlines()
    out = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        key = _KEY_ONLY.match(ln)
        if key and i + 1 < len(lines):
            nxt = lines[i + 1]
            found = True
            if _KEY_ONLY.match(nxt):            # an empty value cell: the next line is the next key, redacted in turn
                out.append(ln)
                i += 1
                continue
            out.append(ln)
            out.append("[redacted]")
            i += 2
            continue

        def rep(m):
            nonlocal found
            found = True
            return f"{m.group(1)}{m.group(2) or ': '}[redacted]"
        for rx in _SECRET_RES:
            ln = rx.sub(rep, ln)
        out.append(ln)
        i += 1
    return "\n".join(out), found


def parse(raw: bytes) -> dict:
    """The redacted message. Nothing in it holds a password."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    frm = parseaddr(str(msg.get("From", "")))[1].lower()
    subj = str(msg.get("Subject", "") or "")
    try:
        dt = parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        dt = None
    plain, htmls, atts = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = (part.get_content_disposition() or "").lower()
        ctype = part.get_content_type()
        fname = part.get_filename()
        if disp == "attachment" or (fname and ctype not in ("text/plain", "text/html")):
            try:
                atts.append({"filename": fname or "attachment", "mime": ctype, "data": part.get_payload(decode=True)
                             or b""})
            except Exception:
                pass
            continue
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if ctype == "text/plain":
            plain.append(str(content))
        elif ctype == "text/html":
            htmls.append(str(content))
    text = "\n".join(plain).strip()
    html_text, links = _html("\n".join(htmls)) if htmls else ("", [])
    if not text or (_looks_like_html(text) and htmls):
        text = html_text
    elif _looks_like_html(text):
        text, links = _html(text)
    links = [u for u in dict.fromkeys(links + _URL_RE.findall("\n".join(plain))) if not _SECRET_URL.search(u)][:300]
    red, pw = redact(text)
    red_subj, pw2 = redact(subj)
    # `links` are for extraction only (a login or server that is only in a URL); they are never stored
    return {"from": frm, "domain": frm.split("@")[-1] if "@" in frm else "", "subject": red_subj,
            "date": dt, "text": red, "password_like": pw or pw2, "attachments": atts,
            "links": links}


def berlin_date(dt: Optional[datetime], fallback_ms: int = 0) -> str:
    if dt is None:
        if not fallback_ms:
            return datetime.now(BERLIN).date().isoformat()
        dt = datetime.fromtimestamp(fallback_ms / 1000, BERLIN)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BERLIN)
    return dt.astimezone(BERLIN).date().isoformat()
