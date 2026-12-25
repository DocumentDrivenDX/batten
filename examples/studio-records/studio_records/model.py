"""The studio's team, app and version records as UMF tables, with UMF row rules."""

from __future__ import annotations

import json
from typing import Any

MODULE = "studio"
FIELDS: dict[str, tuple[str, ...]] = {
    "Team": ("team_id", "team_name", "team_by", "team_at"),
    "TeamMember": ("tm_team", "tm_principal", "tm_role"),
    "App": ("app_id", "app_team", "app_name", "app_owner"),
    "AppVersion": (
        "ver_app",
        "ver_number",
        "ver_by",
        "ver_at",
        "ver_summary",
        "ver_sha256",
        "ver_document",
        "ver_key",
    ),
}
KEYS: dict[str, tuple[str, ...]] = {
    "Team": ("team_id",),
    "TeamMember": ("tm_team", "tm_principal"),
    "App": ("app_id",),
    "AppVersion": ("ver_app", "ver_number"),
}
TABLES = {
    "Team": "team",
    "TeamMember": "team_member",
    "App": "app",
    "AppVersion": "app_version",
}
CONFIGURATION: dict[str, Any] = {
    "module": MODULE,
    "schema": "studio_app",
    "ownerRole": "studio_owner",
    "personRole": "studio_person",
    "batchRole": "studio_batch",
    "groupRoles": {"studio-builders": "studio_builders"},
}
DENY = {"kind": "deny"}
ALLOW = {"kind": "allow"}


def ref(element: str) -> dict[str, str]:
    return {"module": MODULE, "element": element}


def owner(field: str) -> dict[str, object]:
    return {"kind": "owner", "field": ref(field)}


def step(relationship: str) -> list[dict[str, str]]:
    return [{"module": MODULE, "id": relationship, "direction": "forward"}]


NAMES_ME: dict[str, object] = {
    "kind": "any",
    "rules": [
        owner("tm_principal"),
        {"kind": "memberOf", "field": ref("tm_principal")},
    ],
}
IN_TEAM: dict[str, object] = {
    "kind": "related",
    "record": ref("TeamMember"),
    "matches": [{"source": ref("team_id"), "target": ref("tm_team")}],
    "rule": NAMES_ME,
}
SEES_TEAM = {"kind": "any", "rules": [owner("team_by"), IN_TEAM]}
APP_IN_MY_TEAM = {"kind": "via", "path": step("app_team"), "rule": SEES_TEAM}
SEES_APP = {"kind": "any", "rules": [owner("app_owner"), APP_IN_MY_TEAM]}
REGISTERS_APP = {"kind": "all", "rules": [owner("app_owner"), APP_IN_MY_TEAM]}
ON_VISIBLE_APP = {"kind": "via", "path": step("version_app"), "rule": SEES_APP}
SAVES_VERSION = {"kind": "all", "rules": [owner("ver_by"), ON_VISIBLE_APP]}


def rules(**commands: object) -> dict[str, object]:
    return {c: commands.get(c, DENY) for c in ("select", "insert", "update", "delete")}


PERSON = {
    "Team": rules(select=SEES_TEAM, insert=owner("team_by")),
    "TeamMember": rules(select=NAMES_ME),
    "App": rules(select=SEES_APP, insert=REGISTERS_APP),
    "AppVersion": rules(select=ON_VISIBLE_APP, insert=SAVES_VERSION),
}
BATCH = {"TeamMember": rules(select=ALLOW, insert=ALLOW)}
BATCH_TABLES = {"writes": ["insert_member"]}
RELATIONSHIPS = {
    "member_team": ("TeamMember", "tm_team", "Team"),
    "app_team": ("App", "app_team", "Team"),
    "version_app": ("AppVersion", "ver_app", "App"),
}


def where(field: str) -> dict[str, object]:
    return {
        "op": "eq",
        "field": ref(field),
        "value": {"kind": "parameter", "parameter": field},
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


def listing(
    name: str, record: str, by: tuple[str, ...] = (), *, descending: bool = False
) -> dict[str, object]:
    return command(
        name,
        by,
        {
            "kind": "read",
            "table": TABLES[record],
            "fields": [ref(f) for f in FIELDS[record]],
            "where": where(by[0]) if by else {"op": "all"},
            "orderBy": [
                {"field": ref(k), "direction": "desc" if descending else "asc"}
                for k in KEYS[record]
            ],
            "result": "page",
            "cursorKey": "primary",
            "maxRows": 50,
        },
        write=False,
    )


def lookup(name: str, record: str, field: str) -> dict[str, object]:
    return command(
        name,
        (field,),
        {
            "kind": "read",
            "table": TABLES[record],
            "fields": [ref(f) for f in FIELDS[record]],
            "where": where(field),
            "orderBy": [],
            "result": "optional",
            "maxRows": 1,
        },
        write=False,
    )


def insert(name: str, record: str) -> dict[str, object]:
    fields = FIELDS[record]
    return command(
        name,
        fields,
        {
            "kind": "insert",
            "table": TABLES[record],
            "values": [
                {"field": ref(f), "value": {"kind": "parameter", "parameter": f}}
                for f in fields
            ],
            "returning": [ref(k) for k in KEYS[record]],
            "maxRows": 1,
        },
        write=True,
    )


def commands() -> list[dict[str, object]]:
    return [
        listing("list_teams", "Team"),
        listing("list_members", "TeamMember", ("tm_team",)),
        listing("list_apps", "App"),
        listing("list_versions", "AppVersion", ("ver_app",), descending=True),
        lookup("get_team", "Team", "team_id"),
        lookup("find_version", "AppVersion", "ver_key"),
        insert("insert_team", "Team"),
        insert("insert_member", "TeamMember"),
        insert("insert_app", "App"),
        insert("insert_version", "AppVersion"),
    ]


def table(record: str) -> dict[str, object]:
    keys = [
        {
            "id": name,
            "name": name,
            "fields": [ref(field)],
            "target": {"record": ref(target), "key": "primary"},
            "onUpdate": "noAction",
            "onDelete": "noAction",
            "deferrable": False,
            "relationship": {"module": MODULE, "id": name},
        }
        for name, (source, field, target) in RELATIONSHIPS.items()
        if source == record
    ]
    return {
        "id": TABLES[record],
        "record": ref(record),
        "name": TABLES[record],
        "columns": [
            {"field": ref(f), "name": f, "nativeType": {"kind": "text"}}
            for f in FIELDS[record]
        ],
        "indexes": [],
        "checks": [],
        "foreignKeys": keys,
        "policy": {
            "mode": "native-rls",
            "person": PERSON[record],
            "batch": BATCH.get(record, rules()),
        },
    }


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
        for members in FIELDS.values()
        for name in members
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
    relationships = [
        {
            "id": name,
            "name": name,
            "source": [ref(source)],
            "target": [{**ref(target), "key": "primary"}],
            "sourceMultiplicity": {"min": 0, "max": "*"},
            "targetMultiplicity": {"min": 1, "max": 1},
            "targetLifecycle": "independent",
            "directed": True,
        }
        for name, (source, _field, target) in RELATIONSHIPS.items()
    ]
    return {
        "umf": "0.10.0",
        "id": "batten.examples.studio-records",
        "title": "Fabricated studio records",
        "vocabularies": {"umf.tables": {"version": "0.1.0"}},
        "modules": [
            {
                "id": MODULE,
                "namespace": "batten.examples.studio",
                "elements": [*fields, *records],
                "relationships": relationships,
                "extensions": {
                    "umf.tables": {
                        "profile": "postgresql18/0.1",
                        "tables": [table(record) for record in FIELDS],
                        "seedSets": [],
                        "commands": commands(),
                    }
                },
            }
        ],
    }


def main() -> None:
    print(json.dumps(model(), indent=1))


if __name__ == "__main__":
    main()
