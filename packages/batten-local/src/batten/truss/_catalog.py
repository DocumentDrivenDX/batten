"""The UMF document Truss accepts for a declared graph."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from batten.graph import (
    GraphSpec,
)

MODULE = "g"
SCALARS = {"string": "string", "integer": "integer", "boolean": "boolean"}


def _record(identifier: str, properties: Mapping[str, str]) -> list[dict[str, Any]]:
    def field(name: str, scalar: str, required: bool) -> dict[str, Any]:
        return {
            "id": f"{identifier}-{name}",
            "name": name,
            "kind": "field",
            "scalarType": scalar,
            "nullability": "required" if required else "absent-allowed",
            "cardinality": "one",
            "extensions": {},
        }

    names = ["id", *properties]
    return [
        {
            "id": identifier,
            "name": identifier,
            "kind": "record",
            "members": [
                {"module": MODULE, "element": f"{identifier}-{n}"} for n in names
            ],
            "keys": [
                {
                    "id": f"{identifier}-primary",
                    "name": "primary",
                    "primary": True,
                    "fields": [{"module": MODULE, "element": f"{identifier}-id"}],
                }
            ],
            "extensions": {},
        },
        field("id", "string", True),
        *(field(n, SCALARS[s], False) for n, s in properties.items()),
    ]


def node_record(kind: str) -> str:
    return f"n-{kind}"


def edge_record(kind: str) -> str:
    return f"e-{kind}"


def catalog_document(spec: GraphSpec) -> dict[str, Any]:
    """The UMF document for a declared graph. Properties must be declared: Truss refuses a
    field its catalog does not have."""
    if spec.properties is None:
        raise ValueError("the Truss graph provider needs `properties` declared")
    if not spec.node_types:
        raise ValueError("the Truss graph provider needs at least one node type")
    nodes, edges = sorted(spec.node_types), sorted(spec.edge_types)
    elements: list[dict[str, Any]] = []
    for kind in nodes:
        elements += _record(node_record(kind), spec.properties.get(kind, {}))
    relationships: list[dict[str, Any]] = []
    for kind in edges:
        elements += _record(edge_record(kind), spec.properties.get(kind, {}))
        relationships.append({
            "id": kind,
            "name": kind,
            "source": [{"module": MODULE, "element": node_record(n)} for n in nodes],
            "target": [
                {
                    "module": MODULE,
                    "element": node_record(n),
                    "key": f"{node_record(n)}-primary",
                }
                for n in nodes
            ],
            "sourceMultiplicity": {"min": 0, "max": "*"},
            "targetMultiplicity": {"min": 0, "max": "*"},
            "targetLifecycle": "independent",
            "directed": True,
            "associationRecord": {"module": MODULE, "element": edge_record(kind)},
        })
    return {
        "umf": "0.10.0",
        "id": spec.graph,
        "vocabularies": {},
        "extensions": {},
        "modules": [
            {
                "id": MODULE,
                "namespace": MODULE,
                "extensions": {},
                "elements": elements,
                "relationships": relationships,
            }
        ],
    }
