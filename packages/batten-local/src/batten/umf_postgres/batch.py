"""The application's batch identity, limited to the table commands it declares.

UMF keeps two registries of subject to native role, one for people and one for batches, and
leaves both for the host to fill. The batch registry holds one entry here, and only when the
application declares batch commands."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from batten.tables.batch import BatchDeclaration

from . import NativeBinding, table_request

SUBJECT = "application"


class UmfBatchTables:
    """`BatchTablePort`: the declared commands, as the batch role. It checks no caller, live
    call or grant, so only host composition may hold it (`BatchTablesBindingConfig`), never an
    application's execution. The tables bind it when they open and unbind it when they close."""

    def __init__(self, declared: BatchDeclaration | None):
        self._declared = declared
        self._native: NativeBinding | None = None
        self._operations = declared.operations if declared else frozenset[str]()

    def bind(self, native: NativeBinding | None) -> None:
        self._native = native

    @property
    def operations(self) -> frozenset[str]:
        return self._operations

    @property
    def writes(self) -> frozenset[str]:
        """What a person may never run. A declared read stays theirs, under their own rows."""
        return self._declared.writes if self._declared else frozenset()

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
        native = self._native
        if native is None:
            raise RuntimeError("tables are not open")
        from umf_access.unified import SessionIdentity

        request = table_request(
            native, operation, inputs, key=key, mutation=mutation, cursor=cursor
        )
        return await native.for_identity(SessionIdentity("batch", SUBJECT)).execute(
            request
        )


__all__ = ["UmfBatchTables"]
