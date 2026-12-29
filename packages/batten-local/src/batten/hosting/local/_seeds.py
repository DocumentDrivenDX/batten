from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _kind_field(model: dict[str, Any], table: str) -> tuple[str, str] | None:
    for module in model.get("modules", []):
        tables = module.get("extensions", {}).get("umf.tables", {}).get("tables", [])
        for found in tables:
            if found.get("name") != table:
                continue
            for column in found.get("columns", []):
                if column.get("name") == "subject_kind":
                    field = column["field"]
                    return field["module"], field["element"]
    return None


def refuse_person_seeds(model: Path, table: str) -> None:
    """A seed set is installed before any person id is minted, so it cannot name one (SD-042)."""
    document = json.loads(model.read_text())
    kind = _kind_field(document, table)
    if kind is None:
        return
    for module in document.get("modules", []):
        seeds = module.get("extensions", {}).get("umf.tables", {}).get("seedSets", [])
        for seed in seeds:
            for row in seed.get("rows", []):
                if row.get("table") != table:
                    continue
                for value in row.get("values", []):
                    field = value.get("field", {})
                    if (
                        field.get("module"),
                        field.get("element"),
                    ) == kind and value.get("value") == {"string": "person"}:
                        raise ValueError(
                            f"seed set {seed.get('id')} holds a person row of {table}; "
                            "write person grants after the host opens (SD-042)"
                        )
