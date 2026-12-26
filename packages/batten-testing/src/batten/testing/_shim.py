from __future__ import annotations

import stat
import sys
from pathlib import Path

SCRIPT = """#!{python}
import base64, json, os, ssl, sys, urllib.parse, urllib.request

if sys.argv[1:3] != ["auth", "token"] or sys.argv[-2:] != ["--output", "json"]:
    sys.exit("databricks stand-in: only `auth token --profile P --output json` is answered")
if "--profile" not in sys.argv:
    sys.exit("databricks stand-in: --profile is required")
client = os.environ["DATABRICKS_CLIENT_ID"]
secret = os.environ["DATABRICKS_CLIENT_SECRET"]
basic = base64.b64encode(f"{{client}}:{{secret}}".encode()).decode()
request = urllib.request.Request(
    os.environ["DATABRICKS_HOST"].rstrip("/") + "/oidc/v1/token",
    data=urllib.parse.urlencode({{"grant_type": "client_credentials", "scope": "all-apis"}}).encode(),
    headers={{"Authorization": "Basic " + basic}},
    method="POST",
)
context = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
with urllib.request.urlopen(request, context=context, timeout=30) as reply:
    issued = json.load(reply)
print(json.dumps({{"access_token": issued["access_token"], "token_type": "Bearer", "expires_in": issued["expires_in"]}}))
"""


def write_shim(directory: Path) -> Path:
    """A `databricks` command in `directory` that answers `auth token --profile P --output
    json` by signing in at the fake workspace the process environment names."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "databricks"
    target.write_text(SCRIPT.format(python=sys.executable))
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target
