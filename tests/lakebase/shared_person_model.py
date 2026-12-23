"""A fabricated UMF model for the shared person role of `umf.signed-identity/0.1` (SD-035 3.9).

One record, `Note`, guarded by `owner` rules only: every person reads and writes the notes whose
`note_owner` is their signed subject, and the batch identity reads and writes them all. `add_note`
takes `note_owner` as a parameter, which the host fills with the signed subject."""

from __future__ import annotations

from typing import Any

MODULE = "notebook"
SCHEMA = "notebook_app"
FIELDS = ("note_id", "note_owner", "note_body")
PROFILE = "umf.signed-identity/0.1"
HOST_LOGIN = "notebook_host"
CONFIGURATION: dict[str, Any] = {
    "module": MODULE,
    "schema": SCHEMA,
    "ownerRole": "notebook_owner",
    "personRole": "notebook_person",
    "batchRole": "notebook_batch",
    "groupRoles": {},
    "identityProfile": PROFILE,
    "identityHostLogin": HOST_LOGIN,
}


def ref(element: str) -> dict[str, str]:
    return {"module": MODULE, "element": element}


OWNS: dict[str, object] = {"kind": "owner", "field": ref("note_owner")}
ALLOW: dict[str, object] = {"kind": "allow"}


def rules(rule: dict[str, object]) -> dict[str, object]:
    return {c: rule for c in ("select", "insert", "update", "delete")}


def command(
    name: str, parameters: tuple[str, ...], body: dict[str, object], *, write: bool
) -> dict[str, object]:
    return {
        "version": "umf.table-operation/0.1",
        "id": name,
        "parameters": [{"id": p, "field": ref(p)} for p in parameters],
        "consistency": "transaction" if write else "statement",
        "replay": "caller-key-required" if write else "none",
        "body": body,
    }


COMMANDS = [
    command(
        "list_notes",
        (),
        {
            "kind": "read",
            "table": "note",
            "fields": [ref(f) for f in FIELDS],
            "where": {"op": "all"},
            "orderBy": [{"field": ref("note_id"), "direction": "asc"}],
            "result": "page",
            "cursorKey": "primary",
            "maxRows": 50,
        },
        write=False,
    ),
    command(
        "add_note",
        FIELDS,
        {
            "kind": "insert",
            "table": "note",
            "values": [
                {"field": ref(f), "value": {"kind": "parameter", "parameter": f}}
                for f in FIELDS
            ],
            "returning": [ref(f) for f in FIELDS],
            "maxRows": 1,
        },
        write=True,
    ),
]


def model() -> dict[str, Any]:
    fields = [
        {
            "id": name,
            "name": name,
            "kind": "field",
            "scalarType": "string",
            "cardinality": "one",
            "nullability": "required",
            "extensions": {},
        }
        for name in FIELDS
    ]
    record = {
        "id": "Note",
        "name": "Note",
        "kind": "record",
        "members": [ref(f) for f in FIELDS],
        "keys": [
            {
                "id": "primary",
                "name": "primary",
                "primary": True,
                "fields": [ref("note_id")],
            }
        ],
        "extensions": {},
    }
    table = {
        "id": "note",
        "record": ref("Note"),
        "name": "note",
        "columns": [
            {"field": ref(f), "name": f, "nativeType": {"kind": "text"}} for f in FIELDS
        ],
        "indexes": [],
        "checks": [],
        "foreignKeys": [],
        "policy": {"mode": "native-rls", "person": rules(OWNS), "batch": rules(ALLOW)},
    }
    return {
        "umf": "0.10.0",
        "id": "batten.tests.notebook",
        "title": "Fabricated notebook",
        "vocabularies": {"umf.tables": {"version": "0.1.0"}},
        "modules": [
            {
                "id": MODULE,
                "namespace": "batten.tests.notebook",
                "elements": [*fields, record],
                "relationships": [],
                "extensions": {
                    "umf.tables": {
                        "profile": "postgresql18/0.1",
                        "tables": [table],
                        "seedSets": [],
                        "commands": COMMANDS,
                    }
                },
            }
        ],
    }
