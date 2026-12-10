"""What the Truss provider adds: the catalog it builds from the declaration, and Truss's own
refusals."""

from datetime import UTC, datetime

import pytest
from batten.graph import ABSENT, GraphError, PutEdge, PutNode, Ref, graph, parse_graph
from batten.truss.graph import catalog_document
from test_graph import GRAPH, build

SPEC = parse_graph(GRAPH)


def test_the_catalog_has_a_record_per_node_type_and_an_association_per_edge_type():
    (module,) = catalog_document(SPEC)["modules"]
    records = {e["id"] for e in module["elements"] if e["kind"] == "record"}
    assert records == {"n-person", "n-task", "e-assigned", "e-blocks"}
    by_id = {r["id"]: r for r in module["relationships"]}
    assigned = by_id["assigned"]
    assert [s["element"] for s in assigned["source"]] == ["n-task"]
    assert [t["element"] for t in assigned["target"]] == ["n-person"]
    assert assigned["associationRecord"]["element"] == "e-assigned"
    fields = {e["name"] for e in module["elements"] if e["kind"] == "field"}
    assert {"id", "name", "title", "points", "since"} <= fields


def test_a_graph_needs_a_node_type():
    with pytest.raises(ValueError, match="node type"):
        catalog_document(parse_graph({"graph": "g"}))


def test_a_refused_install_names_the_grant_that_refused_it():
    from batten.truss._provision import _refusal

    class InstallRefused:
        code = "third_party_grant"
        role_name = "some_role"
        object_class = "routine"
        phase = "pre_ownership"

    refusal = _refusal(InstallRefused())
    assert "third_party_grant" in refusal
    assert "role_name=some_role" in refusal
    assert "object_class=routine" in refusal and "phase=pre_ownership" in refusal


@pytest.mark.integration
async def test_truss_refuses_what_its_catalog_does_not_allow(truss):
    """The client checks declared types first; a store used directly meets Truss's own
    refusals, which map to the same errors."""
    ctx, _, _, store = build(truss)
    g = graph(ctx)
    await g.apply([PutNode("person", "sam", {}, ABSENT)], request_id="a")
    with pytest.raises(GraphError, match="precondition_failed"):
        await store.apply(
            [PutEdge("assigned", "e", Ref("person", "sam"), Ref("person", "sam"))],
            "b",
            "alex",
            datetime.now(UTC),
        )
