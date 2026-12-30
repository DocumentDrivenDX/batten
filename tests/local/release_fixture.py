from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from zipfile import ZipFile

from batten.hosting.local._fixture_ids import fixture_id
from batten.umf_postgres.local.app_engine import AppAnswer, AppCall

WORKSPACE_USER = "workspace-user:123"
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
EXPECTED = {
    "a1": ("succeeded", None),
    "a2": ("denied", "excluded"),
    "b1": ("denied", "not_entitled"),
    "hidden": ("denied", "not_entitled"),
    "absent": ("denied", "not_entitled"),
    "writes": ("unavailable", "entitlement_unavailable"),
    None: ("invalid", "resource_required"),
}


class StoreEngine:
    def __init__(self, definition: Mapping[str, object]) -> None:
        self.definition = definition

    def answer(self, call: AppCall) -> AppAnswer:
        items = call.records["items"]
        if call.operation == "snapshot":
            return AppAnswer({"ok": True, "items": items})
        item = next((i for i in items if i["id"] == call.inputs.get("id")), None)
        if item is None or item["id"] == "hidden":
            return AppAnswer({"ok": False, "code": "NOT_FOUND"})

        def rename(title: object) -> dict[str, object]:
            change = {"title": title}
            return {
                "kind": "update",
                "record": "items",
                "key": item["id"],
                "values": change,
            }

        if call.operation == "locate":
            effects = [rename("read")] if item["id"] == "writes" else []
            found = {"ok": True, "id": item["id"], "parent_id": item["workspace"]}
            return AppAnswer(found, effects)
        return AppAnswer({"ok": True}, [rename(call.inputs["title"])])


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


def release(directory: Path, capabilities: object = CAPABILITIES) -> tuple[Path, str]:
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
                for who in (WORKSPACE_USER, fixture_id(LOCAL_USER))
            ),
        ],
    }
    prepared = {
        "format": "umf.app.postgres/1",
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
        "capabilities.json": json.dumps(capabilities).encode(),
    }
    manifest = json.dumps({
        "format": "batten.bundle/3",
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
    return archive, hashlib.sha256(manifest).hexdigest()
