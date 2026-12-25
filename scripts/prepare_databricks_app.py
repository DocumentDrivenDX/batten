"""Pin a Batten app release and hosted artifacts for the Databricks Apps adapter."""

from __future__ import annotations

import argparse
import json
import pkgutil
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from app_install import declare_install, write_operator_install
from batten.contracts import ArtifactRef, Operation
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
from batten.hosting.local.artifacts import (
    parse_json,
    prepare_release,
    refusal_notice,
    table_release,
    with_operations,
)
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, write_install_plan
from prepare_postgres_install import compile_install_statements

OWN_BUNDLE = "application.bab"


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
    if not isinstance(value, dict):
        raise ValueError("unsupported capabilities file")
    unknown = sorted(set(value) - {"hooks", "stores", *CAPABILITY_REQUIREMENTS})
    if unknown:
        raise ValueError(f"unsupported capabilities file: {', '.join(unknown)}")
    return value


def named(name: str | None) -> Any:
    return None if name is None else pkgutil.resolve_name(name)


def read_roles(path: Path | None) -> dict[str, list[str]] | None:
    """Who may call each of the application's own operations."""
    if path is None:
        return None
    value = parse_json(bounded(path).decode())
    if not isinstance(value, dict) or not all(
        isinstance(held, list) for held in value.values()
    ):
        raise ValueError("the roles file maps each operation to a list of roles")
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


def release_artifacts(
    archive: bytes, folder: Path, mode: str, *, tables: bool
) -> tuple[ArtifactRef, list[dict[str, str]]]:
    """Pin what the release is made of, and warn about operations nobody may call. A prepared
    worker also gets its installation plan; tables are installed by `tables-migrate`."""
    pages = [pin(name, bounded(folder / name, MAX_ARCHIVE)) for name in RENDERER[mode]]
    if tables:
        found = table_release(archive)
        warn([operation.id for operation in found.operations], found.grants)
        return found.artifact, [
            pin(found.artifact.id, found.source),
            pin("bundle", archive),
            *pages,
        ]
    artifact, command, _, source, grants, *_ = prepare_release(archive)
    warn(command.value["operations"], grants)
    installation = write_install_plan(command, compile_install_statements(command))
    (folder / INSTALL_PLAN).write_bytes(installation)
    return artifact, [
        pin(artifact.id, source),
        pin("bundle", archive),
        pin(profile_of(command), bounded(folder / "worker.mjs", MAX_ARCHIVE)),
        *pages,
        pin(INSTALL_PLAN, installation),
    ]


def write_operations(
    bundle: Path,
    folder: Path,
    operations: Sequence[Operation],
    roles: Mapping[str, Collection[str]],
    *,
    entitlements: Mapping[str, object] | None = None,
    jobs: Collection[str] = (),
) -> Path:
    """The bundle to deploy, with the application's operations in its manifest. It is a new
    file beside the descriptors, so `bundle` and its digest stay as they were."""
    written = folder / OWN_BUNDLE
    if written.resolve() == bundle.resolve():
        raise ValueError(f"{OWN_BUNDLE} is written here: give another bundle")
    raw = with_operations(
        bounded(bundle, MAX_ARCHIVE),
        operations,
        roles,
        entitlements=entitlements,
        jobs=jobs,
    )
    written.write_bytes(raw)
    print(f"deploy {written} (sha256 {digest(raw)})", file=sys.stderr)
    return written


def warn(operations: Sequence[str], grants: Mapping[str, object]) -> None:
    notice = refusal_notice(operations, grants)
    if notice is not None:
        print(f"warning: {notice}", file=sys.stderr)


def prepare(
    bundle: Path,
    folder: Path,
    identity_file: Path,
    resource: str,
    jobs_file: Path | None = None,
    capabilities_file: Path | None = None,
    data: DataBinding | None = None,
    mode: str = STANDALONE,
    operations: Sequence[Operation] | None = None,
    roles: Mapping[str, Collection[str]] | None = None,
    *,
    entitlements: Mapping[str, object] | None = None,
    job_operations: Collection[str] = (),
    wheels: Path | None = None,
    source: Path | None = None,
) -> str:
    """`data` selects the app-data provider (the prepared worker by DSN when omitted). An
    `embedded` deployment has no renderer files: the application serves its own pages.
    `operations` are the ones the application gives its local host, and `roles` who may call
    each. They are written into a copy of the bundle, `folder / OWN_BUNDLE`, which is then the
    one to deploy, with `entitlements`, the settings of the local host, and `job: true` on the
    ones in `job_operations`: only those may be job functions. `wheels` is the directory of
    the wheels the App installs from files: Batten's own and at most one of the
    application's, in `source / "wheels"`. Each is declared with its hash, and the host
    admits no other. The App's `requirements.txt` is always written into `source`, the App
    source directory (the parent of `folder` when omitted), and declared by its hash
    (ADR-024)."""
    data = data or DataBinding()
    folder.mkdir(parents=True, exist_ok=True)
    if (operations is None) != (roles is None):
        raise ValueError("operations and the roles that may call them go together")
    if entitlements is not None and operations is None:
        raise ValueError("entitlements need the application's own operations")
    if job_operations and operations is None:
        raise ValueError("job operations need the application's own operations")
    if operations is not None and roles is not None:
        if not data.tables:
            raise ValueError("an application's own operations need UMF tables")
        bundle = write_operations(
            bundle,
            folder,
            operations,
            roles,
            entitlements=entitlements,
            jobs=job_operations,
        )
    archive = bounded(bundle, MAX_ARCHIVE)
    artifact, artifacts = release_artifacts(archive, folder, mode, tables=data.tables)
    release = artifacts[0]
    declared = read_jobs(jobs_file)
    extras = job_requirements(declared)
    capabilities = read_capabilities(capabilities_file)
    hooks = [{"operation": name} for name in capabilities.get("hooks", [])]
    composed = bool(hooks or capability_requirements(capabilities))
    given = parse_json(bounded(identity_file).decode())
    optional = ("groupRoles", "groupNames")
    present = [k for k in optional if isinstance(given, dict) and k in given]
    identities = object_fields(
        given,
        " ".join(["identityBindings", "roles", *present]),
        "operator identity map",
    )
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
                **declare_install(source or folder.parent, wheels, folder),
            },
        ),
    )
    services = [
        entry["principal"]
        for entry in identities["identityBindings"]
        if entry["principal"].startswith("service-principal:")
    ]
    if extras and len(services) != 1:
        raise ValueError(
            "the release declares jobs, so identityBindings needs exactly one service "
            'principal to run them as, one starting with "service-principal:"; '
            f"found {len(services)}"
        )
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
                "cohort": installed_cohort(),
                "bindings": [
                    {
                        "consumer": consumer,
                        "requirement": "app-data",
                        "provider": data.provider,
                        "placement": data.placement,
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
    parser.add_argument(
        "--operations",
        metavar="MODULE:NAME",
        help="the application's own tuple of Operation, in an installed module; written into "
        f"DIRECTORY/{OWN_BUNDLE}, the bundle to deploy. Needs --operation-roles",
    )
    parser.add_argument(
        "--operation-roles",
        type=Path,
        help='JSON {"<operation>": ["<role>", ...]}; an operation left out is for nobody',
    )
    parser.add_argument(
        "--job-operation",
        action="append",
        default=[],
        metavar="OPERATION",
        help="one of --operations that may run as a job function; repeat for each",
    )
    parser.add_argument(
        "--entitlements",
        metavar="MODULE:NAME",
        help="the application's own `batten.entitlements` settings, written beside the operations",
    )
    parser.add_argument(
        "--wheels",
        type=Path,
        help="the directory of the wheels the App installs from files: Batten's own and at "
        "most one of the application's, in the App source directory's wheels/; each is "
        "declared with its hash (ADR-024). Without it, Batten's own come from PyPI",
    )
    parser.add_argument(
        "--app-source",
        type=Path,
        help="the App source directory, where requirements.txt is written and declared "
        "(default: the deployment folder's parent; ADR-024)",
    )
    parser.add_argument(
        "--operator-install",
        type=Path,
        metavar="FILE",
        help="also write the operator's install file here, outside the App source: "
        "Batten's own wheels and the databricks-operator lock (ADR-025)",
    )
    args = parser.parse_args()
    if args.operator_install is not None:
        if args.operator_install.resolve().is_relative_to(
            (args.app_source or args.directory.parent).resolve()
        ):
            parser.error("--operator-install must be outside the App source directory")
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
            named(args.operations),
            read_roles(args.operation_roles),
            entitlements=named(args.entitlements),
            job_operations=args.job_operation,
            wheels=args.wheels,
            source=args.app_source,
        )
    )
    if args.operator_install is not None:
        write_operator_install(args.operator_install, args.wheels)


if __name__ == "__main__":
    main()
