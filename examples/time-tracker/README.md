# Run a declarative time tracker

[The time tracker](time-tracker.umf.json) declares its
entry record, owner-only row policy, insert and list commands in UMF. It needs
no app-specific Python, SQL or UI. The local runner serves the operation API
with a loopback-only fixture login.

Build the local package and its PostgreSQL dependencies with
`python3.11 scripts/prepare_approval.py` from the repository root. The script
also builds Approval Desk, which this example does not import.

Wrap the existing UMF bytes in the
[bundle format](../../docs/helix/02-design/contracts/CONTRACT-015-local-app-bundle.md).
The ZIP contains a manifest and the portable declaration as a plain JSON file.
The manifest pins the exact bytes, including formatting and the final newline.

```sh
python3.11 - <<'PY'
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

source = Path("examples/time-tracker/time-tracker.umf.json").read_bytes()
bundle = {
    "format": "batten.bundle/1",
    "application": {
        "id": json.loads(source)["id"],
        "sha256": hashlib.sha256(source).hexdigest(),
        "path": "application.umf.json",
    },
}
with ZipFile("time-tracker.bab", "w", compression=ZIP_DEFLATED) as archive:
    archive.writestr("manifest.json", json.dumps(bundle))
    archive.writestr("application.umf.json", source)
PY
```

Initialize a new local store explicitly on the first call.

```sh
.cache/approval-runtime/bin/batten run time-tracker.bab --init \
  --operation log_time --key 00000000000040008000000000000001 \
  --inputs '{"id":{"string":"entry-1"},"task":{"string":"Planning"},"minutes":{"integerToken":"30"}}'
.cache/approval-runtime/bin/batten run time-tracker.bab --operation list_time
```

Reusing the original key and inputs with `--phase observe` observes the insert
receipt. Without `--operation`, the command serves the app's operation API on
`http://127.0.0.1:8820/`; use `--port` to change it. The same-origin
`POST /api/local-session` endpoint takes `{"actor":"local"}`. With that session
cookie, post `{"inputs":{}}` to `/api/operations/list_time` to read entries.

The default store is `.local/bundles/<application-sha256>`. Set `--data` to
choose a different local directory. Keep that directory and omit `--init` to
reuse the installed model. Initialization refuses an existing directory.
Batten deployment descriptors remain separate from the portable app bytes.

## Run Studio's submit operation

Export Studio's recorded time tracker as UMF and put its original bytes in
`application.umf.json` in a `.bab` archive. Use the same manifest shown above,
with the exported document ID and digest. Studio's `umf.app` package can
prepare the native command from those same bytes. From the Studio checkout,
pass the path to your exported UMF file.

```sh
node --input-type=module - ./studio-time-tracker.umf.json <<'JS'
import fs from "node:fs";
import { compileAppPostgresAction } from "./packages/app-definition/src/postgres-action.mjs";

const source = fs.readFileSync(process.argv[2], "utf8");
const command = compileAppPostgresAction(source, { module: "app", action: "submit-invoice" });
fs.writeFileSync("submit.prepared.json", JSON.stringify(command));
JS
shasum -a 256 submit.prepared.json
```

Use Batten's `authoring` extra in the build environment to issue the
PostgreSQL install plan. Review the plan and the command artifact as
executable deployment inputs and retain their digests.

```sh
python scripts/prepare_postgres_install.py studio-time-tracker.bab postgres-install.json \
  --prepared submit.prepared.json --prepared-sha256 REVIEWED_SHA256

batten run studio-time-tracker.bab --init --data .local/studio-time-tracker \
  --prepared submit.prepared.json --prepared-sha256 REVIEWED_SHA256 \
  --postgres-install postgres-install.json --postgres-install-sha256 REVIEWED_INSTALL_SHA256 \
  --actor priya --operation submit-invoice \
  --key 00000000000040008000000000000021 \
  --inputs '{"target":"d-acme","submitted_on":"2026-11-12"}'
```

This call returns `RECEIPTS`. To observe the same recorded rejection, omit
`--init` and the two install-plan flags, keep the actor, key and inputs,
and add `--phase observe`.
The prepared runner admits the selected operation only.

## Package the entire Studio app

Generate the prepared application (`umf.app.postgres/1`) from the exported Studio UMF, and
bundle the Studio renderer for the browser, in a Studio checkout. The app's rules are run by
the Studio's app engine in Python, which the operator installs beside Batten.

Every action in the exported document must declare an `authorization`. The bundled runner and the
Databricks host refuse every call to one that does not, and name it in their log. This repository
does not hold the Studio export, so check yours.

Use ZIP with this inventory:

| Member | Source |
| --- | --- |
| `application.umf.json` | Exact exported UMF bytes |
| `prepared.json` | The prepared application |
| `app.js`, `app.css` | Bundled Studio renderer and stylesheet |
| `manifest.json` | `batten.bundle/3` manifest with the original application pin and a `prepared` map from each of the three prepared member names to its SHA-256 |

Review the executable artifact and compute the SHA-256 of the manifest.
Then initialize it once and start it with a program that installs the engine (`run.py`: `from
batten.hosting.local.engine import main` and `main(YourEngine)`).

```sh
python scripts/prepare_postgres_install.py time-tracker.bab postgres-install.json
python run.py run time-tracker.bab --init --prepared-sha256 REVIEWED_MANIFEST_SHA256 \
  --postgres-install postgres-install.json --postgres-install-sha256 REVIEWED_INSTALL_SHA256
python run.py run time-tracker.bab
```

The initialization command starts the app after provisioning the fresh
local store. Stop it before running the second command.

[Run the same archive on Databricks Apps](databricks/README.md) with separate
deployment documents and a hosted renderer.
