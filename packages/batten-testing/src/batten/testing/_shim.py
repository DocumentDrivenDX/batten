from __future__ import annotations

import json
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

SETTINGS = "databricks.json"
RECORD = "databricks.record"

SCRIPT = """#!{python}
import base64, datetime, json, os, ssl, sys, urllib.parse, urllib.request

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "{settings}")) as handle:
    settings = json.load(handle)
with open(os.path.join(here, "{record}"), "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "environ": dict(os.environ)}}) + "\\n")

args = sys.argv[1:]
if args[-2:] != ["--output", "json"] or "--profile" not in args:
    sys.exit("databricks stand-in: --profile and --output json are required")
context = ssl.create_default_context(cafile=settings["ca"])


def fetch(request):
    with urllib.request.urlopen(request, context=context, timeout=30) as reply:
        return json.load(reply)


def sign_in():
    basic = base64.b64encode((settings["client_id"] + ":" + settings["client_secret"]).encode()).decode()
    return fetch(urllib.request.Request(
        settings["url"].rstrip("/") + "/oidc/v1/token",
        data=urllib.parse.urlencode({{"grant_type": "client_credentials", "scope": "all-apis"}}).encode(),
        headers={{"Authorization": "Basic " + basic}},
        method="POST",
    ))


if args[:2] == ["auth", "token"]:
    issued = sign_in()
    expiry = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=issued["expires_in"])
    print(json.dumps({{
        "access_token": issued["access_token"],
        "token_type": "Bearer",
        "expires_in": issued["expires_in"],
        "expiry": expiry.isoformat(),
    }}))
elif args[:2] == ["apps", "get"] and len(args) > 2 and not args[2].startswith("-"):
    token = sign_in()["access_token"]
    print(json.dumps(fetch(urllib.request.Request(
        settings["url"].rstrip("/") + "/api/2.0/apps/" + urllib.parse.quote(args[2]),
        headers={{"Authorization": "Bearer " + token}},
    ))))
else:
    sys.exit("databricks stand-in: only `auth token` and `apps get NAME`, each with --profile P --output json, are answered")
"""


def write_shim(directory: Path, settings: Mapping[str, str]) -> Path:
    """A `databricks` command in `directory` that answers `auth token --profile P --output
    json` and `apps get NAME --profile P --output json` from the fake workspace named in
    `settings`, which it reads from a file beside it. It appends its own arguments and
    environment to `databricks.record`, one JSON object a line, for a test to read."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / SETTINGS).write_text(json.dumps(dict(settings)))
    target = directory / "databricks"
    target.write_text(
        SCRIPT.format(python=sys.executable, settings=SETTINGS, record=RECORD)
    )
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target
