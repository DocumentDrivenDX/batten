"""What the Truss graph provider adds to the contract: typed endpoints, the catalog it
builds from the declaration, and the revision numbering it derives from Truss."""

import pytest
from batten.capabilities import GraphBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.graph import PutEdge, PutNode, graph, parse_graph
from batten.truss.graph import FEED_PREFIX, catalog_document
from test_graph import GRAPH, SEED, Capture, Gate, must

SPEC = parse_graph(GRAPH)


def context(store):
    caps = HostCapabilities(
        Gate(), Capture(), {"graph_data": GRAPH}, graph=GraphBindingConfig(store)
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope)


def test_the_catalog_has_a_record_per_node_type_and_an_association_per_edge_type():
    (module,) = catalog_document(SPEC)["modules"]
    records = {e["id"] for e in module["elements"] if e["kind"] == "record"}
    assert records == {"n-person", "n-task", "e-assigned"}
    (relationship,) = module["relationships"]
    assert relationship["id"] == "assigned"
    assert [s["element"] for s in relationship["source"]] == ["n-person", "n-task"]
    assert relationship["associationRecord"]["element"] == "e-assigned"
    fields = {e["name"] for e in module["elements"] if e["kind"] == "field"}
    assert {"id", "name", "title", "points", "since"} <= fields


def test_properties_must_be_declared_for_this_provider():
    with pytest.raises(ValueError, match="properties"):
        catalog_document(parse_graph({"graph": "g", "node_types": ["a"]}))
    with pytest.raises(ValueError, match="node type"):
        catalog_document(parse_graph({"graph": "g", "properties": {}}))


@pytest.mark.integration
async def test_history_and_feed_carry_types_and_endpoints(truss):
    g = graph(context(truss(SPEC)))
    receipt = await g.apply(SEED, receipt_key="seed")
    (edge,) = await g.history("edge:e1")
    assert (edge.type, edge.source, edge.target) == ("assigned", "t1", "sam")
    assert (await g.history("node:sam"))[0].type == "person"
    changes = {r.entity: r for r in await g.feed(0, 10)}
    assert set(changes) == {"node:sam", "node:t1", "edge:e1"}
    assert (changes["edge:e1"].source, changes["edge:e1"].target) == ("t1", "sam")
    assert changes["node:t1"].type == "task" and changes["node:t1"].source is None
    # A receipt's revision is the feed position just after its commit, so a feed resumed
    # from it starts after that commit and a feed read from the start reports it.
    assert {r.revision for r in changes.values()} == {receipt.revision}
    assert await g.feed(receipt.revision) == []


@pytest.mark.integration
async def test_an_unchanged_put_does_not_bump_the_version(truss):
    g = graph(context(truss(SPEC)))
    await g.apply(SEED, receipt_key="seed")
    again = await g.apply([PutNode("sam", "person", {"name": "Sam"})], receipt_key="b")
    assert must(await g.get_node("sam")).version == 1 and again.changes == 1
    await g.apply(
        [PutEdge("e1", "assigned", "t1", "sam", {"since": "mon"})], receipt_key="c"
    )
    assert must(await g.get_edge("e1")).version == 1


def test_the_feed_position_format_is_the_one_this_provider_builds():
    assert FEED_PREFIX == "truss-graph-feed/0.1:"
