"""The application's batch identity, limited to the table commands it declares.

UMF keeps two registries of subject to native role, one for people and one for batches, and
leaves both for the host to fill. The batch registry holds one entry here, and only when the
application declares batch commands or entitlements."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from batten.contracts import add_attribute
from batten.tables.batch import BatchDeclaration

from . import NativeBinding, table_request
from .entitlement_rows import APPLICATION, batch_subjects


class UmfBatchTables:
    """`BatchTablePort`: the declared commands, as the batch role. It checks no caller, live
    call or grant, so only host composition may hold it (`BatchTablesBindingConfig`), never an
    application's execution. The tables bind it when they open and unbind it when they close."""

    def __init__(self, declared: BatchDeclaration | None):
        self._declared = declared
        self._native: NativeBinding | None = None
        self._identity: Any = None
        self._operations = declared.operations if declared else frozenset[str]()

    def bind(self, native: NativeBinding | None, identity: Any = None) -> None:
        """`identity` is the batch identity the host signs on a shared installation."""
        self._native, self._identity = native, identity

    @property
    def operations(self) -> frozenset[str]:
        return self._operations

    @property
    def writes(self) -> frozenset[str]:
        """What a person may never run. A declared read stays theirs, under their own rows."""
        return self._declared.writes if self._declared else frozenset()

    def registry(self, metadata: Mapping[str, Any], entitled: bool) -> dict[str, str]:
        """The installed application's one batch registry, for these commands and for
        entitlement rows (`entitled`); empty when it declares neither. Refuses a command the
        model does not declare, or declares as the other kind."""
        if self._declared is not None:
            self._check(self._declared, metadata["bundle"])
        return batch_subjects(metadata, entitled or self._declared is not None)

    @staticmethod
    def _check(declared: BatchDeclaration, bundle: Mapping[str, Any]) -> None:
        configuration = bundle["configuration"]
        module = next(
            m
            for m in json.loads(bundle["source"]["utf8"])["modules"]
            if m["id"] == configuration["module"]
        )
        commands = module["extensions"]["umf.tables"]["commands"]
        reads = {c["id"] for c in commands if c["body"]["kind"] in ("read", "query")}
        writes = {c["id"] for c in commands} - reads
        if not (declared.reads <= reads and declared.writes <= writes):
            raise ValueError(
                "the installed model does not declare these batch commands"
            )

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
        if self._identity is not None:
            add_attribute("subject", self._identity.subject)
        identity = self._identity or SessionIdentity("batch", APPLICATION)
        return await native.for_identity(identity).execute(request)


__all__ = ["UmfBatchTables"]
