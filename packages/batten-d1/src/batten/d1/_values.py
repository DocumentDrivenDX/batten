"""D1 row, cursor, and fixed joined-call normalization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import cast

from batten.contracts import SelectedKey, SelectedRequestError

from ._artifact import D1Artifact, D1Table

_MAX_PAGE = 100


def _validate_fields(
    fields: tuple[tuple[str, str], ...], table: D1Table, module: str
) -> None:
    if (
        type(fields) is not tuple
        or len(fields) > 8
        or any(
            type(field) is not tuple
            or len(field) != 2
            or field[0] != module
            or field[1] not in table.fields
            for field in fields
        )
    ):
        raise SelectedRequestError("invalid", "unsupported")
    if len(set(fields)) != len(fields):
        raise SelectedRequestError("invalid", "unsupported")


def _key_string(key: SelectedKey, record: str, module: str, key_id: str) -> str:
    if key.record != (module, record) or key.key_id != key_id:
        raise SelectedRequestError("invalid", "unsupported")
    if len(key.components) != 1:
        raise SelectedRequestError("invalid", "unsupported")
    component = key.components[0]
    value = component.get("string") if set(component) == {"string"} else None
    if type(value) is not str or not value or "\x00" in value:
        raise SelectedRequestError("invalid", "unsupported")
    return value


def batch_rows(result: object) -> list[Mapping[str, object]]:
    value: object = result
    if isinstance(value, Mapping):
        value = value.get("results")
    elif isinstance(value, (list, tuple)):
        value = result
    else:
        value = getattr(value, "results", None)
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(row, Mapping) for row in value
    ):
        raise SelectedRequestError("unavailable", "native_refused")
    return [cast(Mapping[str, object], row) for row in value]


def _first_row(result: object) -> Mapping[str, object] | None:
    rows = batch_rows(result)
    return rows[0] if rows else None


def _write_cursor(
    key: str, secret: bytes, artifact: D1Artifact, record: str, owner: str
) -> str:
    payload = json.dumps(
        [artifact.digest, artifact.module, record, owner, key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.new(secret, payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload + signature).rstrip(b"=").decode("ascii")


def _read_cursor(
    cursor: str | None, secret: bytes, artifact: D1Artifact, record: str, owner: str
) -> str | None:
    if cursor is None:
        return None
    if type(cursor) is not str or len(cursor) > 4096:
        raise SelectedRequestError("invalid", "invalid_cursor")
    try:
        encoded = cursor.encode("ascii")
        decoded = base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4))
        payload, signature = decoded[:-32], decoded[-32:]
        expected = hmac.new(secret, payload, hashlib.sha256).digest()
        value = json.loads(payload)
    except (ValueError, UnicodeError):
        raise SelectedRequestError("invalid", "invalid_cursor") from None
    if (
        len(signature) != 32
        or not hmac.compare_digest(signature, expected)
        or type(value) is not list
        or len(value) != 5
        or value[:4] != [artifact.digest, artifact.module, record, owner]
        or type(value[4]) is not str
        or not value[4]
    ):
        raise SelectedRequestError("invalid", "invalid_cursor")
    return cast(str, value[4])


def _joined_call(
    value: object, artifact: D1Artifact, route_name: str
) -> tuple[int, tuple[tuple[str, str, str], ...]]:
    route = artifact.joins[route_name]
    if not _joined_header(value, artifact, route.root, route_name):
        raise SelectedRequestError("invalid", "unsupported")
    call = cast(Mapping[str, object], value)
    chosen = _joined_selection(call["selection"], artifact, route.root, route.target)
    limit = call["limit"]
    if limit is None:
        limit = _MAX_PAGE
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE:
        raise SelectedRequestError("invalid", "unsupported")
    return limit, chosen


def _joined_header(
    value: object, artifact: D1Artifact, root_name: str, route_name: str
) -> bool:
    return bool(
        isinstance(value, Mapping)
        and set(value)
        == {
            "version",
            "root",
            "join",
            "selection",
            "where",
            "orders",
            "limit",
            "terminal",
        }
        and value["version"] == "umf.generated-read-call/3"
        and isinstance(value["root"], Mapping)
        and set(value["root"]) == {"module", "record"}
        and value["root"].get("module") == artifact.module
        and value["root"].get("record") == root_name
        and isinstance(value["join"], Mapping)
        and set(value["join"]) == {"module", "relationship"}
        and value["join"].get("module") == artifact.module
        and value["join"].get("relationship") == route_name
        and value["where"] is None
        and value["orders"] == []
        and value["terminal"] == "all"
    )


def _joined_selection(
    selection: object, artifact: D1Artifact, root: str, target: str
) -> tuple[tuple[str, str, str], ...]:
    allowed = {
        (record, artifact.module + "/" + field): field
        for record in (root, target)
        for field in artifact.tables[record].fields
    }
    if selection is not None:
        if type(selection) is not list or len(selection) > 8:
            raise SelectedRequestError("invalid", "unsupported")
        chosen: list[tuple[str, str, str]] = []
        for item in selection:
            if (
                not isinstance(item, Mapping)
                or set(item) != {"owner", "fieldId"}
                or not isinstance(item["owner"], Mapping)
                or set(item["owner"]) != {"module", "record"}
                or item["owner"].get("module") != artifact.module
                or (item["owner"].get("record"), item.get("fieldId")) not in allowed
            ):
                raise SelectedRequestError("invalid", "unsupported")
            record = cast(str, item["owner"]["record"])
            qualified = cast(str, item["fieldId"])
            chosen.append((record, qualified, allowed[(record, qualified)]))
        if len({(record, field) for record, field, _element in chosen}) != len(chosen):
            raise SelectedRequestError("invalid", "unsupported")
    else:
        chosen = [
            (record, artifact.module + "/" + field, field)
            for record in (root, target)
            for field in artifact.tables[record].fields
        ]
    return tuple(chosen)


def _node(
    row: Mapping[str, object],
    record: str,
    table: D1Table,
    key: SelectedKey,
    fields: tuple[tuple[str, str], ...],
) -> Mapping[str, object]:
    if set(row) != set(table.fields):
        raise SelectedRequestError("unavailable", "native_refused")
    chosen = fields
    values = []
    for module, field in chosen:
        field_id = field
        if field_id not in table.fields or module not in {"", key.record[0]}:
            raise SelectedRequestError("invalid", "unsupported")
        values.append({
            "field": [key.record[0], field],
            "value": _scalar(row[field_id], table.fields[field_id]),
        })
    return {
        "key": {
            "record": [key.record[0], record],
            "keyId": key.key_id,
            "components": [dict(component) for component in key.components],
        },
        "fields": values,
    }


def _scalar(value: object, carrier: str) -> Mapping[str, object]:
    if carrier == "string" and type(value) is str:
        return {"string": value}
    if carrier == "boolean" and type(value) in {bool, int} and value in {0, 1}:
        return {"boolean": bool(value)}
    if carrier == "decimal2" and type(value) is int:
        amount = Decimal(value) / 100
        return {"decimalToken": format(amount, ".2f")}
    raise SelectedRequestError("unavailable", "native_refused")
