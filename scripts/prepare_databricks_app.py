"""Pin a Batten app release and hosted artifacts for the Databricks Apps adapter."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from batten.hosting.databricks._channels import profile_of
from batten.hosting.databricks._deployment import (
    CAPABILITIES_MODULE,
    CAPABILITY_REQUIREMENTS,
    EMBEDDED,
    IDENTITY,
    JOBS_MODULE,
    JOBS_REQUIREMENTS,
    MAX_ARCHIVE,
    MODULE,
    RENDERER,
    REQUIREMENT,
    STANDALONE,
    bounded,
    digest,
    installed_cohort,
    jobs_binding,
    load,
    object_fields,
    pin,
)
from batten.hosting.databricks._relational import (
    DataBinding,
    binding_settings,
    data_binding,
)
from batten.hosting.databricks._stores_binding import (
    STORES_PROVIDER,
    STORES_REQUIREMENT,
)
from batten.hosting.local.artifacts import parse_json, prepare_release, refusal_notice
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, write_install_plan
from prepare_postgres_install import compile_install_statements


def write_descriptor(directory: Path, kind: str, payload: dict[str, Any]) -> bytes:
    namespace = f"batten.{kind}"
    content = (
        json.dumps(
            {
                "umf": "0.10.0",
                "id": payload["id"],
                "vocabularies": {namespace: {"version": "0.1.0"}},
                "modules": [],
                "extensions": {namespace: {"kind": kind, "version": "1", **payload}},
            },
            indent=2,
        )
        + "\n"
    ).encode()
    (directory / f"{kind}.umf.json").write_bytes(content)
    return content


def read_jobs(path: Path | None) -> dict[str, Any]:
    """Declarations (`jobs`, `schedules`) plus where they are bound (`prefix`, `resource`) and,
    optionally, the operator's ceiling for one run (`max_seconds`)."""
    if path is None:
        return {}
    value = parse_json(bounded(path).decode())
    allowed = {"jobs", "schedules", "prefix", "resource", "max_seconds"}
    if not isinstance(value, dict) or not set(value) <= allowed:
        raise ValueError("unsupported jobs file")
    if not {"prefix", "resource"} <= set(value) or not set(value) & set(
        JOBS_REQUIREMENTS
    ):
        raise ValueError("jobs file needs prefix, resource and jobs or schedules")
    return value


def job_requirements(declared: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": name,
            "interface": {"id": interface, "version": "1"},
            "required": True,
            "settings": {name: declared[name]},
        }
        for name, interface in JOBS_REQUIREMENTS.items()
        if name in declared
    ]


def read_capabilities(path: Path | None) -> dict[str, Any]:
    """Declared hooks (operation names), capability settings keyed by setting name, and
    `stores`: the settings of the `batten.postgres.stores` binding. `stores` may carry
    `resource`, which defaults to the application's own database."""
    if path is None:
        return {}
    value = parse_json(bounded(path).decode())
    if not isinstance(value, dict) or not set(value) <= {
        "hooks",
        "stores",
        *CAPABILITY_REQUIREMENTS,
    }:
        raise ValueError("unsupported capabilities file")
    return value


def capability_requirements(declared: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": name,
            "interface": {"id": interface, "version": "1"},
            "required": True,
            "settings": {name: declared[name]},
        }
        for name, interface in CAPABILITY_REQUIREMENTS.items()
        if name in declared
    ]


def stores_binding(
    consumer: dict[str, str], resource: str, declared: dict[str, Any] | None
) -> list[dict[str, Any]]:
    if declared is None:
        return []
    settings = {k: v for k, v in declared.items() if k != "resource"}
    return [
        {
            "consumer": consumer,
            "requirement": STORES_REQUIREMENT,
            "provider": STORES_PROVIDER,
            "placement": "in-process",
            "ownership": "borrowed",
            "resource": declared.get("resource", resource),
            "settings": settings,
        }
    ]


def prepare(
    bundle: Path,
    folder: Path,
    identity_file: Path,
    resource: str,
    jobs_file: Path | None = None,
    capabilities_file: Path | None = None,
    data: DataBinding | None = None,
    mode: str = STANDALONE,
) -> str:
    """`data` selects the app-data provider (the prepared worker by DSN when omitted). An
    `embedded` deployment has no renderer files: the application serves its own pages."""
    data = data or DataBinding()
    archive = bounded(bundle, MAX_ARCHIVE)
    artifact, command, _, source, grants, *_ = prepare_release(archive)
    notice = refusal_notice(command.value["operations"], grants)
    if notice is not None:
        print(f"warning: {notice}", file=sys.stderr)
    installation = write_install_plan(command, compile_install_statements(command))
    (folder / INSTALL_PLAN).write_bytes(installation)
    release = pin(artifact.id, source)
    declared = read_jobs(jobs_file)
    extras = job_requirements(declared)
    capabilities = read_capabilities(capabilities_file)
    hooks = [{"operation": name} for name in capabilities.get("hooks", [])]
    composed = bool(hooks or capability_requirements(capabilities))
    given = parse_json(bounded(identity_file).decode())
    identities = object_fields(
        given,
        "identityBindings roles"
        + (" groupRoles" if isinstance(given, dict) and "groupRoles" in given else ""),
        "operator identity map",
    )
    artifacts = [
        release,
        pin("bundle", archive),
        pin(profile_of(command), bounded(folder / "worker.mjs", MAX_ARCHIVE)),
        *(pin(name, bounded(folder / name, MAX_ARCHIVE)) for name in RENDERER[mode]),
        pin(INSTALL_PLAN, installation),
    ]
    consumer = pin(
        f"{artifact.id}.composition",
        write_descriptor(
            folder,
            "application",
            {
                "id": f"{artifact.id}.composition",
                "sdk": "batten/0.1",
                "requires": [
                    REQUIREMENT,
                    *extras,
                    *capability_requirements(capabilities),
                ],
                "artifacts": artifacts,
                "hooks": hooks,
            },
        ),
    )
    services = [
        entry["principal"]
        for entry in identities["identityBindings"]
        if entry["principal"].startswith("service-principal:")
    ]
    settings = {
        "prefix": declared.get("prefix"),
        "runAs": services[0] if services else None,
    }
    if "max_seconds" in declared:
        settings["maxSeconds"] = declared["max_seconds"]
    host = pin(
        f"{artifact.id}.databricks-apps",
        write_descriptor(
            folder,
            "host",
            {
                "id": f"{artifact.id}.databricks-apps",
                "mode": mode,
                "modules": [
                    MODULE,
                    *([JOBS_MODULE] if extras else []),
                    *([CAPABILITIES_MODULE] if composed else []),
                ],
                "identity": IDENTITY,
                "limits": {"bytes": 1_048_576, "items": 1000, "depth": 32},
                "cohort": installed_cohort(data.pin is not None),
                "bindings": [
                    {
                        "consumer": consumer,
                        "requirement": "app-data",
                        "provider": data.provider,
                        "placement": "child-process",
                        "ownership": "borrowed",
                        "resource": resource,
                        "settings": binding_settings(data),
                    },
                    *(
                        jobs_binding(
                            consumer, item["id"], declared["resource"], settings
                        )
                        for item in extras
                    ),
                    *stores_binding(consumer, resource, capabilities.get("stores")),
                ],
            },
        ),
    )
    env = write_descriptor(
        folder,
        "environment",
        {
            "id": f"{artifact.id}.environment",
            "application": {**consumer, "version": "1"},
            "release": release,
            "host": {**host, "version": "1"},
            "access": {
                "use": [
                    entry["principal"]
                    for entry in identities["identityBindings"]
                    if entry["principal"].startswith("user:")
                ],
                "manage": [],
            },
            "publish": {"publishers": [], "approvers": [], "approval": "none"},
            "data": {"resource": resource, "migration": "preserve"},
            **identities,
        },
    )
    result = digest(env)
    load(folder, bundle, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("identities", type=Path)
    parser.add_argument("resource")
    parser.add_argument(
        "--capabilities",
        type=Path,
        help="declared hooks and capability settings",
    )
    parser.add_argument(
        "--jobs",
        type=Path,
        help="declared jobs and schedules, with prefix, resource and optionally max_seconds",
    )
    parser.add_argument(
        "--data-binding",
        type=Path,
        help='JSON {"provider": ..., "settings": ...} for the app-data binding '
        "(Lakebase or the TablePort provider); default is the prepared worker by DSN",
    )
    parser.add_argument(
        "--embedded",
        action="store_true",
        help="for an application that embeds the host and serves its own pages; "
        "the stores in --capabilities must list audit",
    )
    args = parser.parse_args()
    chosen = None
    if args.data_binding is not None:
        value = parse_json(bounded(args.data_binding).decode())
        fields = object_fields(value, "provider settings", "data binding")
        chosen = data_binding(fields["provider"], fields["settings"])
    print(
        prepare(
            args.bundle,
            args.directory,
            args.identities,
            args.resource,
            args.jobs,
            args.capabilities,
            chosen,
            EMBEDDED if args.embedded else STANDALONE,
        )
    )


if __name__ == "__main__":
    main()
