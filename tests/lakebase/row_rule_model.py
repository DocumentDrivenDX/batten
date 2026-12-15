"""A fabricated UMF model whose records are guarded by `related` and `via` row rules.

`Access` is the batch-written access record of CONTRACT-035 rule 6: one row per document and
native person role that may read it. A document is readable through a `related` rule on that
record, a note through a `via` rule on its document."""

from __future__ import annotations

from typing import Any

MODULE = "library"
FIELDS = {
    "Document": {"doc_id": "string", "doc_title": "string", "doc_detail": "string"},
    "Access": {"acc_document": "string", "acc_role": "string"},
    "Note": {"note_id": "string", "note_document": "string", "note_body": "string"},
}
KEYS = {
    "Document": ("doc_id",),
    "Access": ("acc_document", "acc_role"),
    "Note": ("note_id",),
}
DENY = {"kind": "deny"}
ALLOW = {"kind": "allow"}
CONFIGURATION: dict[str, Any] = {
    "module": MODULE,
    "schema": "library_app",
    "ownerRole": "library_owner",
    "personRole": "library_person",
    "batchRole": "library_batch",
    "groupRoles": {"editors": "library_editors"},
}


def ref(element: str) -> dict[str, str]:
    return {"module": MODULE, "element": element}


def rules(**commands: object) -> dict[str, object]:
    return {c: commands.get(c, DENY) for c in ("select", "insert", "update", "delete")}


NAMES_THE_READER = {"kind": "owner", "field": {"module": MODULE, "element": "acc_role"}}
READABLE: dict[str, object] = {
    "kind": "related",
    "record": ref("Access"),
    "matches": [{"source": ref("doc_id"), "target": ref("acc_document")}],
    "rule": NAMES_THE_READER,
}
ON_READABLE_DOCUMENT: dict[str, object] = {
    "kind": "via",
    "path": [{"module": MODULE, "id": "note_document", "direction": "forward"}],
    "rule": ALLOW,
}
BATCH = rules(select=ALLOW, insert=ALLOW, delete=ALLOW)


def table(
    record: str,
    person: dict[str, object],
    keys: list[object] | None = None,
    detail: str = "string",
) -> dict[str, object]:
    return {
        "id": record.lower(),
        "record": ref(record),
        "name": record.lower(),
        "columns": [
            {
                "field": ref(name),
                "name": name,
                "nativeType": {
                    "kind": "jsonb"
                    if name == "doc_detail" and detail == "json"
                    else "text"
                },
            }
            for name in FIELDS[record]
        ],
        "indexes": [],
        "checks": [],
        "foreignKeys": keys or [],
        "policy": {"mode": "native-rls", "person": person, "batch": BATCH},
    }


def where(field: str, parameter: str) -> dict[str, object]:
    return {
        "op": "eq",
        "field": ref(field),
        "value": {"kind": "parameter", "parameter": parameter},
    }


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


def listing(record: str) -> dict[str, object]:
    return command(
        f"list_{record.lower()}",
        (),
        {
            "kind": "read",
            "table": record.lower(),
            "fields": [ref(f) for f in FIELDS[record]],
            "where": {"op": "all"},
            "orderBy": [{"field": ref(k), "direction": "asc"} for k in KEYS[record]],
            "result": "page",
            "cursorKey": "primary",
            "maxRows": 50,
        },
        write=False,
    )


def lookup(record: str) -> dict[str, object]:
    (key,) = KEYS[record]
    return command(
        f"get_{record.lower()}",
        (key,),
        {
            "kind": "read",
            "table": record.lower(),
            "fields": [ref(f) for f in FIELDS[record]],
            "where": where(key, key),
            "orderBy": [],
            "result": "optional",
            "maxRows": 1,
        },
        write=False,
    )


def assign(*fields: str) -> list[dict[str, object]]:
    return [
        {"field": ref(f), "value": {"kind": "parameter", "parameter": f}}
        for f in fields
    ]


def commands() -> list[dict[str, object]]:
    note = tuple(FIELDS["Note"])
    return [
        listing("Document"),
        lookup("Document"),
        listing("Access"),
        listing("Note"),
        command(
            "retitle_document",
            ("doc_id", "doc_title"),
            {
                "kind": "update",
                "table": "document",
                "where": where("doc_id", "doc_id"),
                "values": assign("doc_title"),
                "returning": [ref("doc_id"), ref("doc_title")],
                "maxRows": 1,
            },
            write=True,
        ),
        command(
            "add_note",
            note,
            {
                "kind": "insert",
                "table": "note",
                "values": assign(*note),
                "returning": [ref(f) for f in note],
                "maxRows": 1,
            },
            write=True,
        ),
        # The application runs these two as its batch actor; the policy denies people both.
        command(
            "grant_access",
            KEYS["Access"],
            {
                "kind": "insert",
                "table": "access",
                "values": assign(*KEYS["Access"]),
                "returning": [],
                "maxRows": 1,
            },
            write=True,
        ),
        command(
            "revoke_access",
            KEYS["Access"],
            {
                "kind": "delete",
                "table": "access",
                "where": {"op": "and", "args": [where(k, k) for k in KEYS["Access"]]},
                "returning": [],
                "maxRows": 1,
            },
            write=True,
        ),
        {**listing("Access"), "id": "list_all_access"},
    ]


def model(
    document_rule: dict[str, object] = READABLE, *, detail: str = "string"
) -> dict[str, Any]:
    """`detail="json"` stores the document's detail as `jsonb`."""
    fields = [
        {
            "id": name,
            "name": name,
            "kind": "field",
            "scalarType": detail if name == "doc_detail" else scalar,
            "cardinality": "one",
            "nullability": "required",
            "extensions": {},
        }
        for members in FIELDS.values()
        for name, scalar in members.items()
    ]
    records = [
        {
            "id": record,
            "name": record,
            "kind": "record",
            "members": [ref(f) for f in members],
            "keys": [
                {
                    "id": "primary",
                    "name": "primary",
                    "primary": True,
                    "fields": [ref(k) for k in KEYS[record]],
                }
            ],
            "extensions": {},
        }
        for record, members in FIELDS.items()
    ]
    relationship = {
        "id": "note_document",
        "name": "note_document",
        "source": [ref("Note")],
        "target": [{**ref("Document"), "key": "primary"}],
        "sourceMultiplicity": {"min": 0, "max": "*"},
        "targetMultiplicity": {"min": 1, "max": 1},
        "targetLifecycle": "independent",
        "directed": True,
    }
    foreign_key = {
        "id": "note_document",
        "name": "note_document",
        "fields": [ref("note_document")],
        "target": {"record": ref("Document"), "key": "primary"},
        "onUpdate": "noAction",
        "onDelete": "cascade",
        "deferrable": False,
        "relationship": {"module": MODULE, "id": "note_document"},
    }
    tables = [
        table(
            "Document",
            rules(select=document_rule, update=document_rule),
            detail=detail,
        ),
        table("Access", rules(select=NAMES_THE_READER)),
        table(
            "Note",
            rules(select=ON_READABLE_DOCUMENT, insert=ON_READABLE_DOCUMENT),
            [foreign_key],
        ),
    ]
    return {
        "umf": "0.10.0",
        "id": "batten.tests.library",
        "title": "Fabricated library",
        "vocabularies": {"umf.tables": {"version": "0.1.0"}},
        "modules": [
            {
                "id": MODULE,
                "namespace": "batten.tests.library",
                "elements": [*fields, *records],
                "relationships": [relationship],
                "extensions": {
                    "umf.tables": {
                        "profile": "postgresql18/0.1",
                        "tables": tables,
                        "seedSets": [],
                        "commands": commands(),
                    }
                },
            }
        ],
    }
