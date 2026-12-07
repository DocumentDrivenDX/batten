"""Explicit D1 artifact admission for the existing Lintel prepared API."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from batten.contracts import connection_routes_digest
from batten.lintel._config import ExposureConfig, ExposureOperation
from batten.lintel._record_root import D1ExposureRecordRoot
from batten.runtime import Host

from lintel.ports import ElementRef, OperationRef

if TYPE_CHECKING:
    from batten.d1 import D1Artifact

    from lintel.projection import AdmittedPreparedApi, PreparedConnection


@dataclass(frozen=True, slots=True)
class D1Admission:
    prepared_api: AdmittedPreparedApi
    host_operation_by_lookup: Mapping[OperationRef, str]
    max_connections: int
    prepared_by_name: Mapping[str, PreparedConnection]
    max_page: int
    cursor_bytes: int
    response_bytes: int
    selected_capabilities: Mapping[str, str]


def d1_selected_capabilities(
    config: ExposureConfig,
    artifact: D1Artifact,
    prepared_api: AdmittedPreparedApi,
    *,
    include_joined: bool | None = None,
) -> Mapping[str, str]:
    """Build pins before Host construction for this exact D1 and Prepared API."""
    from lintel.projection import AdmittedPreparedApi

    if (
        type(prepared_api) is not AdmittedPreparedApi
        or prepared_api.version
        not in {"lintel.prepared-api/2", "lintel.prepared-api/3"}
        or config.application.id != prepared_api.application
        or config.api_digest != prepared_api.api_digest
        or config.source_digest != artifact.source_digest
        or config.application.digest != artifact.source_digest
        or dict(config.capabilities) != dict(prepared_api.capabilities)
        or dict(prepared_api.capabilities).get("binding.profile") != "d1/1"
        or artifact.source_digest
        not in {digest for _source, digest in prepared_api.source_digests}
    ):
        raise ValueError("D1 selected capability source pins differ")
    selected = dict(prepared_api.capabilities)
    selected.update({
        "source.digest": artifact.source_digest,
        "artifact.digest": artifact.digest,
        "binding.digest": artifact.digest,
        "read.profile": "umf.d1-read/1",
    })
    if include_joined is None:
        include_joined = bool(artifact.joins)
    if include_joined:
        selected["read.joined"] = "statement-1"
    connections = tuple(getattr(prepared_api, "generated_connections", ()))
    if connections:
        selected["connection.forward"] = "edge-cursor-1"
        roots = {root.ref: root for root in config.record_roots}
        pins = sorted(
            (
                roots[item.lookup].host_operation,
                item.lookup.module,
                item.lookup.id,
                item.profile_digest,
            )
            for item in connections
            if item.lookup in roots
        )
        if len(pins) != len(connections):
            raise ValueError("D1 connection roots differ")
        selected["connection.routes.digest"] = connection_routes_digest(
            config.application.id,
            config.application.digest,
            config.api_digest,
            artifact.digest,
            tuple(pins),
        )
    return MappingProxyType(selected)


def prepare_d1_admission(
    host: Host,
    config: ExposureConfig,
    artifact: D1Artifact,
    prepared_api: AdmittedPreparedApi,
) -> tuple[Mapping[OperationRef, ExposureOperation], D1Admission]:
    """Verify the Prepared API projection against D1 artifact source and schema."""
    if config.application != host.config.artifact:
        raise ValueError("D1 application differs from Host")
    _check_prepared_api(config, artifact, prepared_api)
    operations = _d1_operations(host, config, artifact, prepared_api)
    expected = d1_selected_capabilities(config, artifact, prepared_api)
    if dict(host.config.selected_capabilities) != dict(expected):
        raise ValueError("D1 selected Host pins differ")
    limits = _mapping(prepared_api.host_profile.get("limits"))
    prepared_by_name, operation_by_lookup = _d1_connections(
        config, artifact, prepared_api, operations
    )
    return MappingProxyType(operations), D1Admission(
        prepared_api,
        MappingProxyType(operation_by_lookup),
        min(
            _positive(limits.get("maxAliases")),
            _positive(limits.get("maxFieldOccurrences")),
        ),
        MappingProxyType(prepared_by_name),
        _positive(limits.get("maxPage")),
        _positive(limits.get("cursorBytes")),
        _positive(limits.get("responseBytes")),
        expected,
    )


def _check_prepared_api(
    config: ExposureConfig, artifact: D1Artifact, prepared_api: AdmittedPreparedApi
) -> None:
    from lintel.projection import AdmittedPreparedApi

    if (
        type(prepared_api) is not AdmittedPreparedApi
        or prepared_api.version
        not in {"lintel.prepared-api/2", "lintel.prepared-api/3"}
        or config.source_digest != artifact.source_digest
        or config.application.id != prepared_api.application
        or config.api_digest != prepared_api.api_digest
        or artifact.source_digest
        not in {digest for _, digest in prepared_api.source_digests}
        or config.capabilities.get("read.consistency") != "request-snapshot-1"
        or config.capabilities.get("binding.profile") != "d1/1"
        or (
            prepared_api.generated_connections
            and prepared_api.version != "lintel.prepared-api/3"
        )
        or any(
            connection.read_profile != "umf.d1-read/1"
            for connection in prepared_api.generated_connections
        )
    ):
        raise ValueError("D1 prepared API pins differ")


def _d1_operations(
    host: Host,
    config: ExposureConfig,
    artifact: D1Artifact,
    prepared_api: AdmittedPreparedApi,
) -> dict[OperationRef, ExposureOperation]:
    records = {
        (item.source.module, item.source.element): item for item in prepared_api.records
    }
    roots = {root.lookup: root for root in prepared_api.generated_roots}
    connection_refs = {item.lookup for item in prepared_api.generated_connections}
    if set(roots) != {root.ref for root in config.record_roots}:
        raise ValueError("D1 exposed Records differ from Prepared API roots")
    operations: dict[OperationRef, ExposureOperation] = {}
    seen: set[str] = set()
    for exposed in config.record_roots:
        if type(exposed) is not D1ExposureRecordRoot:
            raise ValueError("D1 admission requires D1-specific Record roots")
        table = artifact.tables.get(exposed.ref.id)
        record = records.get((exposed.ref.module, exposed.ref.id))
        operation = host.operations.get(exposed.host_operation)
        if (
            record is None
            or table is None
            or not _root_matches(
                exposed,
                artifact,
                table,
                record,
                roots.get(exposed.ref),
                operation,
                seen,
                exposed.ref in connection_refs,
            )
        ):
            raise ValueError("D1 Record root differs from admitted API")
        _check_fields(exposed, artifact, table, record)
        operations[exposed.ref] = ExposureOperation(
            exposed.ref,
            exposed.host_operation,
            ("get_many", "connection"),
            ElementRef(exposed.ref.module, exposed.ref.id),
            record.key_id,
            exposed.fields,
            exposed.key_wrappers,
            exposed.field_wrappers,
            nullable_fields=exposed.nullable_fields,
        )
        seen.add(exposed.host_operation)
    return operations


def _d1_connections(config, artifact, prepared_api, operations):
    from lintel.projection import PreparedConnection, allowed_field_profile_to_dict

    connections = prepared_api.generated_connections
    if not connections:
        return {}, {}
    roots = {root.ref: root for root in config.record_roots}
    by_name = {}
    by_lookup = {}
    for connection in connections:
        if type(connection) is not PreparedConnection:
            raise ValueError("D1 prepared connection metadata type differs")
        root = roots.get(connection.lookup)
        table = artifact.tables.get(connection.lookup.id)
        exposure = operations.get(connection.lookup)
        if (
            root is None
            or table is None
            or exposure is None
            or connection.lookup.module != artifact.module
            or connection.name in by_name
            or connection.lookup in by_lookup
            or connection.primary_key_field != ElementRef(artifact.module, table.key)
            or not set(connection.field_refs).issubset(root.fields)
            or not set(connection.field_refs).issubset(
                ElementRef(artifact.module, field) for field in table.fields
            )
        ):
            raise ValueError("D1 prepared connection does not join an exposed table")
        profile = allowed_field_profile_to_dict(connection)
        fields = profile.get("fields")
        if type(fields) is not list:
            raise ValueError("D1 prepared connection Field profile is unavailable")
        profile_fields = {}
        for value in fields:
            item = _mapping(value)
            source = _mapping(item.get("sourceField"))
            reference = ElementRef(
                cast(str, source.get("module")), cast(str, source.get("element"))
            )
            if reference in profile_fields:
                raise ValueError("D1 prepared connection Fields are duplicated")
            profile_fields[reference] = _mapping(item.get("output"))
        expected_refs = set(connection.field_refs) | {connection.primary_key_field}
        carriers = {"string": "string", "boolean": "boolean", "decimal2": "decimal"}
        if set(profile_fields) != expected_refs or any(
            field.element not in table.fields
            or profile_fields[field].get("carrier")
            != carriers[table.fields[field.element]]
            or profile_fields[field].get("nullable") is not False
            for field in expected_refs
        ):
            raise ValueError("D1 prepared connection profile differs from table schema")
        by_name[connection.name] = connection
        by_lookup[connection.lookup] = root.host_operation
    return by_name, by_lookup


def _root_matches(
    exposed,
    artifact,
    table,
    record,
    generated_root,
    operation,
    seen: set[str],
    has_connection: bool,
) -> bool:
    return bool(
        exposed.ref.kind == "record"
        and exposed.ref.module == artifact.module
        and table is not None
        and record is not None
        and operation is not None
        and exposed.host_operation not in seen
        and not operation.mutation
        and "get_many" in operation.selection_kinds
        and (not has_connection or "connection" in operation.selection_kinds)
        and exposed.source_digest == artifact.source_digest
        and exposed.artifact_digest == artifact.digest
        and exposed.binding_digest == artifact.digest
        and exposed.primary_key_id == record.key_id
        and generated_root is not None
        and generated_root.source_digest == artifact.source_digest
        and generated_root.artifact_digest == artifact.digest
        and generated_root.binding_digest == artifact.digest
        and generated_root.primary_key_id == record.key_id
        and record.key_fields == (ElementRef(artifact.module, table.key),)
        and exposed.key_wrappers == ("string",)
    )


def _check_fields(exposed, artifact, table, record) -> None:
    prepared_fields = {field.source: field for field in record.fields}
    wrappers = dict(exposed.field_wrappers)
    valid_refs = {ElementRef(artifact.module, field) for field in table.fields}
    if (
        len(wrappers) != len(exposed.field_wrappers)
        or set(wrappers) != set(exposed.fields)
        or not set(exposed.fields).issubset(prepared_fields)
        or not set(exposed.fields).issubset(valid_refs)
    ):
        raise ValueError("D1 exposed Fields differ from prepared API")
    carriers = {
        "string": ("string", "string"),
        "boolean": ("boolean", "boolean"),
        "decimal2": ("decimal", "decimalToken"),
    }
    for field in exposed.fields:
        prepared = prepared_fields[field]
        scalar, wrapper = carriers[table.fields[field.element]]
        if prepared.scalar != scalar or prepared.nullable or wrappers[field] != wrapper:
            raise ValueError("D1 Field carrier differs from prepared API")


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("D1 Prepared API limits are unavailable")
    return cast(Mapping[str, object], value)


def _positive(value: object) -> int:
    if (
        type(value) is str
        and value.isascii()
        and value.isdecimal()
        and not value.startswith("0")
    ):
        value = int(value)
    if type(value) is not int or value < 1:
        raise ValueError("D1 Prepared API limit differs")
    return value


def _is_digest(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


__all__ = ["D1Admission", "d1_selected_capabilities", "prepare_d1_admission"]
