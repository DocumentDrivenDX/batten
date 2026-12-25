"""Prepare the approval-desk deployment documents for the proving image."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

PEOPLE = {"ana": "approval_ana", "ben": "approval_ben", "cam": "approval_cam"}
RESOURCE = "postgres:example/host-proving"
CONFIGURATION = {
    "module": "approval",
    "schema": "approval_app",
    "ownerRole": "approval_owner",
    "personRole": "approval_person",
    "batchRole": "approval_batch",
    "groupRoles": {"reviewers": "approval_reviewers"},
}
AUTHORIZATION = {
    name: {"kind": "roles", "roles": [role]}
    for name, role in (
        ("list_requests", "member"),
        ("get_request", "member"),
        ("submit_request", "member"),
        ("decide_request", "reviewer"),
    )
}


def unseeded(model: Path) -> bytes:
    document = json.loads(model.read_bytes())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    return json.dumps(document).encode()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo", type=Path)
    parser.add_argument("app", type=Path, help="App source directory with wheels/")
    parser.add_argument("operator", type=Path, help="operator file directory")
    args = parser.parse_args()
    from app_install import write_operator_install
    from batten.hosting.databricks._relational import HOSTED, DataBinding
    from host_locks import UMF_RUNTIME
    from prepare_databricks_app import prepare

    source = unseeded(args.repo / "examples/approval-desk/model/approval.umf.json")
    deployment = args.app / "deployment"
    deployment.mkdir(parents=True, exist_ok=True)
    args.operator.mkdir(parents=True, exist_ok=True)
    bundle = args.app / "app.bab"
    manifest = {
        "format": "batten.bundle/1",
        "application": {
            "id": json.loads(source)["id"],
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "authorization": AUTHORIZATION,
    }
    with ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("application.umf.json", source)
    for name in ("app.js", "app.css"):
        (deployment / name).write_text(f"/* fabricated {name} */")
    principals = {n: f"user:{n}@example.org" for n in PEOPLE}
    identities = {
        "identityBindings": [
            {"principal": p, "subject": f"{i}@456", "key": f"key-{i}@456"}
            for i, p in enumerate(principals.values(), 1)
        ],
        "roles": [
            {"role": "member", "principals": list(principals.values())},
            {"role": "reviewer", "principals": [principals["ben"]]},
        ],
    }
    (args.operator / "identities.json").write_text(json.dumps(identities))
    sha = prepare(
        bundle,
        deployment,
        args.operator / "identities.json",
        RESOURCE,
        None,
        None,
        DataBinding(HOSTED),
        "standalone",
        None,
        None,
        source=args.app,
        wheels=args.app / "wheels",
    )
    roles = {
        "people": {principals[n]: role for n, role in PEOPLE.items()},
        "memberships": {"reviewers": [principals["ben"]]},
    }
    (args.operator / "roles.json").write_text(json.dumps(roles))
    (args.operator / "configuration.json").write_text(json.dumps(CONFIGURATION))
    write_operator_install(
        args.operator / "operator-requirements.txt", args.app / "wheels"
    )
    print(
        json.dumps({
            "BATTEN_ENVIRONMENT_SHA256": sha,
            "resource": RESOURCE,
            "umf_runtime_url": UMF_RUNTIME.url,
        })
    )


if __name__ == "__main__":
    main()
