from __future__ import annotations

import hashlib
import json
import os
import pkgutil
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Any, cast

from batten.contracts import ArtifactRef, Operation
from batten.hosting.local.artifacts import (
    parse_json,
    prepare_release,
    refusal_notice,
    table_release,
    with_operations,
)
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand

from . import _lock
from ._channels import profile_of
from ._declared import canonical
from ._deployment import (
    CAPABILITIES_MODULE,
    CAPABILITY_REQUIREMENTS,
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
from ._install_file import install_file
from ._relational import DataBinding, binding_settings
from ._stores_binding import STORES_PROVIDER, STORES_REQUIREMENT

PROFILE = "databricks-apps"
OPERATOR = "databricks-operator"
INDEX = "https://pypi.org/pypi"

OWN_BUNDLE = "application.bab"


def compile_install_statements(command: PreparedCommand) -> list[str]:
    from umf_codegen import compile_table_deployment

    physical = command.value.get("physical")
    if not isinstance(physical, dict):
        raise ValueError("prepared command has no physical PostgreSQL model")
    compiled = compile_table_deployment(
        json.dumps(physical),
        configuration={
            "module": physical["modules"][0]["id"],
            "schema": "app_data",
            "ownerRole": "batten_guard_owner",
            "personRole": "batten_guard_runner",
            "batchRole": "batten_guard_batch",
            "groupRoles": {},
        },
    )
    if compiled["status"] != "compiled":
        raise ValueError("UMF physical deployment compilation refused")
    bundle = cast(dict[str, Any], compiled["bundle"])
    return [step["sql"] for step in bundle["steps"]]


def published_wheels(names: Iterable[str]) -> list[str]:
    """Batten's own wheels on PyPI at the version of the running `batten-local`."""
    version = installed_version("novirhyza-batten-local")
    lines = []
    for name in sorted(names):
        try:
            with urllib.request.urlopen(f"{INDEX}/{name}/{version}/json") as response:
                files = json.load(response)["urls"]
        except urllib.error.HTTPError as error:
            raise SystemExit(
                f"{name} {version} is not on PyPI; pass the wheels instead"
            ) from error
        [found] = [
            item["digests"]["sha256"]
            for item in files
            if item["filename"].endswith("-py3-none-any.whl")
        ]
        lines.append(f"{name}=={version} --hash=sha256:{found}")
    return lines


def declare_wheels(directory: Path) -> list[dict[str, str]]:
    declared = []
    for path in sorted(directory.glob("*.whl")):
        name, version = path.name.split("-")[:2]
        declared.append({
            "name": canonical(name),
            "version": version,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    return declared


Published = Callable[[Iterable[str]], list[str]]


def declare_install(
    source: Path,
    wheels: Path | None,
    folder: Path,
    published: Published | None = None,
) -> dict[str, Any]:
    """Writes the App's `requirements.txt` into `source` and declares it, and the wheels.
    Without wheels, Batten's own distributions are pinned from PyPI at this version, or
    by `published`."""
    lock = _lock.load(PROFILE)
    target = source / "requirements.txt"
    if wheels is None:
        pins = (published or published_wheels)(lock["own"])
        target.write_text(install_file(lock, None, pins))
        declared: dict[str, Any] = {}
    else:
        if wheels.resolve() != (source / "wheels").resolve():
            raise ValueError(f"the wheels must be in {source / 'wheels'}")
        target.write_text(install_file(lock, wheels))
        declared = {"wheels": declare_wheels(wheels)}
    return {
        **declared,
        "install": {
            "path": Path(os.path.relpath(target, folder)).as_posix(),
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        },
    }


def write_operator_install(target: Path, wheels: Path | None) -> None:
    """Writes the operator's install file (ADR-025): Batten's own wheels from `wheels`, or
    from PyPI at this version, and the operator's lock. It is not declared: the App never
    installs it, and the operator's commands do not check how their environment was built."""
    lock = _lock.load(OPERATOR)
    if wheels is None:
        published = published_wheels(lock["own"])
        target.write_text(install_file(lock, None, published, application=False))
    else:
        target.write_text(install_file(lock, wheels, application=False))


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
    published: Published | None = None,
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
                **declare_install(source or folder.parent, wheels, folder, published),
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
