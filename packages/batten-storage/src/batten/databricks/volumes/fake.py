"""An in-memory Files API for tests and for hosts' own labs. It models only what the Files API
pages document; everything they leave open is a named switch, never a hidden default, so a
workspace run can decide each one. The fake serializes requests under a lock: it proves the
adapter sends the right headers and handles the loser, not the service's commit-point atomicity."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.utils import formatdate
from urllib.parse import unquote

from ._api import FilesBounds

Path = tuple[str, ...]


@dataclass
class Switches:
    """Each unverified assumption about the real service, as a switch."""

    etag_mode: str = "content"  # "content" hash, or "revision" counter (P3)
    weak_etag: bool = False  # P3
    send_etag: bool = (
        True  # P3: the 2.0 API sends none (probed on a workspace, 2026-12-08)
    )
    ignore_range: bool = False  # P6: answer 200 to a ranged request
    list_unordered: bool = False  # P7
    no_multipart: bool = False  # P10/P14
    put_creates_parents: bool = False  # P9
    status_for_missing_parent: int = 404  # P9
    overwrite_unconditional: bool = True  # P4: unconditional PUT replaces
    conditions_at_complete: bool = (
        True  # multipart conditions are evaluated at complete
    )
    drop_response_after_commit: int = 0  # lost responses, applied then raised
    fail_after_bytes: int | None = None  # next GET stream breaks after this many bytes
    rate_limit_after: int | None = None  # every request after N answers 429 (P13)
    latency: float = 0.0


@dataclass
class Logged:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    size: int


@dataclass
class _File:
    data: bytes
    etag: str
    mtime: float


@dataclass
class _Upload:
    path: Path
    headers: dict[str, str]
    parts: dict[int, tuple[bytes, str]] = field(default_factory=dict)


class FakeResponse:
    def __init__(
        self,
        status: int,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        break_after: int | None = None,
    ) -> None:
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.headers.setdefault("content-length", str(len(body)))
        self._body, self._at, self._break = body, 0, break_after
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        end = len(self._body) if size < 0 else self._at + size
        if self._break is not None and end > self._break:
            self._break = None
            raise ConnectionError("fabricated connection reset")
        chunk = self._body[self._at : end]
        self._at += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


def _split(path: str) -> tuple[str, Path]:
    kind, _, rest = path.partition("/")
    return kind, tuple(unquote(p) for p in rest.split("/") if p)


class FakeFilesApi:
    def __init__(
        self,
        bounds: FilesBounds | None = None,
        switches: Switches | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.bounds = bounds or FilesBounds("3.0", 16, 1 << 20, 10_000, 1000, 1 << 24)
        self.switches = switches or Switches()
        self.files: dict[Path, _File] = {}
        self.directories: set[Path] = set()
        self.uploads: dict[str, _Upload] = {}
        self.requests: list[Logged] = []
        self._lock, self._revision = threading.Lock(), 0
        self._clock = clock

    def now(self) -> float:
        return time.time() if self._clock is None else self._clock()

    # -- the port -----------------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FakeResponse:
        sent = {k.lower(): v for k, v in (headers or {}).items()}
        q = dict(query or {})
        with self._lock:
            self.requests.append(Logged(method, path, q, sent, len(body or b"")))
            if self.switches.latency:
                time.sleep(self.switches.latency)
            limit = self.switches.rate_limit_after
            if limit is not None and len(self.requests) > limit:
                return FakeResponse(429, {"retry-after": "1"})
            response = self._route(method, path, q, sent, body or b"")
            if method in {"PUT", "POST", "DELETE"} and 200 <= response.status < 300:
                if self.switches.drop_response_after_commit > 0:
                    self.switches.drop_response_after_commit -= 1
                    raise TimeoutError("fabricated lost response")
            return response

    # -- routing ------------------------------------------------------------------
    def _route(
        self, method: str, path: str, q: dict[str, str], h: dict[str, str], body: bytes
    ) -> FakeResponse:
        kind, target = _split(path)
        if kind == "directories":
            return self._directory(method, target, q)
        if method in {"GET", "HEAD"}:
            return self._read(method, target, h)
        if method == "DELETE":
            return self._delete(target, h)
        if method == "POST":
            return self._upload_action(target, q, h, body)
        if "upload_id" in q:
            return self._part(q, body)
        return self._put(target, q, h, body)

    def _tag(self, data: bytes) -> str:
        self._revision += 1
        if self.switches.etag_mode == "revision":
            core = f"r{self._revision}"
        else:
            core = hashlib.sha256(data).hexdigest()[:32]
        return ('W/"' if self.switches.weak_etag else '"') + core + '"'

    def _check(self, found: _File | None, h: dict[str, str]) -> FakeResponse | None:
        match, none_match = h.get("if-match"), h.get("if-none-match")
        if match is not None:
            if found is None:
                return FakeResponse(404)
            if match != "*" and match != found.etag:
                return FakeResponse(412)
        if none_match == "*" and found is not None:
            return FakeResponse(412)
        return None

    def _commit(self, target: Path, data: bytes) -> FakeResponse:
        tag = self._tag(data)
        self.files[target] = _File(data, tag, self.now())
        return FakeResponse(200, {"etag": tag} if self.switches.send_etag else {})

    def _parent_problem(self, target: Path) -> FakeResponse | None:
        parent = target[:-1]
        if any(parent[:i] in self.files for i in range(1, len(parent) + 1)):
            return FakeResponse(409)
        if parent and parent not in self.directories:
            if not self.switches.put_creates_parents:
                return FakeResponse(self.switches.status_for_missing_parent)
            self._mkdir(parent)
        return None

    def _put(
        self, target: Path, q: dict[str, str], h: dict[str, str], body: bytes
    ) -> FakeResponse:
        problem = self._parent_problem(target)
        if problem is not None:
            return problem
        found = self.files.get(target)
        refused = self._check(found, h)
        if refused is not None:
            return refused
        if found is not None and not h and not self.switches.overwrite_unconditional:
            if q.get("overwrite") != "true":
                return FakeResponse(409)
        return self._commit(target, body)

    def _read(self, method: str, target: Path, h: dict[str, str]) -> FakeResponse:
        found = self.files.get(target)
        refused = self._check(found, {k: v for k, v in h.items() if k == "if-match"})
        if refused is not None or found is None:
            return refused or FakeResponse(404)
        base = {"last-modified": formatdate(int(found.mtime), usegmt=True)}
        if self.switches.send_etag:
            base["etag"] = found.etag
        data, size = found.data, len(found.data)
        spec = h.get("range")
        if spec is None or self.switches.ignore_range:
            return self._body(method, 200, base, data)
        start_text, _, end_text = spec.removeprefix("bytes=").partition("-")
        start = int(start_text)
        if start >= size:
            return FakeResponse(416, {"content-range": f"bytes */{size}"})
        end = min(int(end_text) if end_text else size - 1, size - 1)
        headers = {**base, "content-range": f"bytes {start}-{end}/{size}"}
        return self._body(method, 206, headers, data[start : end + 1])

    def _body(
        self, method: str, status: int, headers: dict[str, str], data: bytes
    ) -> FakeResponse:
        headers = {**headers, "content-length": str(len(data))}
        if method == "HEAD":
            return FakeResponse(status, headers)
        broken, self.switches.fail_after_bytes = self.switches.fail_after_bytes, None
        return FakeResponse(status, headers, data, broken)

    def _delete(self, target: Path, h: dict[str, str]) -> FakeResponse:
        found = self.files.get(target)
        if found is None and "if-match" not in h:
            return FakeResponse(204)
        refused = self._check(found, h)
        if refused is not None:
            return refused
        del self.files[target]
        return FakeResponse(204)

    def _mkdir(self, target: Path) -> None:
        for i in range(1, len(target) + 1):
            self.directories.add(target[:i])

    def _directory(self, method: str, target: Path, q: dict[str, str]) -> FakeResponse:
        if method == "PUT":
            if any(target[:i] in self.files for i in range(1, len(target) + 1)):
                return FakeResponse(409)
            self._mkdir(target)
            return FakeResponse(204)
        return self._listing(target, q)

    def _children(self, target: Path) -> dict[str, tuple[bool, _File | None]]:
        found: dict[str, tuple[bool, _File | None]] = {}
        for path, file in self.files.items():
            if path[: len(target)] == target and len(path) == len(target) + 1:
                found[path[-1]] = (False, file)
        for path in self.directories:
            if path[: len(target)] == target and len(path) > len(target):
                found.setdefault(path[len(target)], (True, None))
        return found

    def _listing(self, target: Path, q: dict[str, str]) -> FakeResponse:
        if target not in self.directories:
            return FakeResponse(404)
        cap = self.bounds.max_list_page
        size = int(q.get("page_size", "0"))
        size = cap if size <= 0 or size > cap else size
        names = sorted(self._children(target), reverse=self.switches.list_unordered)
        start = 0
        if "page_token" in q:
            token = json.loads(base64.urlsafe_b64decode(q["page_token"]))
            if token[1] != size:
                return FakeResponse(400)
            start = token[0]
        chosen = names[start : start + size]
        contents = []
        children = self._children(target)
        for name in chosen:
            is_dir, file = children[name]
            entry: dict[str, object] = {"name": name, "is_directory": is_dir}
            if file is not None:
                entry["file_size"] = len(file.data)
                entry["last_modified"] = int(file.mtime * 1000)
            contents.append(entry)
        page: dict[str, object] = {"contents": contents}
        if start + size < len(names):
            raw = json.dumps([start + size, size]).encode()
            page["next_page_token"] = base64.urlsafe_b64encode(raw).decode()
        return FakeResponse(200, {}, json.dumps(page).encode())

    def _part(self, q: dict[str, str], body: bytes) -> FakeResponse:
        upload = self.uploads.get(q["upload_id"])
        number = int(q.get("part_number", "0"))
        if upload is None:
            return FakeResponse(404)
        if not 1 <= number <= self.bounds.max_parts:
            return FakeResponse(400)
        tag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
        upload.parts[number] = (body, tag)
        return FakeResponse(200, {"etag": tag})

    def _initiate(self, target: Path, h: dict[str, str]) -> FakeResponse:
        problem = self._parent_problem(target)
        if problem is None and not self.switches.conditions_at_complete:
            problem = self._check(self.files.get(target), h)
        if problem is not None:
            return problem
        upload_id = uuid.uuid4().hex
        self.uploads[upload_id] = _Upload(target, h)
        return FakeResponse(200, {}, json.dumps({"upload_id": upload_id}).encode())

    def _upload_action(
        self, target: Path, q: dict[str, str], h: dict[str, str], body: bytes
    ) -> FakeResponse:
        action, upload_id = q.get("action"), q.get("upload_id", "")
        if self.switches.no_multipart:
            return FakeResponse(400)
        if action == "initiate-upload":
            return self._initiate(target, h)
        upload = self.uploads.get(upload_id)
        if upload is None:
            return FakeResponse(404)
        if action == "abort-upload":
            del self.uploads[upload_id]
            return FakeResponse(204)
        if action == "complete-upload":
            return self._complete(upload_id, upload, body)
        return FakeResponse(400)

    def _complete(self, upload_id: str, upload: _Upload, body: bytes) -> FakeResponse:
        manifest = json.loads(body or b"{}").get("parts", [])
        wanted = [(p["part_number"], p["etag"]) for p in manifest]
        held = [(n, upload.parts[n][1]) for n in sorted(upload.parts)]
        if wanted != held or not wanted:
            return FakeResponse(400)
        refused = self._check(self.files.get(upload.path), upload.headers)
        if refused is not None:
            return refused
        data = b"".join(upload.parts[n][0] for n, _ in held)
        del self.uploads[upload_id]
        return self._commit(upload.path, data)


__all__ = ["FakeFilesApi", "FakeResponse", "Switches"]
