"""Client checks for the host-proving image: one JSON object on stdout, exit 0 on pass."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid


def headers_of(pairs: list[str]) -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in pairs)


def request(
    url: str,
    headers: dict[str, str],
    body: object | None = None,
    timeout: float = 60,
) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body).encode()
    given = {"content-type": "application/json", **headers} if data else dict(headers)
    req = urllib.request.Request(url, data=data, headers=given)
    try:
        with urllib.request.urlopen(
            req, timeout=timeout, context=ssl.create_default_context()
        ) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def out(result: dict[str, object]) -> None:
    print(json.dumps(result))
    sys.exit(0 if result.get("ok") else 1)


def sse(args: argparse.Namespace) -> None:
    headers = {"accept": "text/event-stream", **headers_of(args.header)}
    url = f"{args.url.rstrip('/')}/_proof/sse?seconds={args.seconds}"
    started = time.monotonic()
    ticks, done, error = 0, False, None
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(
            req, timeout=60, context=ssl.create_default_context()
        ) as r:
            for line in r:
                text = line.decode().strip()
                if text.startswith("event: tick"):
                    ticks += 1
                if text.startswith("event: done"):
                    done = True
    except Exception as failure:
        error = f"{type(failure).__name__}: {failure}"
    seconds = round(time.monotonic() - started, 1)
    out({
        "ok": done and seconds > 300,
        "seconds_open": seconds,
        "ticks": ticks,
        "done": done,
        "error": error,
    })


def rls(args: argparse.Namespace) -> None:
    first, second = headers_of(args.as_ana), headers_of(args.as_other or args.as_ben)
    origin = args.origin or "https://" + args.url.split("//", 1)[1].split("/", 1)[0]
    one = {"origin": origin, **first}
    two = {"origin": origin, **second}
    title = f"proof-{uuid.uuid4().hex[:8]}"

    def run(h: dict[str, str], op: str, **inputs: str) -> tuple[int, dict]:
        status, raw = request(
            f"{args.url.rstrip('/')}/api/operations/{op}",
            h,
            {
                "inputs": {k: {"string": v} for k, v in inputs.items()},
                "key": uuid.uuid4().hex if inputs else None,
            },
        )
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, {"raw": raw[:200].decode(errors="replace")}

    made = run(one, "submit_request", id=title, title=title, revision="1")
    mine = run(one, "list_requests")
    theirs = run(two, "list_requests")

    def titles(answer: tuple[int, dict]) -> list[str] | None:
        rows = answer[1].get("result", {}).get("rows") if answer[0] == 200 else None
        return None if rows is None else [r.get("title") for r in rows]

    seen_by_owner, seen_by_other = titles(mine), titles(theirs)
    out({
        "ok": made[0] == 200
        and bool(seen_by_owner)
        and title in seen_by_owner
        and seen_by_other is not None
        and title not in seen_by_other,
        "submit_status": made[0],
        "owner_sees": seen_by_owner,
        "other_sees": seen_by_other,
        "submit_body": made[1] if made[0] != 200 else None,
    })


def get(args: argparse.Namespace, path: str) -> tuple[int, bytes, float]:
    started = time.monotonic()
    status, body = request(f"{args.url.rstrip('/')}{path}", headers_of(args.header))
    return status, body, round(time.monotonic() - started, 3)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["sse", "whoami", "rls", "firstbyte", "probe"]
    )
    parser.add_argument("--url", required=True)
    parser.add_argument("--seconds", type=int, default=330)
    parser.add_argument("--header", action="append", default=[])
    parser.add_argument("--as-ana", action="append", default=[])
    parser.add_argument("--as-ben", action="append", default=[])
    parser.add_argument("--as-other", action="append", default=[])
    parser.add_argument("--origin", default="")
    args = parser.parse_args()
    if args.command == "sse":
        sse(args)
    if args.command == "rls":
        rls(args)
    if args.command == "firstbyte":
        status, _, seconds = get(args, "/_proof/healthz")
        out({"ok": status == 200, "status": status, "seconds": seconds})
    path = "/_proof/whoami" if args.command == "whoami" else "/_proof/probe"
    status, body, seconds = get(args, path)
    try:
        found = json.loads(body)
    except ValueError:
        found = {"raw": body[:200].decode(errors="replace")}
    out({"ok": status == 200, "status": status, "seconds": seconds, "body": found})


if __name__ == "__main__":
    main()
