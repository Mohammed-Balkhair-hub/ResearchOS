"""A pretend zotero.org for the tests: the handful of web API calls a sync makes, kept in memory.

It behaves like the real service where a sync depends on it: every write raises the library
version, an update must name the version it read, a file goes up in three steps, and an attachment
remembers its file's md5. Used through `httpx.MockTransport`; never imported by the application.
"""

from __future__ import annotations

import hashlib
import json
import random
import string
from urllib.parse import parse_qs

import httpx

STORAGE = "https://storage.zotero.test/upload"


class FakeZotero:
    def __init__(self, key: str = "goodkey", user_id: int = 4242, username: str = "reader", files: bool = True, write: bool = True) -> None:
        self.key, self.user_id, self.username, self.files, self.write = key, user_id, username, files, write
        self.version = 10
        self.items: dict[str, dict] = {}
        self.collections: dict[str, dict] = {}
        self.files_stored: dict[str, bytes] = {}
        self.pending: dict[str, tuple[str, str]] = {}  # upload key → (item key, md5)
        self.uploads: dict[str, bytes] = {}  # upload key → bytes received by storage
        self.refuse_fields: set[str] = set()  # fields this library's schema does not take
        self.quota_full = False
        self.calls: list[str] = []

    # ── helpers the tests use to play the reader working in Zotero ──

    def new_key(self) -> str:
        return "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(8))

    def add(self, data: dict) -> str:
        key = self.new_key()
        self.version += 1
        self.items[key] = {"key": key, "version": self.version, "data": {"key": key, "version": self.version, **data}}
        return key

    def annotate(self, attachment: str, kind: str, position: dict, **fields: str) -> str:
        return self.add({"itemType": "annotation", "parentItem": attachment, "annotationType": kind,
                         "annotationPosition": json.dumps(position), "annotationColor": "#ffd400", **fields})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    # ── the service ──

    def handle(self, request: httpx.Request) -> httpx.Response:
        url, method = request.url, request.method
        self.calls.append(f"{method} {url.path}")
        if str(url).startswith(STORAGE):
            self.uploads[url.params["k"]] = request.content
            return httpx.Response(201)
        if request.headers.get("Zotero-API-Key") != self.key:
            return httpx.Response(403, text="Forbidden")
        if url.path == "/keys/current":
            return httpx.Response(200, json={"key": self.key, "userID": self.user_id, "username": self.username,
                                             "access": {"user": {"library": True, "files": self.files, "notes": True, "write": self.write}}})
        prefix = f"/users/{self.user_id}"
        if not url.path.startswith(prefix):
            return httpx.Response(404, text="Not found")
        path = url.path[len(prefix):]
        parts = [p for p in path.split("/") if p]
        head = {"Last-Modified-Version": str(self.version)}

        if parts[0] == "collections":
            if method == "GET" and len(parts) == 2:
                found = self.collections.get(parts[1])
                return httpx.Response(200, json=found, headers=head) if found else httpx.Response(404, text="Collection not found")
            if method == "POST":
                return self._write(json.loads(request.content), self.collections, head)
        if parts[0] == "items":
            if method == "POST" and len(parts) == 1:
                if not self.write:
                    return httpx.Response(403, text="Write access denied")
                return self._write(json.loads(request.content), self.items, head)
            if method == "GET" and len(parts) == 1:
                keys = (url.params.get("itemKey") or "").split(",")
                return httpx.Response(200, json=[self.items[k] for k in keys if k in self.items], headers=head)
            if method == "GET" and parts[1] == "top":
                q = (url.params.get("q") or "").lower()
                hits = [i for i in self.items.values() if "parentItem" not in i["data"] and q and q[:40] in (i["data"].get("title") or "").lower()]
                return httpx.Response(200, json=hits[:10], headers=head)
            if method == "GET" and len(parts) == 3 and parts[2] == "children":
                if parts[1] not in self.items:
                    return httpx.Response(404, text="Item not found")
                start, limit = int(url.params.get("start") or 0), int(url.params.get("limit") or 25)
                kids = [i for i in self.items.values() if i["data"].get("parentItem") == parts[1]]
                return httpx.Response(200, json=kids[start:start + limit], headers={**head, "Total-Results": str(len(kids))})
            if method == "POST" and len(parts) == 3 and parts[2] == "file":
                return self._file(parts[1], request)
        return httpx.Response(400, text=f"The pretend Zotero does not know {method} {url.path}")

    def _write(self, objects: list[dict], store: dict[str, dict], head: dict) -> httpx.Response:
        if len(objects) > 50:
            return httpx.Response(413, text="Too many items submitted")
        out: dict = {"successful": {}, "success": {}, "unchanged": {}, "failed": {}}
        for index, obj in enumerate(objects):
            i = str(index)
            bad = sorted(self.refuse_fields & set(obj))
            if bad:
                out["failed"][i] = {"code": 400, "message": f"'{bad[0]}' is not a valid field for type '{obj.get('itemType')}'"}
                continue
            key = obj.get("key")
            if key:
                current = store.get(key)
                if not current:
                    out["failed"][i] = {"code": 404, "message": "Item not found"}
                    continue
                if obj.get("version") != current["version"]:
                    out["failed"][i] = {"code": 412, "message": "Item has been modified since specified version"}
                    continue
                self.version += 1
                current["data"].update({k: v for k, v in obj.items() if k not in ("key", "version")})
                current["version"] = current["data"]["version"] = self.version
            else:
                key = self.new_key()
                self.version += 1
                data = {"key": key, "version": self.version, **obj}
                if data.get("itemType") == "attachment":
                    data.setdefault("md5", None)
                current = store[key] = {"key": key, "version": self.version, "data": data}
            out["successful"][i] = current
            out["success"][i] = key
        return httpx.Response(200, json=out, headers={**head, "Last-Modified-Version": str(self.version)})

    def _file(self, key: str, request: httpx.Request) -> httpx.Response:
        item = self.items.get(key)
        if not item:
            return httpx.Response(404, text="Item not found")
        if not self.files:
            return httpx.Response(403, text="File editing access denied")
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        have = item["data"].get("md5")
        if request.headers.get("If-Match"):
            if request.headers["If-Match"] != have:
                return httpx.Response(412, text="ETag does not match current version of file")
        elif request.headers.get("If-None-Match") == "*":
            if have:
                return httpx.Response(412, text="If-None-Match: * set but file exists")
        else:
            return httpx.Response(428, text="If-Match/If-None-Match header not provided")
        if "upload" in form:
            item_key, md5 = self.pending.pop(form["upload"])
            content = self.uploads.pop(form["upload"])
            assert item_key == key and hashlib.md5(content).hexdigest() == md5, "what storage received is not what was announced"
            self.files_stored[key] = content
            self.version += 1
            item["data"]["md5"] = md5
            item["version"] = item["data"]["version"] = self.version
            return httpx.Response(204)
        if self.quota_full:
            return httpx.Response(413, text="File would exceed quota")
        upload_key = self.new_key()
        self.pending[upload_key] = (key, form["md5"])
        return httpx.Response(200, json={"url": f"{STORAGE}?k={upload_key}", "contentType": "application/pdf",
                                         "prefix": "", "suffix": "", "uploadKey": upload_key})
