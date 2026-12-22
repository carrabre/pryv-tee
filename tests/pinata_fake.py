"""In-memory stand-in for the Pinata v3 HTTP API used by `pinata.pinata_httpx`.

Covers groups, uploads with keyvalues, newest-first keyvalue listings with
page tokens, deletes and signed downloads. Shared by the account-key storage
tests and the pryv-chat-ui local rehearsal (tests/local/account-keys-tee.py).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import threading
from urllib.parse import urlparse


class FakeResponse:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return json.loads(self.text)


class FakePinata:
    def __init__(self, max_page_size: int = 1000):
        self.max_page_size = max_page_size
        self.files: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.groups: dict[str, str] = {}
        self._sequence = itertools.count(1)
        self._lock = threading.Lock()

    def objects(self, **keyvalues: str) -> list[dict]:
        """Stored objects matching keyvalues, newest first."""
        with self._lock:
            matches = [
                record
                for record in self.files.values()
                if all(record["keyvalues"].get(key) == value for key, value in keyvalues.items())
            ]
        return sorted(matches, key=lambda record: record["sequence"], reverse=True)

    def document(self, record: dict) -> dict:
        return json.loads(self.blobs[record["cid"]])

    def get(self, url, params=None, **_kwargs):
        parsed = urlparse(str(url))
        if parsed.path.endswith("/groups/private"):
            groups = [{"id": group_id, "name": name} for name, group_id in self.groups.items()]
            return FakeResponse(200, {"data": {"groups": groups}})
        if parsed.path.endswith("/files/private"):
            return self._list(params or {})
        if parsed.path.startswith("/files/"):
            blob = self.blobs.get(parsed.path.rsplit("/", 1)[-1])
            if blob is None:
                return FakeResponse(404, {"error": {"message": "not found"}})
            return FakeResponse(200, json.loads(blob))
        return FakeResponse(404, {"error": {"message": "unknown route"}})

    def post(self, url, data=None, files=None, json=None, **_kwargs):
        path = urlparse(str(url)).path
        if path.endswith("/groups/private"):
            with self._lock:
                group_id = self.groups.setdefault(json["name"], f"group-{next(self._sequence)}")
            return FakeResponse(201, {"data": {"id": group_id}})
        if path.endswith("/files/private/download_link"):
            cid = json["url"].rsplit("/", 1)[-1]
            return FakeResponse(200, {"data": f"https://gateway.fake/files/{cid}?signature=test"})
        if path.endswith("/files") and files:
            return self._upload(data or {}, files["file"])
        return FakeResponse(404, {"error": {"message": "unknown route"}})

    def delete(self, url, **_kwargs):
        file_id = urlparse(str(url)).path.rsplit("/", 1)[-1]
        with self._lock:
            found = self.files.pop(file_id, None)
        return FakeResponse(200 if found else 404, {"data": None})

    def _upload(self, form: dict, file_part) -> FakeResponse:
        _name, stream, _mime = file_part
        body = stream.read()
        json.loads(body)
        cid = "bafy" + hashlib.sha256(body).hexdigest()[:52]
        with self._lock:
            sequence = next(self._sequence)
            record = {
                "id": f"file-{sequence:06d}",
                "cid": cid,
                "name": form.get("name"),
                "group_id": form.get("group_id"),
                "keyvalues": json.loads(form.get("keyvalues") or "{}"),
                "created_at": f"2026-12-20T00:00:00.{sequence:06d}Z",
                "sequence": sequence,
            }
            self.blobs[cid] = body
            self.files[record["id"]] = record
        return FakeResponse(200, {"data": {key: value for key, value in record.items() if key != "sequence"}})

    def _list(self, params: dict) -> FakeResponse:
        filters = {key[len("keyvalues[") : -1]: value for key, value in params.items() if key.startswith("keyvalues[")}
        with self._lock:
            matches = [
                record
                for record in self.files.values()
                if record["group_id"] == params.get("group")
                and all(record["keyvalues"].get(key) == value for key, value in filters.items())
            ]
        matches.sort(key=lambda record: record["sequence"], reverse=("ASC" != str(params.get("order", "DESC")).upper()))
        start = int(params.get("pageToken") or 0)
        size = min(int(params.get("limit") or 10), self.max_page_size)
        page = matches[start : start + size]
        token = str(start + size) if start + size < len(matches) else None
        files = [{key: value for key, value in record.items() if key != "sequence"} for record in page]
        return FakeResponse(200, {"data": {"files": files, "next_page_token": token}})
