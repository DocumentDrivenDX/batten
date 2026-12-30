"""Pin a Batten app release and hosted artifacts for the Databricks Apps adapter."""

from __future__ import annotations

import sys
from pathlib import Path

from batten.hosting.databricks._deployment import (
    APPS,
    EMBEDDED,
    LOCK,
    STANDALONE,
    bounded,
    object_fields,
)
from batten.hosting.databricks._install import write_operator_install
from batten.hosting.databricks._preparation import (
    OWN_BUNDLE,
    authors_notice,
    named,
    prepare,
    read_roles,
)
from batten.hosting.databricks._relational import data_binding
from batten.hosting.local.artifacts import ArgumentParser, parse_json

__all__ = ["OWN_BUNDLE", "main", "prepare"]


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("identities", type=Path)
    parser.add_argument("resource")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument(
        "--authors",
        help="the principals, user:<address>, comma-separated, whose approval of their "
        "own release is refused; written into the environment document",
    )
    who.add_argument(
        "--no-authors",
        action="store_true",
        help="name no authors: the stop on approving one's own release is off for "
        "this deployment",
    )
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
        "(Lakebase or the TablePort provider); default is the prepared application by DSN",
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
    parser.add_argument(
        "--profile",
        choices=APPS,
        default=LOCK,
        help="the App's lock: databricks-apps, or databricks-apps-mcp for an App that "
        "serves MCP (ADR-027)",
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
    authors = [] if args.no_authors else args.authors.split(",")
    digest = prepare(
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
        authors=authors,
        profile=args.profile,
    )
    print(digest)
    print(authors_notice(authors), file=sys.stderr)
    if args.operator_install is not None:
        write_operator_install(args.operator_install, args.wheels)


if __name__ == "__main__":
    main()
