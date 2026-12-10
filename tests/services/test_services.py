import copy
import hashlib
from pathlib import Path

import pytest
from batten.capabilities import HostCapabilities, ServicesBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.postgres.services import PostgresBindingStore
from batten.services import (
    Binder,
    Limits,
    Operator,
    ServicesError,
    parse_catalog,
    resolve,
    services,
    startup_order,
    verify_artifacts,
)
from batten.services.sqlite import SqliteBindingStore

BYTES = {
    name: name.encode()
    for name in ("app-a", "app-b", "app-c", "face", "desc-1", "desc-2")
}


def sha(name):
    return hashlib.sha256(BYTES[name]).hexdigest()


QUALIFIED = {
    "table": frozenset({("table.read", "1")}),
    "api": frozenset({("api.call", "1")}),
}
OPS = Operator("ops", True)


def catalog_dict():
    return {
        "applications": [
            {
                "id": "queue@1",
                "applicationId": "review-queue",
                "artifactId": "app-a",
                "artifactSha256": sha("app-a"),
            },
            {
                "id": "owner@1",
                "applicationId": "customer-owner",
                "artifactId": "app-b",
                "artifactSha256": sha("app-b"),
            },
        ],
        "interfaces": [
            {
                "id": "lookup@1",
                "interfaceId": "customer-lookup",
                "version": "1",
                "contractArtifactId": "face",
                "contractSha256": sha("face"),
                "module": "m",
                "element": "Lookup",
            },
        ],
        "exports": [
            {
                "id": "export@1",
                "exportId": "lookup",
                "applicationRevision": "owner@1",
                "interfaceRevision": "lookup@1",
                "transport": "table",
                "profileId": "table.read",
                "profileVersion": "1",
                "descriptorArtifactId": "desc-1",
                "descriptorSha256": sha("desc-1"),
            },
        ],
        "requirements": [
            {
                "id": "need@1",
                "requirementId": "customers",
                "applicationRevision": "queue@1",
                "interfaceRevision": "lookup@1",
                "required": True,
            },
            {
                "id": "extra@1",
                "requirementId": "extras",
                "applicationRevision": "queue@1",
                "interfaceRevision": "lookup@1",
                "required": False,
                "selectedExport": "export@1",
            },
        ],
    }


def code(call, *args, **kwargs):
    with pytest.raises(ServicesError) as caught:
        call(*args, **kwargs)
    return caught.value.code


def test_parsing_refuses_malformed_and_conflicting_records():
    base = catalog_dict()
    assert len(parse_catalog(base).exports) == 1
    assert (
        parse_catalog({}).digest
        and parse_catalog(base).digest != parse_catalog({}).digest
    )
    cases = [
        ("declaration_invalid", lambda d: d["exports"][0].pop("transport")),
        (
            "semantics_unchecked",
            lambda d: d["exports"][0].update(transport="carrier-pigeon"),
        ),
        (
            "artifact_invalid",
            lambda d: d["applications"][0].update(artifactSha256="xyz"),
        ),
        (
            "artifact_invalid",
            lambda d: d["interfaces"].append({**d["interfaces"][0], "version": "2"}),
        ),
        ("declaration_invalid", lambda d: d["requirements"][0].update(required="yes")),
        ("declaration_invalid", lambda d: d.update(exports="no")),
    ]
    for expected, edit in cases:
        data = copy.deepcopy(base)
        edit(data)
        assert code(parse_catalog, data) == expected, expected
    assert code(parse_catalog, "x") == "declaration_invalid"
    assert code(parse_catalog, base, Limits(records=3)) == "limit_exceeded"
    twin = copy.deepcopy(base)
    twin["exports"].append(copy.deepcopy(twin["exports"][0]))
    assert (
        len(parse_catalog(twin).exports) == 1
    )  # an identical repeat is not a conflict


def test_artifact_bytes_must_match():
    catalog = parse_catalog(catalog_dict())
    verify_artifacts(catalog, BYTES)
    assert (
        code(verify_artifacts, catalog, {**BYTES, "face": b"changed"})
        == "artifact_invalid"
    )
    assert (
        code(
            verify_artifacts, catalog, {k: v for k, v in BYTES.items() if k != "app-a"}
        )
        == "artifact_invalid"
    )


def test_resolution_is_exact_never_first_or_newest():
    data = catalog_dict()
    one = resolve(parse_catalog(data), "need@1", QUALIFIED, "prod")
    assert (
        one.export is not None
        and one.export.id == "export@1"
        and one.evidence["deployment"] == "prod"
    )
    assert (
        one.evidence_sha256
        == resolve(parse_catalog(data), "need@1", QUALIFIED, "prod").evidence_sha256
    )
    assert (
        resolve(parse_catalog(data), "need@1", QUALIFIED, "other").evidence_sha256
        != one.evidence_sha256
    )
    # hidden is the same as absent
    assert (
        code(resolve, parse_catalog(data), "need@1", QUALIFIED, "prod", lambda e: False)
        == "service_unavailable"
    )
    assert (
        code(resolve, parse_catalog(data), "ghost", QUALIFIED, "prod")
        == "service_unavailable"
    )
    optional = copy.deepcopy(data)
    optional["requirements"][1].pop("selectedExport")
    hidden = resolve(
        parse_catalog(optional), "extra@1", QUALIFIED, "prod", lambda e: False
    )
    assert hidden.export is None  # optional and absent: inactive
    two = copy.deepcopy(data)
    two["exports"].append({
        **two["exports"][0],
        "id": "export@2",
        "exportId": "lookup2",
        "descriptorArtifactId": "desc-2",
        "descriptorSha256": sha("desc-2"),
    })
    assert (
        code(resolve, parse_catalog(two), "need@1", QUALIFIED, "prod")
        == "service_ambiguous"
    )
    picked = copy.deepcopy(two)
    picked["requirements"][0]["selectedExport"] = "export@2"
    chosen = resolve(parse_catalog(picked), "need@1", QUALIFIED, "prod")
    assert chosen.export is not None and chosen.export.id == "export@2"
    unqualified = copy.deepcopy(data)
    unqualified["exports"][0]["profileVersion"] = "9"
    assert (
        code(resolve, parse_catalog(unqualified), "need@1", QUALIFIED, "prod")
        == "service_incompatible"
    )
    other = copy.deepcopy(data)
    other["interfaces"].append({
        **other["interfaces"][0],
        "id": "lookup@2",
        "version": "2",
    })
    other["requirements"][0]["selectedExport"] = "export@1"
    other["requirements"][0]["interfaceRevision"] = "lookup@2"
    assert (
        code(resolve, parse_catalog(other), "need@1", QUALIFIED, "prod")
        == "service_incompatible"
    )
    dangling = copy.deepcopy(data)
    dangling["exports"][0]["applicationRevision"] = "nobody@1"
    assert (
        code(resolve, parse_catalog(dangling), "need@1", QUALIFIED, "prod")
        == "declaration_invalid"
    )


def test_required_cycles_are_refused_and_providers_start_first():
    data = catalog_dict()
    assert startup_order(parse_catalog(data), QUALIFIED, "prod") == (
        "owner@1",
        "queue@1",
    )
    cyc = copy.deepcopy(data)
    cyc["exports"].append({
        **cyc["exports"][0],
        "id": "export@q",
        "applicationRevision": "queue@1",
        "interfaceRevision": "lookup@q",
    })
    cyc["interfaces"].append({
        **cyc["interfaces"][0],
        "id": "lookup@q",
        "interfaceId": "queue-face",
    })
    cyc["requirements"].append({
        "id": "back@1",
        "requirementId": "back",
        "applicationRevision": "owner@1",
        "interfaceRevision": "lookup@q",
        "required": True,
    })
    assert (
        code(startup_order, parse_catalog(cyc), QUALIFIED, "prod") == "component_cycle"
    )


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status))


def scope(who="sam"):
    return ExecutionScope(ArtifactRef("a", "d"), Actor(who), "req-1", 10**9, "l")


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]
)
def make_store(request, tmp_path: Path):
    """A new handle on the same state each call, for either provider."""
    if request.param == "sqlite":
        return lambda: SqliteBindingStore(tmp_path / "b.db")
    family = request.getfixturevalue("store_family")
    return lambda: PostgresBindingStore(family.source, family.scope)


async def test_issue_activate_use_and_staleness(make_store):
    catalog = parse_catalog(catalog_dict())
    store = make_store()
    binder = Binder(catalog, QUALIFIED, store, "prod")
    with pytest.raises(ServicesError, match="denied"):
        await binder.issue("need@1", "res-1", Operator("mallory"))
    with pytest.raises(ServicesError, match="service_unavailable"):
        await binder.issue("need@1", "", OPS)
    binding = await binder.issue("need@1", "res-1", OPS)
    assert await binder.issue("need@1", "res-1", OPS) == binding  # idempotent revision
    admitted, granted, gate, capture = {"owner@1"}, {"sam"}, Gate(), Capture()
    config = ServicesBindingConfig(
        catalog,
        store,
        "prod",
        admitted.__contains__,
        lambda who, export: who in granted,
    )
    caps = HostCapabilities(
        gate, capture, {"service_binding": {"consumer": "queue@1"}}, services=config
    )
    client = services(caps.context(scope()))
    assert client.requirements() == ("customers", "extras")
    with pytest.raises(
        ServicesError, match="service_unavailable"
    ):  # issued, not active
        await client.use("customers")
    await binder.activate(binding, OPS)
    handle = await client.use("customers")
    assert handle is not None and (
        handle.transport,
        handle.profile,
        handle.resource,
    ) == ("table", ("table.read", "1"), "res-1")
    assert await client.use("extras") is None  # optional, unbound
    assert ("sam", "services:use:customers", "ok") in capture.frames
    with pytest.raises(ServicesError, match="service_unavailable"):
        await client.use("nope")
    granted.clear()  # revocation bites at the next call, binding cached or not
    with pytest.raises(ServicesError, match="denied"):
        await client.use("customers")
    assert capture.frames[-1][2] == "denied"
    granted.add("sam")
    await staleness(catalog, store, binder, client, gate, capture, admitted)


async def staleness(catalog, store, binder, client, gate, capture, admitted):
    binding = (await store.history("need@1"))[0]
    admitted.clear()  # provider no longer admitted
    with pytest.raises(ServicesError, match="binding_stale"):
        await client.use("customers")
    admitted.add("owner@1")
    changed = catalog_dict()
    changed["exports"][0]["descriptorSha256"] = sha("desc-2")
    moved = ServicesBindingConfig(
        parse_catalog(changed), store, "prod", admitted.__contains__, lambda w, e: True
    )
    stale = services(
        HostCapabilities(
            gate, capture, {"service_binding": {"consumer": "queue@1"}}, services=moved
        ).context(scope())
    )
    with pytest.raises(
        ServicesError, match="binding_stale"
    ):  # contract or descriptor changed
        await stale.use("customers")
    redeployed = ServicesBindingConfig(
        catalog, store, "other", admitted.__contains__, lambda w, e: True
    )
    again = services(
        HostCapabilities(
            gate,
            capture,
            {"service_binding": {"consumer": "queue@1"}},
            services=redeployed,
        ).context(scope())
    )
    with pytest.raises(ServicesError, match="binding_stale"):
        await again.use("customers")
    gate.live = False
    with pytest.raises(ServicesError, match="denied"):
        await client.use("customers")
    gate.live = True
    await binder.retire("need@1", OPS)
    with pytest.raises(ServicesError, match="service_unavailable"):
        await client.use("customers")
    assert [b.id for b in await store.history("need@1")] == [binding.id]


async def test_revisions_are_immutable_and_activation_checks_the_requirement(
    make_store,
):
    catalog = parse_catalog(catalog_dict())
    store = make_store()
    binder = Binder(catalog, QUALIFIED, store, "prod")
    binding = await binder.issue("need@1", "res-1", OPS)
    forged = type(binding)(**{**binding.__dict__, "resource_binding": "elsewhere"})
    with pytest.raises(ServicesError, match="artifact_invalid"):
        await store.issue(forged)
    with pytest.raises(ServicesError, match="binding_stale"):
        await store.activate("extra@1", binding.id, "ops")
    with pytest.raises(ServicesError, match="denied"):
        await binder.activate(binding, Operator("x"))


def test_admission(tmp_path: Path):
    gate, capture = Gate(), Capture()
    catalog = parse_catalog(catalog_dict())
    config = ServicesBindingConfig(
        catalog,
        SqliteBindingStore(tmp_path / "b.db"),
        "prod",
        lambda a: True,
        lambda w, e: True,
    )
    with pytest.raises(ServicesError, match="service_unavailable"):
        HostCapabilities(gate, capture, {"service_binding": {"consumer": "queue@1"}})
    with pytest.raises(ServicesError, match="declaration_invalid"):
        HostCapabilities(
            gate, capture, {"service_binding": {"consumer": "ghost@1"}}, services=config
        )
    with pytest.raises(ServicesError, match="declaration_invalid"):
        HostCapabilities(
            gate, capture, {"service_binding": {"consumer": ""}}, services=config
        )
    with pytest.raises(ServicesError, match="declaration_invalid"):
        HostCapabilities(gate, capture, {"service_binding": {"x": 1}}, services=config)
    with pytest.raises(ServicesError, match="service_unavailable"):
        services(HostCapabilities(gate, capture, {}).context(scope()))


async def test_the_binding_id_includes_the_resource(make_store):
    binder = Binder(parse_catalog(catalog_dict()), QUALIFIED, make_store(), "prod")
    one = await binder.issue("need@1", "res-1", OPS)
    two = await binder.issue("need@1", "res-2", OPS)
    assert one.id != two.id and one.requirement_revision == two.requirement_revision


async def test_history_keeps_revisions_in_issue_order_and_retire_is_idempotent(
    make_store,
):
    first = make_store()
    binder = Binder(parse_catalog(catalog_dict()), QUALIFIED, first, "prod")
    one = await binder.issue("need@1", "res-1", OPS)
    two = await binder.issue("need@1", "res-2", OPS)
    await binder.activate(one, OPS)
    await binder.activate(two, OPS)  # replaces
    assert (await make_store().active("need@1")) == two  # a second handle sees it
    await binder.retire("need@1", OPS)
    await binder.retire("need@1", OPS)
    assert await make_store().active("need@1") is None
    assert [b.id for b in await first.history("need@1")] == [one.id, two.id]


@pytest.mark.parametrize(
    ("field", "value", "refusal"),
    [
        ("resource_binding", "a\x00b", "declaration_invalid"),
        ("resource_binding", "x" * 513, "limit_exceeded"),
        ("export_revision", "", "declaration_invalid"),
        ("evidence_sha256", "G" * 64, "artifact_invalid"),
    ],
)
async def test_both_stores_refuse_what_one_cannot_hold(
    make_store, field, value, refusal
):
    binder = Binder(parse_catalog(catalog_dict()), QUALIFIED, make_store(), "prod")
    good = await binder.issue("need@1", "res-1", OPS)
    bad = type(good)(**{**good.__dict__, "id": "other", field: value})
    with pytest.raises(ServicesError, match=refusal):
        await make_store().issue(bad)


async def test_long_and_non_ascii_text_round_trips(make_store):
    store = make_store()
    binder = Binder(parse_catalog(catalog_dict()), QUALIFIED, store, "prod")
    binding = await binder.issue("need@1", "r\u00e9s-\U0001f600" + "y" * 400, OPS)
    await binder.activate(binding, OPS)
    assert await make_store().active("need@1") == binding


async def test_an_unreadable_sqlite_store_is_store_unavailable(tmp_path: Path):
    missing = SqliteBindingStore(tmp_path / "no" / "such" / "b.db", timeout=0.05)
    with pytest.raises(ServicesError) as caught:
        await missing.active("need@1")
    assert str(caught.value) == "store_unavailable"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    garbage = tmp_path / "bad.db"
    garbage.write_bytes(b"not a database" * 100)
    with pytest.raises(ServicesError, match="store_unavailable"):
        await SqliteBindingStore(garbage).history("need@1")
