"""The application's batch identity, limited to the table commands it declares.

UMF keeps two registries of subject to native role, one for people and one for batches, and
leaves both for the host to fill. The batch registry holds one entry here, and only when the
application declares batch commands."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from batten.tables.batch import BatchDeclaration

SUBJECT = "application"


class UmfBatchTables:
    """`BatchTablePort` over the provider: the declared commands, as the batch role."""

    def __init__(
        self,
        send: Callable[..., Awaitable[Mapping[str, object]]],
        declared: BatchDeclaration | None,
    ):
        self._send, self._declared = send, declared
        self._operations = declared.operations if declared else frozenset[str]()

    @property
    def operations(self) -> frozenset[str]:
        return self._operations

    def registry(self, bundle: Mapping[str, Any]) -> dict[str, str]:
        """UMF's batch registry for the installed model; empty without a declaration.
        Refuses a command the model does not declare, or declares as the other kind."""
        if self._declared is None:
            return {}
        configuration = bundle["configuration"]
        module = next(
            m
            for m in json.loads(bundle["source"]["utf8"])["modules"]
            if m["id"] == configuration["module"]
        )
        commands = module["extensions"]["umf.tables"]["commands"]
        reads = {c["id"] for c in commands if c["body"]["kind"] in ("read", "query")}
        writes = {c["id"] for c in commands} - reads
        if not (self._declared.reads <= reads and self._declared.writes <= writes):
            raise ValueError(
                "the installed model does not declare these batch commands"
            )
        return {SUBJECT: configuration["batchRole"]}

    async def execute(
        self,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        mutation: bool,
        cursor: str | None = None,
    ) -> Mapping[str, object]:
        if operation not in self._operations:
            return {"error": {"code": "DENIED"}}
        return await self._send(
            "batch",
            SUBJECT,
            operation,
            inputs,
            key=key,
            mutation=mutation,
            cursor=cursor,
        )
