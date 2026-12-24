"""Operator-run probe of workspace group claims, as a real App on the dev workspace.

Accepts only the CLI profile `ashlar-dev` and creates only `batten-test-groups-<id>` resources:
one workspace group (fabricated, with the signed-in person as its only member, added here), one
App and one workspace folder. The App runs the real request gate and `DatabricksPersonIdentities`
in token mode (`probes/groups_app`): the signed-in person holds roster role `member`, and role
`admin` only through that group. The run asserts, through the Apps proxy with the operator's own
token:

  1. with the person in the group, `write` is allowed and `read` is allowed;
  2. after the person is removed from the group, `write` is refused within the verification
     window (measured, and printed) while `read` stays allowed;
  3. a client-sent `X-Forwarded-Groups` header naming the group changes nothing.

`run --own-group NAME` is the reduced run for a login that may not create groups (SCIM Groups is
admin-only): it creates no group and changes no membership. It maps the group NAME, one of the
signed-in person's own memberships (read with the person's own token through `Me`; no other
group is read or listed), to `admin`, asserts 1 and 3's allow side, then redeploys with a
fabricated group id that nobody belongs to and asserts `write` is refused even with the header.
It does not exercise removal.

Everything it made is deleted at the end, also on failure, and the final listing is printed.
Nothing it produces is committed. Not exercised here: a failed group read (unit-tested only).

    uv run python scripts/workspace_groups.py run [--ttl 10]
    uv run python scripts/workspace_groups.py down TOKEN     # clean up after an interrupted run
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

from host_locks import LOCKS, install_file
from workspace_host_build import app_yaml, build_wheels
from workspace_host_names import app_info, workspace
from workspace_host_run import call
from workspace_stores import (
    PREFIX,
    ROOT,
    check_name,
    check_profile,
    databricks,
    user_name,
)

PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


def names(token: str) -> str:
    """The resource name for a run token, which is six hex digits and nothing else: the name
    is interpolated into a SCIM filter and a recursive workspace delete."""
    if re.fullmatch(r"[0-9a-f]{6}", token) is None:
        raise SystemExit("refused: the token is six hexadecimal digits")
    return check_name(f"{PREFIX}groups-{token}")


def patch(profile: str, group: str, op: str, person: str) -> None:
    operation = {"op": op, "path": f'members[value eq "{person}"]'}
    if op == "add":
        operation = {"op": "add", "value": {"members": [{"value": person}]}}
    databricks(
        profile,
        "groups",
        "patch",
        group,
        "--json",
        json.dumps({"schemas": [PATCH], "Operations": [operation]}),
    )


def stage(profile: str, name: str, group: str, root: Path, ttl: float) -> None:
    """Write the App's source under `root` (building the wheels on first use), and deploy it."""
    email, scim, workspace_id = workspace(profile)
    app_url = json.loads(databricks(profile, "apps", "get", name))["url"].rstrip("/")
    source = root / "app"
    if not source.exists():
        wheels, _ = build_wheels(root)
        shutil.copytree(wheels, source / "wheels")
        lock = json.loads((LOCKS / "databricks-apps.json").read_bytes())
        (source / "requirements.txt").write_text(install_file(lock, source / "wheels"))
    shutil.copy(ROOT / "scripts/probes/groups_app/app.py.template", source / "app.py")
    env = {
        "BATTEN_APP_ORIGIN": ("value", app_url),
        "BATTEN_PROBE_EMAIL": ("value", email),
        "BATTEN_PROBE_SCIM": ("value", f"{scim}@{workspace_id}"),
        "BATTEN_PROBE_GROUP": ("value", group),
        "BATTEN_PROBE_TTL": ("value", str(ttl)),
    }
    (source / "app.yaml").write_text(app_yaml(["python", "app.py"], env))
    remote = f"/Workspace/Users/{user_name(profile)}/{name}"
    databricks(profile, "workspace", "mkdirs", remote)
    databricks(profile, "workspace", "import-dir", str(source), remote, "--overwrite")
    databricks(profile, "apps", "deploy", name, "--source-code-path", remote)


def ask(
    profile: str, url: str, headers: dict[str, str] | None = None
) -> dict[str, bool]:
    for _ in range(18):
        status, body = call(profile, url, "/", headers=headers)
        if status == 200:
            return {k: bool(v) for k, v in json.loads(body).items()}
        print(f"  waiting: HTTP {status}", file=sys.stderr)
        time.sleep(10)
    raise RuntimeError(f"the App did not answer 200 (last HTTP {status})")


def assert_that(condition: bool, label: str, report: list[str]) -> None:
    report.append(f"{'PASS' if condition else 'FAIL'} {label}")
    print(report[-1], flush=True)
    if not condition:
        raise AssertionError(label)


def exercise(profile: str, url: str, group: str, person: str, ttl: float) -> list[str]:
    report: list[str] = []
    first = ask(profile, url)
    assert_that(
        first["read"] and first["write"], "member of the group: read and write", report
    )
    patch(profile, group, "remove", person)
    removed = time.monotonic()
    gone: dict[str, bool] = first
    while time.monotonic() - removed < ttl + 60:
        gone = ask(profile, url)
        if not gone["write"]:
            break
        time.sleep(2)
    seconds = time.monotonic() - removed
    report.append(
        f"measured: write refused {seconds:.1f}s after removal (window {ttl}s)"
    )
    assert_that(
        not gone["write"] and gone["read"], "removed: write refused, read kept", report
    )
    assert_that(
        seconds <= ttl + 15, "revocation within the window plus request latency", report
    )
    forged = ask(profile, url, {"X-Forwarded-Groups": group})
    assert_that(
        forged["group_header_sent"] and not forged["write"],
        "a client-sent group header grants nothing",
        report,
    )
    return report


FABRICATED = "999999999999999"  # a group id nobody belongs to


def own_group_id(profile: str, display: str) -> str:
    """The id of one of the signed-in person's own groups, from their own `Me`."""
    me = json.loads(databricks(profile, "current-user", "me"))
    for entry in me.get("groups", []):
        if entry.get("display") == display:
            return str(entry["value"])
    raise RuntimeError("the signed-in person is not in that group")


def exercise_own(
    profile: str, name: str, own: str, root: Path, ttl: float
) -> list[str]:
    report: list[str] = []
    url = app_info(profile, name)["url"]
    first = ask(profile, url)
    assert_that(
        first["read"] and first["write"],
        "own group mapped to admin: read and write allowed",
        report,
    )
    stage(profile, name, FABRICATED, root, ttl)  # now nobody's group grants admin
    stable = 0
    for _ in range(60):  # the old release may serve for a while
        state = ask(profile, url, {"X-Forwarded-Groups": FABRICATED})
        stable = stable + 1 if not state["write"] else 0
        if stable == 3:
            break
        time.sleep(5)
    assert_that(
        stable == 3 and state["read"] and not state["write"],
        f"group not held: write refused, read kept (last {state}, stable {stable})",
        report,
    )
    seen = (
        "reached the App"
        if state["group_header_sent"]
        else "was dropped before the App"
    )
    print(f"OBSERVED the client-sent X-Forwarded-Groups header {seen}", flush=True)
    return report


def cleanup(profile: str, token: str, group: str | None) -> list[str]:
    name = names(token)
    databricks(profile, "apps", "delete", name, check=False)
    if group:
        databricks(profile, "groups", "delete", group, check=False)
    remote = f"/Workspace/Users/{user_name(profile)}/{name}"
    databricks(profile, "workspace", "delete", remote, "--recursive", check=False)
    left: list[str] = []
    for _ in range(12):  # deletion is asynchronous
        left = remaining(profile, token)
        if not left:
            break
        time.sleep(10)
    return left


def remaining(profile: str, token: str) -> list[str]:
    name = names(token)
    wanted = {
        "apps": databricks(profile, "apps", "list", check=False),
        "groups": databricks(
            profile,
            "groups",
            "list",
            "--filter",
            f'displayName eq "{name}"',
            check=False,
        ),
        "folder": databricks(
            profile,
            "workspace",
            "list",
            f"/Workspace/Users/{user_name(profile)}",
            check=False,
        ),
    }
    pattern = rf"(?<![\w-]){re.escape(name)}(?![\w-])"
    return [kind for kind, text in wanted.items() if re.search(pattern, text)]


def run(profile: str, ttl: float, own_group: str | None) -> int:
    token = secrets.token_hex(3)
    name = names(token)
    print(f"resources: App, group and folder named {name}")
    group: str | None = None
    code = 1
    try:
        _, scim, _ = workspace(profile)
        if own_group is None:
            group = json.loads(
                databricks(profile, "groups", "create", "--display-name", name)
            )["id"]
            assert group is not None
            patch(profile, group, "add", scim)
        databricks(
            profile,
            "apps",
            "create",
            "--json",
            json.dumps({
                "name": name,
                "description": "batten group claims probe; delete me",
            }),
        )
        with tempfile.TemporaryDirectory(prefix="batten-groups-") as scratch:
            root = Path(scratch)
            if own_group is None:
                assert group is not None
                stage(profile, name, group, root, ttl)
                url = app_info(profile, name)["url"]
                exercise(profile, url, group, scim, ttl)
            else:
                stage(profile, name, own_group_id(profile, own_group), root, ttl)
                exercise_own(profile, name, own_group_id(profile, own_group), root, ttl)
        code = 0
    except (AssertionError, RuntimeError) as error:
        print(f"FAILED: {error}", file=sys.stderr)
    finally:
        left = cleanup(profile, token, group)
        print("left behind:", ", ".join(left) if left else "nothing")
        code = code or (1 if left else 0)
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "down"))
    parser.add_argument("token", nargs="?")
    parser.add_argument("--ttl", type=float, default=10.0)
    parser.add_argument(
        "--own-group", help="reduced run: one of your own groups, by name"
    )
    args = parser.parse_args()
    profile = check_profile("ashlar-dev")
    if args.command == "run":
        return run(profile, args.ttl, args.own_group)
    if not args.token:
        raise SystemExit("down needs the token (the suffix of the resource names)")
    found = json.loads(
        databricks(
            profile,
            "groups",
            "list",
            "--filter",
            f'displayName eq "{names(args.token)}"',
        )
    )
    wanted = names(args.token)
    owned = [g for g in found if g.get("displayName") == wanted]
    left = cleanup(profile, args.token, owned[0]["id"] if owned else None)
    print("left behind:", ", ".join(left) if left else "nothing")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
