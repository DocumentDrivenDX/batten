"""A deployment that serves the approval desk's UMF tables, prepared as an operator would.
All data is fabricated."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from batten.contracts import Operation
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._relational import HOSTED, DataBinding
from prepare_databricks_app import OWN_BUNDLE, prepare

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
RESOURCE = "postgres:example/app"
ANA, BEN, CAM = (f"user:{name}@example.org" for name in ("ana", "ben", "cam"))
PEOPLE = {ANA: "approval_ana", BEN: "approval_ben", CAM: "approval_cam"}
MEMBERSHIPS = {"reviewers": [BEN]}
CONFIGURATION = {
    "module": "approval",
    "schema": "approval_app",
    "ownerRole": "approval_owner",
    "personRole": "approval_person",
    "batchRole": "approval_batch",
    "groupRoles": {"reviewers": "approval_reviewers"},
}
SUBJECTS = {person: f"{n}@456" for n, person in enumerate(PEOPLE, 1)}


def roles(*names: str) -> dict[str, object]:
    return {"kind": "roles", "roles": list(names)}


# `edit_request` is left out, so nobody may call it.
AUTHORIZATION: dict[str, object] = {
    "list_requests": roles("member"),
    "get_request": roles("member"),
    "submit_request": roles("member"),
    "decide_request": roles("reviewer"),
}


def bundle(
    path: Path, authorization: dict[str, object] | None, source: bytes | None = None
) -> Path:
    source = MODEL.read_bytes() if source is None else source
    manifest: dict[str, object] = {
        "format": "batten.bundle/1",
        "application": {
            "id": json.loads(source)["id"],
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
    }
    if authorization is not None:
        manifest["authorization"] = authorization
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("application.umf.json", source)
    return path


def unseeded() -> bytes:
    """The desk's model without its seed set, which a prepared install refuses."""
    document = json.loads(MODEL.read_bytes())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    return json.dumps(document).encode()


def with_text_column(source: bytes, name: str) -> bytes:
    """The next release: the first table has one more optional text column. Its field comes
    last in the module's elements, because UMF refuses one put among the others."""
    document = json.loads(source)
    module = document["modules"][0]
    table = module["extensions"]["umf.tables"]["tables"][0]
    elements = {element["id"]: element for element in module["elements"]}
    reference = {"module": module["id"], "element": name}
    module["elements"].append({
        "id": name,
        "name": name,
        "kind": "field",
        "scalarType": "string",
        "cardinality": "one",
        "nullability": "absent-allowed",
        "extensions": {},
    })
    elements[table["record"]["element"]]["members"].append(reference)
    table["columns"].append({
        "field": reference,
        "name": name,
        "nativeType": {"kind": "text"},
    })
    return json.dumps(document).encode()


def roster() -> dict[str, object]:
    """Ana and Cam are members. Ben is a member and a reviewer."""
    return {
        "identityBindings": [
            {"principal": person, "subject": subject, "key": f"key-{subject}"}
            for person, subject in SUBJECTS.items()
        ],
        "roles": [
            {"role": "member", "principals": [ANA, BEN, CAM]},
            {"role": "reviewer", "principals": [BEN]},
        ],
    }


def table_deployment(
    folder: Path,
    data: DataBinding | None = None,
    *,
    mode: str = "standalone",
    authorization: dict[str, object] | None = AUTHORIZATION,
    people: dict[str, object] | None = None,
    stores: dict[str, Any] | None = None,
    jobs: Mapping[str, object] | None = None,
    operations: Sequence[Operation] | None = None,
    may_call: Mapping[str, Sequence[str]] | None = None,
    job_operations: Sequence[str] = (),
    source: bytes | None = None,
    entitlements: Mapping[str, object] | None = None,
) -> tuple[Deployment, Path, str]:
    """The admitted deployment, its bundle and the digest the operator approved."""
    folder.mkdir(parents=True, exist_ok=True)
    archive = bundle(folder / "app.bab", authorization, source)
    for name in ("app.js", "app.css"):
        (folder / name).write_text(f"/* fabricated {name} */")
    (folder / "identities.json").write_text(json.dumps(people or roster()))
    given: dict[str, Path | None] = {"jobs": None, "stores": None}
    for name, value in (("jobs", jobs), ("stores", stores)):
        if value is not None:
            found = folder / f"{name}.json"
            found.write_text(json.dumps(value))
            given[name] = found
    approval = prepare(
        archive,
        folder,
        folder / "identities.json",
        RESOURCE,
        given["jobs"],
        given["stores"],
        data or DataBinding(HOSTED),
        mode,
        operations,
        may_call,
        entitlements=entitlements,
        job_operations=job_operations,
    )
    if operations is not None:
        archive = folder / OWN_BUNDLE
    return load(folder, archive, approval), archive, approval


def headers(person: str) -> dict[str, str]:
    """What the Databricks Apps proxy forwards for a signed-in person."""
    return {
        "x-forwarded-email": person.removeprefix("user:"),
        "x-forwarded-user": SUBJECTS[person],
        "x-forwarded-host": HOST,
        "origin": ORIGIN,
    }


HOST = "desk.example.cloud.databricks.com"
ORIGIN = f"https://{HOST}"
