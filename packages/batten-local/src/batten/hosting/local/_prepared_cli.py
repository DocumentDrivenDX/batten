"""Explicit command-line composition for a trusted native artifact."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import cast

from batten.asgi import LocalIdentities
from batten.contracts import HostConfig, HostServices, Operation, OperationCall
from batten.runtime import create_host
from batten.umf_postgres.local.prepared import GuardedPostgres, load_prepared

from ._bundle import parse_json, read_application
from ._observations import LocalObservations


async def run_prepared(args: argparse.Namespace) -> int:
    artifact, _, _ = read_application(args.bundle)
    if args.prepared_sha256 is None or args.actor is None:
        raise ValueError("prepared mode requires --prepared-sha256 and --actor")
    command = load_prepared(args.prepared, args.prepared_sha256, artifact.digest)
    if args.operation != command.operation:
        raise ValueError("operation is not admitted by the prepared command")
    if args.actor not in command.actors:
        raise ValueError("unknown local fixture actor")
    values = parse_json(args.inputs)
    if not isinstance(values, dict):
        raise ValueError("operation inputs must be a JSON object")
    data = (args.data or Path(".local/bundles") / command.digest).resolve()
    provider = GuardedPostgres(data, command)
    if args.init:
        await provider.initialize()
    identities = LocalIdentities(
        {
            args.actor: {
                "profile": {"name": args.actor},
                "operations": [command.operation],
            }
        },
        max_sessions=1,
        ttl_seconds=60.0,
    )
    actor = identities.resolve(identities.login(args.actor))
    if actor is None:
        raise ValueError("local fixture identity unavailable")
    observations = LocalObservations(data, artifact.id, timeout_ms=30_000)
    host = create_host(
        HostConfig(artifact, (Operation(command.operation, True),), 1, 30.0),
        HostServices(identities, observations, provider, "owned"),
    )
    try:
        async with host:
            if not await host.admit(artifact):
                raise ValueError("prepared application admission refused")
            outcome = await host.invoke(
                OperationCall(
                    command.operation,
                    cast(dict[str, object], values),
                    actor,
                    args.key,
                    args.phase,
                )
            )
    finally:
        await observations.aclose()
    print(json.dumps(asdict(outcome), ensure_ascii=False))
    return 0 if outcome.status == "succeeded" else 1
