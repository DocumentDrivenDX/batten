"""A fabricated prepared release with a neutral parented kind: `item` in `workspace`.

Its entitlement rows let group `g-1` rename the items of workspace `A` and exclude one person
from item `a2`. `locate` reads an item's id and workspace; `hidden` answers it as a record the
caller may not read, and `writes` makes it ask for a write, which a read may not."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from zipfile import ZipFile

USER = "user:person@example.org"
LOCAL_USER = "alex"
MODULE = "store"
ITEMS = {"a1": "A", "a2": "A", "b1": "B", "hidden": "A", "writes": "A"}
ROLES = {"kind": "roles", "profile": "p", "roles": ["member"]}
ENTITLEMENTS: dict[str, object] = {
    "kinds": [
        {"id": "workspace"},
        {"id": "item", "parent": "workspace", "resolve": "locate"},
    ],
    "actions": ["rename"],
    "grants": "entitlements",
}
CAPABILITIES: dict[str, object] = {
    "entitlements": ENTITLEMENTS,
    "resources": {"rename": {"kind": "item", "input": "id", "action": "rename"}},
}
# What every host answers when that person renames each item.
EXPECTED = {
    "a1": ("succeeded", None),
    "a2": ("denied", "excluded"),
    "b1": ("denied", "not_entitled"),
    "hidden": ("denied", "not_entitled"),
    "absent": ("denied", "not_entitled"),
    "writes": ("unavailable", "entitlement_unavailable"),
    None: ("invalid", "resource_required"),
}
WORKER = """import { readFileSync } from "node:fs";
const call = JSON.parse(readFileSync(0, "utf8"));
const items = call.records.find((r) => r.record === "items").rows;
const item = items.find((row) => row.id === call.inputs.id);
const rename = (title) =>
  ({ kind: "update", record: "items", key: item.id, values: { title } });
let reply = { outcome: { ok: true, items }, effects: [] };
if (call.operation !== "snapshot") {
  if (item === undefined || item.id === "hidden") {
    reply = { outcome: { ok: false, code: "NOT_FOUND" }, effects: [] };
  } else if (call.operation === "locate") {
    const effects = item.id === "writes" ? [rename("read")] : [];
    reply = { outcome: { ok: true, id: item.id, parent_id: item.workspace }, effects };
  } else {
    reply = { outcome: { ok: true }, effects: [rename(call.inputs.title)] };
  }
}
process.stdout.write(JSON.stringify(reply));
"""
FIELDS = {
    "items": ("id", "workspace", "title"),
    "entitlements": (
        "id",
        "subject_kind",
        "subject",
        "action",
        "resource_kind",
        "resource_id",
        "effect",
        "expires_at",
    ),
}


def _ref(table: str, name: str) -> dict[str, str]:
    return {"module": MODULE, "element": f"{table}_{name}"}


def _rules(*allowed: str) -> dict[str, object]:
    return {
        command: {"kind": "allow" if command in allowed else "deny"}
        for command in ("select", "insert", "update", "delete")
    }


def _table(
    table: str, person: Iterable[str], batch: Iterable[str]
) -> dict[str, object]:
    return {
        "id": table,
        "record": {"module": MODULE, "element": table},
        "name": table,
        "columns": [
            {
                "field": _ref(table, name),
                "name": name,
                "nativeType": {
                    "kind": "timestamptz" if name == "expires_at" else "text"
                },
            }
            for name in FIELDS[table]
        ],
        "indexes": [],
        "checks": [],
        "foreignKeys": [],
        "policy": {
            "mode": "native-rls",
            "person": _rules(*person),
            "batch": _rules(*batch),
        },
    }


def physical() -> dict[str, object]:
    elements: list[dict[str, object]] = []
    for table, names in FIELDS.items():
        for name in names:
            optional = name == "expires_at"
            elements.append({
                "id": f"{table}_{name}",
                "name": f"{table}_{name}",
                "kind": "field",
                "scalarType": "timestamp" if optional else "string",
                "cardinality": "one",
                "nullability": "absent-allowed" if optional else "required",
                "extensions": {},
            })
        key = {"id": "primary", "name": "primary", "primary": True}
        elements.append({
            "id": table,
            "name": table,
            "kind": "record",
            "members": [_ref(table, name) for name in names],
            "keys": [{**key, "fields": [_ref(table, "id")]}],
            "extensions": {},
        })
    tables = {
        "profile": "postgresql18/0.1",
        "tables": [
            _table("items", ("select", "update"), ()),
            _table("entitlements", ("select",), ("select",)),
        ],
        "seedSets": [],
        "commands": [],
    }
    module = {"id": MODULE, "namespace": "batten.tests.store", "elements": elements}
    return {
        "umf": "0.10.0",
        "id": "batten.tests.store",
        "title": "Fabricated store",
        "vocabularies": {"umf.tables": {"version": "0.1.0"}},
        "modules": [{**module, "extensions": {"umf.tables": tables}}],
    }


def _grant(name: str, subject: tuple[str, str], on: tuple[str, str], effect: str):
    return {
        "id": name,
        "subject_kind": subject[0],
        "subject": subject[1],
        "action": "rename",
        "resource_kind": on[0],
        "resource_id": on[1],
        "effect": effect,
        "expires_at": None,
    }


def release(
    directory: Path,
    capabilities: object = CAPABILITIES,
    *,
    actors: Iterable[dict[str, object]] = (),
    worker: str = WORKER,
) -> tuple[Path, str, bytes]:
    """The archive, its manifest digest and its worker. `actors` are more fixture identities."""
    source = json.dumps({
        "id": "fixture.store",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [
                            {"id": name, "authorization": ROLES}
                            for name in ("locate", "rename")
                        ]
                    }
                }
            }
        ],
        "extensions": {"umf.app": {"roles": [{"id": "member"}]}},
    }).encode()
    rows = {
        "items": [{"id": i, "workspace": w, "title": "old"} for i, w in ITEMS.items()],
        "entitlements": [
            _grant("members", ("group", "g-1"), ("workspace", "A"), "allow"),
            *(
                _grant(f"not-{who}", ("person", who), ("item", "a2"), "deny")
                for who in (USER, LOCAL_USER)
            ),
        ],
    }
    prepared = {
        "format": "umf.app.local-postgres/1",
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["locate", "rename"],
        "actors": [
            {
                "id": LOCAL_USER,
                "name": "Alex",
                "roles": ["member"],
                "groups": ["g-1"],
            },
            {"id": "g-1", "name": "Not the group", "roles": ["member"]},
            *actors,
        ],
        "physical": physical(),
        "records": [
            {"id": table, "key": "id", "fields": list(names)}
            for table, names in FIELDS.items()
        ],
        "seed": [
            {"record": {"element": table}, "rows": found}
            for table, found in rows.items()
        ],
    }
    members = {
        "prepared.json": json.dumps(prepared).encode(),
        "worker.mjs": worker.encode(),
        "capabilities.json": json.dumps(capabilities).encode(),
    }
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "fixture.store",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(b).hexdigest() for n, b in members.items()},
    }).encode()
    archive = directory / "store.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        for name, body in members.items():
            bundle.writestr(name, body)
    return archive, hashlib.sha256(manifest).hexdigest(), worker.encode()
