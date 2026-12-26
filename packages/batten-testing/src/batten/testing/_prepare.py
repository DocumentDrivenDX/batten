from __future__ import annotations

import json
import tempfile
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from batten.contracts import Operation
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import EMBEDDED, Deployment, load
from batten.hosting.databricks._environment import key_from_environment
from batten.hosting.databricks._permissions_cli import approve_release, operator
from batten.hosting.databricks._preparation import OWN_BUNDLE
from batten.hosting.databricks._preparation import prepare as prepare_documents
from batten.hosting.databricks._relational import DataBinding
from batten.hosting.databricks._stores import provision_stores
from batten.permissions import Ledger, Policy
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.umf_postgres.hosted import HostedConnection

from ._workspace import FakeWorkspace

OPERATOR = "user:operator@example.invalid"


class Prepared(NamedTuple):
    bundle: Path
    folder: Path
    digest: str


def _file(
    directory: Path, name: str, value: Mapping[str, Any] | Path | None
) -> Path | None:
    if value is None or isinstance(value, Path):
        return value
    path = directory / name
    path.write_text(json.dumps(value))
    return path


def _unpinned(names: Iterable[str]) -> list[str]:
    return sorted(names)


def prepare(
    bundle: Path,
    folder: Path,
    identities: Mapping[str, Any] | Path,
    resource: str,
    *,
    authors: Sequence[str],
    jobs: Mapping[str, Any] | Path | None = None,
    capabilities: Mapping[str, Any] | Path | None = None,
    data: DataBinding | None = None,
    mode: str = EMBEDDED,
    operations: Sequence[Operation] | None = None,
    roles: Mapping[str, Collection[str]] | None = None,
    entitlements: Mapping[str, object] | None = None,
    job_operations: Collection[str] = (),
) -> Prepared:
    """Runs preparation's own code into `folder` and returns the bundle to deploy, the
    folder and the digest to approve. The inputs are the ones the preparation script
    reads, given as values or as files. `authors` is required; an empty list turns the
    stop on authors approving their own release off. The App install file is written into `folder`,
    with Batten's own wheels named without versions or hashes, so nothing is read from a package
    index and the file is not one to install from."""
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        inputs = Path(scratch)
        identity_file = _file(inputs, "identities.json", identities)
        assert identity_file is not None
        digest = prepare_documents(
            bundle,
            folder,
            identity_file,
            resource,
            _file(inputs, "jobs.json", jobs),
            _file(inputs, "capabilities.json", capabilities),
            data,
            mode,
            operations,
            roles,
            entitlements=entitlements,
            authors=authors,
            job_operations=job_operations,
            source=folder,
            published=_unpinned,
        )
    deployed = folder / OWN_BUNDLE if operations is not None else bundle
    return Prepared(deployed, folder, digest)


async def provision(
    deployment: Deployment,
    database: HostedConnection | str,
    logins: Sequence[str],
) -> dict[str, int]:
    """Installs the stores for `logins` as `stores-migrate --provision` does, on a
    connection that may create roles and schemas."""
    return await provision_stores(deployment, database, logins)


async def approve(
    deployment: Deployment,
    database: str,
    workspace: FakeWorkspace,
    *,
    requests: Collection[str] | None = None,
    approver: str = OPERATOR,
) -> list[dict[str, object]]:
    """Approves the release's pending requests, as `permissions approve-release` does:
    all of them, or those whose keys are in `requests`. Decisions are signed with batten's
    ledger key from the environment, which the host reads back. The result is one line
    per request, ending in a summary."""
    plan = deployment.stores
    key = key_from_environment(deployment)
    if plan is None or key is None:
        raise ValueError("the deployment keeps no permission ledger")
    source = ConnectionSource(SourceSettings(conninfo=database, schema=plan.schema))
    try:
        ledger = Ledger(PostgresEventStore(source, keys=LedgerKeys(key)), Policy())
        release = (deployment.artifact.id, deployment.artifact.digest)
        expected = (
            {i.request.key for i in await ledger.listing() if i.status == "pending"}
            if requests is None
            else set(requests)
        )
        return await approve_release(ledger, release, expected, operator(approver))
    finally:
        await source.aclose()


def bindings(
    bundle: Path, deployment: Path, digest: str, *, workspace: FakeWorkspace
) -> DatabricksBindings:
    """The bindings batten builds for the documents, with no host and no database. It
    loads them first, so a digest or a document batten refuses is refused here."""
    load(deployment, bundle, digest)
    return DatabricksBindings()
