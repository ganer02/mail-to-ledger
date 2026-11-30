"""Google Drive, `drive.file` scope: the app sees and touches only files it created itself.

Everything goes into one folder ("Mail to ledger backups") that this app creates. Uploads are multipart below
5 MB and resumable above. Deleting is offered only for files this app created (the scope allows nothing else anyway).
"""
from __future__ import annotations

import json
from typing import Optional

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "Mail to ledger backups"
FOLDER_MIME = "application/vnd.google-apps.folder"


class Drive:
    def __init__(self, sess):
        """`sess` is a google AuthorizedSession (or a fake with get/post/patch/delete/put in tests)."""
        self.s = sess
        self._folder: Optional[str] = None

    def folder_id(self) -> str:
        if self._folder:
            return self._folder
        q = f"name = '{FOLDER}' and mimeType = '{FOLDER_MIME}' and trashed = false"
        r = self.s.get(API, params={"q": q, "fields": "files(id,name)", "spaces": "drive"}, timeout=30)
        r.raise_for_status()
        files = r.json().get("files") or []
        if files:
            self._folder = files[0]["id"]
        else:
            r = self.s.post(API, json={"name": FOLDER, "mimeType": FOLDER_MIME}, params={"fields": "id"}, timeout=30)
            r.raise_for_status()
            self._folder = r.json()["id"]
        return self._folder

    def upload(self, name: str, data: bytes, existing_id: Optional[str] = None) -> str:
        meta = {"name": name}
        if not existing_id:
            meta["parents"] = [self.folder_id()]
        if len(data) <= 5 * 1024 * 1024:
            boundary = "m2lbackupboundary"
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                    f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + data + \
                f"\r\n--{boundary}--".encode()
            url = f"{UPLOAD}/{existing_id}" if existing_id else UPLOAD
            method = self.s.patch if existing_id else self.s.post
            r = method(url, params={"uploadType": "multipart", "fields": "id"}, data=body,
                       headers={"Content-Type": f"multipart/related; boundary={boundary}"}, timeout=120)
            r.raise_for_status()
            return r.json()["id"]
        url = f"{UPLOAD}/{existing_id}" if existing_id else UPLOAD
        method = self.s.patch if existing_id else self.s.post
        r = method(url, params={"uploadType": "resumable"}, json=meta,
                   headers={"X-Upload-Content-Type": "application/octet-stream",
                            "X-Upload-Content-Length": str(len(data))}, timeout=60)
        r.raise_for_status()
        loc = r.headers["Location"]
        r = self.s.put(loc, data=data, headers={"Content-Type": "application/octet-stream"}, timeout=600)
        r.raise_for_status()
        return r.json()["id"]

    def list(self) -> list[dict]:
        out, tok = [], None
        while True:
            params = {"q": f"'{self.folder_id()}' in parents and trashed = false",
                      "fields": "nextPageToken, files(id,name,size,modifiedTime)", "pageSize": 1000}
            if tok:
                params["pageToken"] = tok
            r = self.s.get(API, params=params, timeout=30)
            r.raise_for_status()
            j = r.json()
            out += j.get("files") or []
            tok = j.get("nextPageToken")
            if not tok:
                return out

    def download(self, file_id: str) -> bytes:
        r = self.s.get(f"{API}/{file_id}", params={"alt": "media"}, timeout=600)
        r.raise_for_status()
        return r.content

    def delete(self, file_id: str) -> None:
        r = self.s.delete(f"{API}/{file_id}", timeout=30)
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()
