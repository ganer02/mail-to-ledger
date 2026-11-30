"""The ONLY Gmail client in the tracker: read-only, and bound to one label.

It can list the label's messages, follow the label's history, and fetch a message's raw form. It has no method that
modifies, sends, labels or trashes anything, and every fetched message is checked to still carry the label before it
is returned; one that does not is dropped. The token's scope (gmail.readonly) already forbids writes; the label bound
is ours to keep, and tests/test_mail.py pins each URL this class may call.
"""
from __future__ import annotations

import base64
import re
import time
from typing import Callable, Iterator, Optional

BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
# the only paths under BASE this client may GET: the label list, the profile, the message list, the history, and ONE
# message by id. Anything longer (".../modify", ".../trash", attachments of other mail) is refused before it is sent.
ALLOWED = re.compile(r"^/(labels|profile|messages|history|messages/[A-Za-z0-9_-]{1,64})$")
MIN_GAP_S = 0.2                                                 # 5 requests a second


class LabelMissing(RuntimeError):
    pass


class LabelBoundGmail:
    def __init__(self, get: Callable[[str, dict], dict], label_name: str):
        """`get(url, params) -> json` is the transport (an AuthorizedSession wrapper, or a fake in tests)."""
        self._get_raw = get
        self.label_name = label_name
        self._label_id: Optional[str] = None
        self._last = 0.0

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        if not ALLOWED.match(path):
            raise PermissionError(f"not a read path this client may use: {path}")
        gap = MIN_GAP_S - (time.monotonic() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.monotonic()
        return self._get_raw(BASE + path, params or {})

    @property
    def label_id(self) -> str:
        if self._label_id is None:
            labels = self._get("/labels").get("labels") or []
            hit = next((l for l in labels if l.get("name") == self.label_name), None)
            if hit is None:
                raise LabelMissing(f"no Gmail label named {self.label_name!r}: create it and a filter that applies it")
            self._label_id = hit["id"]
        return self._label_id

    def profile_history_id(self) -> str:
        return str(self._get("/profile").get("historyId"))

    def list_page(self, page_token: Optional[str] = None, max_results: int = 100) -> tuple[list[str], Optional[str]]:
        params = {"labelIds": self.label_id, "maxResults": max_results}
        if page_token:
            params["pageToken"] = page_token
        r = self._get("/messages", params)
        return [m["id"] for m in r.get("messages") or []], r.get("nextPageToken")

    def history_ids(self, start_history_id: str) -> tuple[list[str], str]:
        """Message ids added to the label since `start_history_id`, and the new history id. Raises KeyError when the
        start id is too old (Gmail answers 404): then the caller lists the label again."""
        ids, token, newest = [], None, start_history_id
        while True:
            params = {"startHistoryId": start_history_id, "labelId": self.label_id,
                      "historyTypes": ["messageAdded", "labelAdded"]}
            if token:
                params["pageToken"] = token
            r = self._get("/history", params)
            for h in r.get("history") or []:
                for key in ("messagesAdded", "labelsAdded"):
                    for m in h.get(key) or []:
                        msg = m.get("message") or {}
                        if self.label_id in (msg.get("labelIds") or [self.label_id]):
                            ids.append(msg["id"])
            newest = str(r.get("historyId") or newest)
            token = r.get("nextPageToken")
            if not token:
                break
        seen, out = set(), []
        for i in ids:
            if i not in seen:
                seen.add(i)
                out.append(i)
        return out, newest

    def raw(self, msg_id: str) -> Optional[dict]:
        """{id, thread_id, internal_ms, history_id, raw: bytes}, or None if the message no longer has the label."""
        r = self._get(f"/messages/{msg_id}", {"format": "raw"})
        if self.label_id not in (r.get("labelIds") or []):
            return None
        data = r.get("raw") or ""
        pad = "=" * (-len(data) % 4)
        return {"id": r["id"], "thread_id": r.get("threadId"), "internal_ms": int(r.get("internalDate") or 0),
                "history_id": str(r.get("historyId") or ""), "raw": base64.urlsafe_b64decode(data + pad)}

    def all_ids(self) -> Iterator[list[str]]:
        tok = None
        while True:
            ids, tok = self.list_page(tok)
            yield ids
            if not tok:
                return


def session_transport(sess) -> Callable[[str, dict], dict]:
    """Wrap a google AuthorizedSession as the read-only transport. Raises KeyError on 404, for history restarts."""
    def get(url: str, params: dict) -> dict:
        r = sess.get(url, params=params, timeout=30)
        if r.status_code == 404:
            raise KeyError(url)
        r.raise_for_status()
        return r.json()
    return get
