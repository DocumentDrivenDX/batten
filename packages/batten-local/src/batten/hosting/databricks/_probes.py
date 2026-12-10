"""Probes P1-P14: the questions about the Files API that only a workspace can answer.

Run by an operator against a scratch Unity Catalog volume, never as part of the PR gate:

    uv run python -m batten.hosting.databricks._probes --plan
    databricks auth token --profile ashlar-dev --output json | jq -r .access_token > "$TOKEN_FILE"
    uv run python -m batten.hosting.databricks._probes --host https://<ashlar-dev host> \\
        --token-file "$TOKEN_FILE" --volume /Volumes/<c>/<s>/batten-test-objects

`--plan` prints what a run would create and touches nothing. A run uses a token for the
Databricks CLI profile `ashlar-dev` only (never `erg-prod`), writes only under
`<volume>/batten-test-<run id>/`, and removes that directory at the end (`--keep` leaves it).
Each probe prints what it observed; nothing is written to disk. What a probe shows decides a
constant in `batten.databricks.volumes._cohort` by a code change, never by configuration."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import unicodedata
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from batten.databricks.volumes import FilesBounds

from ._files import HttpFilesApi

TIMEOUT = 60.0
MB = 1024 * 1024

PLAN = """\
Creates, under <volume>/batten-test-<run id>/ only (the volume must already exist and its
name must contain 'batten-test-'):
  - small files (a few bytes) and directories for P1-P4, P6-P9, P11, P13 (a few hundred requests)
  - two 8 MB files for P5
  - two multipart uploads of two 5 MB parts each, one aborted, one completed, for P10
  - about 40 key-matrix files for P8
Reads: a token file for profile ashlar-dev, made with `databricks auth token`.
Needs a second, read-only token (file named by --readonly-token-file) for P12; without it P12 is skipped.
P14 only reports how the V3 path and the V2 path answer; the preview switch is the workspace admin's.
Deletes the run directory at the end. Costs: a few tens of MB of volume storage for minutes."""


@dataclass
class Reply:
    status: int
    headers: Mapping[str, str]
    body: bytes

    @property
    def etag(self) -> str:
        return self.headers.get("etag", "")


@dataclass
class Run:
    api: HttpFilesApi
    root: str
    out: list[str] = field(default_factory=list)
    made: set[str] = field(default_factory=set)
    readonly_token: str = ""

    def call(
        self,
        method: str,
        rel: str,
        *,
        kind: str = "files",
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> Reply:
        path = f"{kind}{quote(self.root + rel, safe='/')}"
        try:
            response = self.api.request(
                method,
                path,
                query=query,
                headers=headers,
                body=body,
                timeout=TIMEOUT,
            )
        except OSError as error:
            return Reply(0, {}, repr(error).encode())
        try:
            return Reply(response.status, response.headers, response.read())
        except OSError as error:  # headers arrived but the body broke off: status -1
            return Reply(-1, response.headers, repr(error).encode())
        finally:
            response.close()

    def say(self, probe: str, text: str) -> None:
        line = f"{probe}: {text}"
        self.out.append(line)
        print(line, flush=True)

    def mkdir(self, rel: str) -> None:
        """`mkdir -p` through the documented directories endpoint, once per directory."""
        parts = rel.strip("/").split("/")
        for n in range(len(parts) + 1):
            here = "/" + "/".join(parts[:n]) if n else ""
            if here not in self.made:
                self.call("PUT", here + "/", kind="directories")
                self.made.add(here)

    def put(
        self, rel: str, data: bytes, *, parents: bool = True, **headers: str
    ) -> Reply:
        if parents:
            self.mkdir(rel.rsplit("/", 1)[0])
        return self.call("PUT", rel, headers=headers, body=data)

    def race(self, calls: list[Callable[[], Reply]]) -> list[int]:
        statuses = [-1] * len(calls)
        barrier = threading.Barrier(len(calls))

        def work(index: int) -> None:
            barrier.wait()
            statuses[index] = calls[index]().status

        threads = [threading.Thread(target=work, args=(i,)) for i in range(len(calls))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return sorted(statuses)


def p1(run: Run) -> None:
    rounds, bad = 20, 0
    for n in range(rounds):
        key = f"/p1/{n}"
        statuses = run.race([
            lambda key=key: run.put(key, b"a", **{"if-none-match": "*"}),
            lambda key=key: run.put(key, b"b", **{"if-none-match": "*"}),
        ])
        bad += sum(1 for s in statuses if s < 300) != 1
    run.say(
        "P1", f"{rounds - bad}/{rounds} rounds had exactly one 2xx (last: {statuses})"
    )


def p2(run: Run) -> None:
    rounds, bad = 20, 0
    for n in range(rounds):
        key = f"/p2/{n}"
        tag = run.put(key, b"v1")
        tag = run.call("HEAD", key).etag
        statuses = run.race([
            lambda key=key, tag=tag: run.put(key, b"v2", **{"if-match": tag}),
            lambda key=key, tag=tag: run.call("DELETE", key, headers={"if-match": tag}),
        ])
        bad += sum(1 for s in statuses if s < 300) != 1
    run.say(
        "P2",
        f"{rounds - bad}/{rounds} rounds had exactly one winner (last: {statuses})",
    )


def p3(run: Run) -> None:
    run.put("/p3/k", b"A")
    first = run.call("HEAD", "/p3/k").etag
    run.put("/p3/k", b"B")
    second = run.call("HEAD", "/p3/k").etag
    run.put("/p3/k", b"A")
    third = run.call("HEAD", "/p3/k").etag
    run.put("/p3/k", b"A")
    fourth = run.call("HEAD", "/p3/k").etag
    run.say(
        "P3",
        f"A={first!r} B={second!r} A again={third!r} identical overwrite={fourth!r} "
        f"repeats_content={first == third} stable_on_identical={third == fourth} "
        f"weak={first.startswith('W/')}",
    )


def p4(run: Run) -> None:
    run.put("/p4/k", b"one")
    plain = run.put("/p4/k", b"two")
    flagged = run.call("PUT", "/p4/k", query={"overwrite": "true"}, body=b"three")
    held = run.call("GET", "/p4/k").body
    run.say(
        "P4",
        f"plain overwrite={plain.status} overwrite=true={flagged.status} content={held!r}",
    )


def p5(run: Run) -> None:
    run.put("/p5/k", b"a" * (8 * MB))
    seen: set[str] = set()
    done = threading.Event()

    def writer() -> None:
        run.put("/p5/k", b"b" * (8 * MB))
        done.set()

    thread = threading.Thread(target=writer)
    thread.start()
    while not done.is_set():
        reply = run.call("GET", "/p5/k")
        if reply.status == -1:
            seen.add("body broke off mid-read")
            continue
        body = reply.body
        seen.add(f"{len(body)}:{sorted(set(body))[:3]}" if body else "empty")
    thread.join()
    run.say("P5", f"distinct reads during an 8 MB overwrite: {sorted(seen)}")


def p6(run: Run) -> None:
    run.put("/p6/k", b"0123456789")
    run.put("/p6/empty", b"")
    cases = {
        "mid": run.call("GET", "/p6/k", headers={"range": "bytes=2-4"}),
        "at-size": run.call("GET", "/p6/k", headers={"range": "bytes=10-"}),
        "past-size": run.call("GET", "/p6/k", headers={"range": "bytes=99-"}),
        "head": run.call("HEAD", "/p6/k", headers={"range": "bytes=2-4"}),
        "empty": run.call("GET", "/p6/empty", headers={"range": "bytes=0-"}),
    }
    shown = {
        k: (r.status, r.headers.get("content-range"), r.body[:12])
        for k, r in cases.items()
    }
    run.say("P6", str(shown))


def p7(run: Run) -> None:
    for name in ("c", "a", "b", "d", "e"):
        run.put(f"/p7/{name}", b"x")
    run.mkdir("/p7/sub")
    names, token, pages = [], None, 0
    while pages < 10:
        query = {"page_size": "2", **({"page_token": token} if token else {})}
        reply = run.call("GET", "/p7", kind="directories", query=query)
        if reply.status != 200:
            run.say("P7", f"listing answered {reply.status}: {reply.body[:80]!r}")
            return
        body = json.loads(reply.body or b"{}")
        names += [c.get("name") for c in body.get("contents", [])]
        token, pages = body.get("next_page_token"), pages + 1
        if not token:
            break
    missing = run.call("GET", "/p7/none", kind="directories")
    as_file = run.call("GET", "/p7/a", kind="directories")
    run.say(
        "P7",
        f"order={names} pages={pages} missing-dir={missing.status} "
        f"prefix-is-file={as_file.status}",
    )


def p8(run: Run) -> None:
    keys = [
        "sp ace",
        "per%cent",
        "hash#",
        "q?mark",
        "café",
        unicodedata.normalize("NFD", "café"),
        "Case",
        "case",
        "a" * 120,
        "a" * 255,
        "a" * 256,
        "tab\tkey",
        "dot.",
        ".hidden",
        "~tilde",
    ]
    results = {}
    for key in keys:
        put = run.put(f"/p8/{key}", b"x")
        got = run.call("GET", f"/p8/{key}")
        results[key[:20]] = (put.status, got.status)
    listing = run.call("GET", "/p8", kind="directories", query={"page_size": "100"})
    shown = [
        c.get("name", "")[:20]
        for c in json.loads(listing.body or b"{}").get("contents", [])
    ]
    depth = "/p8" + "/d" * 40 + "/leaf"
    run.say(
        "P8", f"put/get={results} listed={shown} depth40={run.put(depth, b'x').status}"
    )


def p9(run: Run) -> None:
    deep = run.put("/p9/new/parents/k", b"x", parents=False)
    run.put("/p9/file", b"x")
    under = run.put("/p9/file/child", b"x", parents=False)
    run.say(
        "P9",
        f"put creates parents={deep.status} under-a-file={under.status} {under.body[:80]!r}",
    )


def multipart(run: Run, rel: str, parts: int) -> tuple[str, list[Reply]]:
    run.mkdir(rel.rsplit("/", 1)[0])
    start = run.call("POST", rel, query={"action": "initiate-upload"})
    upload = str(json.loads(start.body or b"{}").get("upload_id", ""))
    sent = [
        run.call(
            "PUT",
            rel,
            query={"upload_id": upload, "part_number": str(n)},
            body=bytes([n]) * (5 * MB),
        )
        for n in range(1, parts + 1)
    ]
    return upload, sent


def complete(run: Run, rel: str, upload: str, sent: list[Reply]) -> Reply:
    body = {
        "parts": [{"part_number": n, "etag": r.etag} for n, r in enumerate(sent, 1)]
    }
    return run.call(
        "POST",
        rel,
        query={"action": "complete-upload", "upload_id": upload},
        body=json.dumps(body).encode(),
    )


def p10(run: Run) -> None:
    upload, sent = multipart(run, "/p10/done", 2)
    done = complete(run, "/p10/done", upload, sent)
    again = complete(run, "/p10/done", upload, sent)
    abort_query = {"action": "abort-upload", "upload_id": upload}
    after = run.call("POST", "/p10/done", query=abort_query)
    held = run.call("HEAD", "/p10/done")
    upload2, _ = multipart(run, "/p10/gone", 1)
    abort = run.call(
        "POST", "/p10/gone", query={"action": "abort-upload", "upload_id": upload2}
    )
    visible = run.call("HEAD", "/p10/gone")
    run.say(
        "P10",
        f"parts={[r.status for r in sent]} complete={done.status} again={again.status} "
        f"abort-after-complete={after.status} size={held.headers.get('content-length')} "
        f"abort={abort.status} aborted-visible={visible.status} "
        "(not probed here: out-of-order, parallel same part, expiry, list-parts: run by hand)",
    )


def p11(run: Run) -> None:
    run.put("/p11/dir/k", b"x")
    directory = run.call("DELETE", "/p11/dir")
    missing = run.call("DELETE", "/p11/none", headers={"if-match": "*"})
    bare = run.call("DELETE", "/p11/none")
    run.say(
        "P11",
        f"delete-directory-via-files={directory.status} if-match-missing={missing.status} bare-missing={bare.status}",
    )


def p12(run: Run) -> None:
    token = run.readonly_token
    if not token:
        run.say(
            "P12",
            "skipped: pass --readonly-token-file for a principal with READ VOLUME only",
        )
        return
    other = run.api.derive(authenticate=lambda: {"Authorization": f"Bearer {token}"})
    reader = Run(other, run.root)
    run.put("/p12/k", b"x")
    run.say(
        "P12",
        f"read-only principal: read={reader.call('GET', '/p12/k').status} "
        f"write={reader.put('/p12/new', b'x').status} "
        f"outside-grant={reader.call('GET', '/../other').status}",
    )


def p13(run: Run) -> None:
    seen: dict[int, int] = {}
    for n in range(60):
        reply = run.put(f"/p13/{n}", b"x")
        if reply.status == 429:
            run.say(
                "P13",
                f"429 after {n} requests: retry-after={reply.headers.get('retry-after')!r} body={reply.body[:200]!r}",
            )
            return
        seen[reply.status] = seen.get(reply.status, 0) + 1
    run.say(
        "P13", f"no 429 in 60 sequential writes: {seen} (try a larger burst by hand)"
    )


def p14(run: Run) -> None:
    v3 = run.call("HEAD", "/p6/k")
    other = Run(run.api.derive(bounds=FilesBounds(api="2.0")), run.root).call(
        "HEAD", "/p6/k"
    )
    run.say(
        "P14",
        f"v3 HEAD={v3.status} v2 HEAD={other.status}; host form={run.api.origin}; "
        "(preview-off behaviour needs the admin to switch it: not done here)",
    )


PROBES: dict[str, Callable[[Run], None]] = {
    "P1": p1, "P2": p2, "P3": p3, "P4": p4, "P5": p5, "P6": p6, "P7": p7,
    "P8": p8, "P9": p9, "P10": p10, "P11": p11, "P12": p12, "P13": p13, "P14": p14,
}  # fmt: skip


# P13 deliberately provokes rate limits and P14 needs an administrator to toggle a preview
# setting: on a shared workspace both run only when named with --only. P12 needs a second
# principal and person-token probes need a signed-in Apps session, so they are not nightly.
DEFAULT = [
    n for n in sorted(PROBES, key=lambda n: int(n[1:])) if n not in {"P13", "P14"}
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--plan", action="store_true", help="print what a run creates and stop"
    )
    parser.add_argument("--host", help="https://<workspace host> of profile ashlar-dev")
    parser.add_argument(
        "--token-file", help="file holding a token for profile ashlar-dev"
    )
    parser.add_argument("--volume", help="/Volumes/<catalog>/<schema>/<volume>")
    parser.add_argument("--only", nargs="*", choices=sorted(PROBES))
    parser.add_argument(
        "--api",
        choices=("3.0", "2.0"),
        default="3.0",
        help="the Files API version to probe (2.0 has no multipart or conditional writes)",
    )
    parser.add_argument(
        "--readonly-token-file", help="a read-only principal's token, for P12"
    )
    parser.add_argument("--keep", action="store_true", help="leave the run directory")
    args = parser.parse_args(argv)
    if args.plan:
        print(PLAN)
        return 0
    if not args.volume or "batten-test-" not in args.volume:
        print("--volume is required and must contain 'batten-test-'", file=sys.stderr)
        return 2
    if not args.host or not args.token_file:
        print("--host and --token-file are required", file=sys.stderr)
        return 2
    token = Path(args.token_file).read_text().strip()
    api = HttpFilesApi(
        args.host,
        lambda: {"Authorization": f"Bearer {token}"},
        FilesBounds(api=args.api),
    )
    root = f"{args.volume.rstrip('/')}/batten-test-{uuid.uuid4().hex[:8]}"
    run = Run(api, root)
    if args.readonly_token_file:
        run.readonly_token = Path(args.readonly_token_file).read_text().strip()
    print(f"run directory: {root}")
    try:
        for name in args.only or DEFAULT:
            PROBES[name](run)
    finally:
        if not args.keep:
            run.call("DELETE", "", kind="directories", query={"recursive": "true"})
            print("run directory removed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
