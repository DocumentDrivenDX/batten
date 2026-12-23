"""UmfTableProvider adapts the table port to the UMF access contract."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from batten.contracts import Actor, AuditFacts, audit_facts, audited
from batten.tables import TablePort
from batten.umf_postgres import AuthenticatedTransport, create_umf_provider
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.signing import person
from umf_access.unified import SessionIdentity
from umf_access.unified.signed_identity import IdentitySigner, IdentityStatement


class Transport:
    def __init__(self, sent: list[dict[str, object]]) -> None:
        self.sent = sent

    async def execute(self, request: dict[str, object]) -> dict[str, object]:
        self.sent.append(request)
        return {"ok": True}


class Binding:
    schema = "approval_app"
    module = "approval"

    def __init__(self) -> None:
        self.identities: list[object] = []
        self.sent: list[dict[str, object]] = []

    def for_identity(self, identity: object) -> AuthenticatedTransport:
        self.identities.append(identity)
        return Transport(self.sent)


class Authority:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.checked: list[tuple[str, str]] = []

    async def check(self, actor: Actor, operation: str) -> bool:
        self.checked.append((actor.subject, operation))
        return self.allowed


async def run(port: TablePort, **overrides: object) -> Mapping[str, object]:
    options: dict[str, object] = {"key": "k1", "phase": "invoke", "mutation": True}
    options.update(overrides)
    return await port.execute(
        Actor("alex"),
        "submit_request",
        {"summary": "x"},
        key=str(options["key"]),
        phase=str(options["phase"]),
        mutation=bool(options["mutation"]),
    )


async def test_prepare_builds_the_binding_once_and_close_drops_it() -> None:
    built: list[Binding] = []

    def factory() -> Binding:
        built.append(Binding())
        return built[-1]

    provider = create_umf_provider(factory, Authority(True))
    await provider.prepare()
    await provider.prepare()
    assert len(built) == 1
    await provider.aclose()
    with pytest.raises(RuntimeError, match="not prepared"):
        await run(provider)


async def test_execute_sends_the_original_access_request_as_the_person() -> None:
    binding, authority = Binding(), Authority(True)
    provider = create_umf_provider(lambda: binding, authority)
    await provider.prepare()
    assert await run(provider) == {"ok": True}
    assert authority.checked == [("alex", "tables.submit_request")]
    assert binding.identities == [SessionIdentity("person", "alex")]
    assert binding.sent == [
        {
            "contract": "umf.access/1",
            "schema": "approval_app",
            "kind": "table",
            "module": "approval",
            "operation": "submit_request",
            "call": {"kind": "single", "inputs": {"summary": "x"}},
            "phase": "invoke",
            "mutation": True,
            "idempotency_key": "k1",
        }
    ]


async def test_list_forwards_cursor_and_size() -> None:
    binding = Binding()
    provider = create_umf_provider(lambda: binding, Authority(True))
    await provider.prepare()
    await provider.execute(
        Actor("alex"),
        "list_requests",
        {},
        key=None,
        phase="invoke",
        mutation=False,
        cursor="50",
        size=50,
    )
    assert binding.sent[0]["call"] == {
        "kind": "single",
        "inputs": {},
        "cursor": "50",
        "size": 50,
    }


async def test_denied_actor_never_reaches_the_native_binding() -> None:
    binding = Binding()
    provider = create_umf_provider(lambda: binding, Authority(False))
    await provider.prepare()
    assert await run(provider) == {"error": {"code": "DENIED"}}
    assert binding.identities == [] and binding.sent == []


async def test_an_identified_call_runs_as_who_the_host_says_and_names_them() -> None:
    binding = Binding()
    signed = IdentityStatement("person", "workspace-user:7")
    provider = create_umf_provider(
        lambda: binding,
        Authority(True),
        identify=lambda actor: signed if actor.subject == "alex" else None,
    )
    await provider.prepare()
    with audited(AuditFacts()):
        assert await run(provider) == {"ok": True}
        facts = audit_facts()
        assert facts is not None and facts.attributes == {"subject": "workspace-user:7"}
    assert binding.identities == [signed]
    with audited(AuditFacts()):
        refused = await provider.execute(
            Actor("blair"),
            "submit_request",
            {},
            key="k2",
            phase="invoke",
            mutation=True,
        )
        facts = audit_facts()
        assert facts is not None and facts.attributes == {}
    assert refused == {"error": {"code": "DENIED"}}
    assert binding.identities == [signed]


@pytest.mark.parametrize(
    "named",
    [
        IdentityStatement("batch", "application"),
        IdentityStatement("person", "user:alex@example.org"),
        IdentityStatement("person", "workspace-user:7", groups=("g1",)),
        SessionIdentity("person", "workspace-user:7"),
    ],
)
async def test_a_resolver_may_name_only_a_person_by_permanent_id(named: object) -> None:
    binding = Binding()
    provider = create_umf_provider(
        lambda: binding, Authority(True), identify=lambda _actor: named
    )
    await provider.prepare()
    assert await run(provider) == {"error": {"code": "DENIED"}}
    assert binding.identities == []


LOCAL_ID = "local:" + "a" * 32


async def test_only_the_local_host_signs_a_local_id() -> None:
    binding = Binding()
    named = IdentityStatement("person", LOCAL_ID)
    hosted = HostedTables(
        cast(Any, None),
        Path("model.umf.json"),
        Authority(True),
        bytes(64),
        signer=IdentitySigner("k1", bytes(32)),
        identify=lambda _actor: named,
    )
    hosted.provider._factory = lambda: binding
    await hosted.provider.prepare()
    assert await run(hosted.provider) == {"error": {"code": "DENIED"}}
    with pytest.raises(RuntimeError, match="only the local host"):
        hosted.provider.sign(lambda _actor: named)
    local = create_umf_provider(lambda: binding, Authority(True), local=True)
    local.sign(lambda _actor: named)
    await local.prepare()
    assert await run(local) == {"ok": True}
    assert binding.identities == [named]
    with pytest.raises(ValueError, match="permanent id"):
        person(LOCAL_ID, ())
    assert person(LOCAL_ID, ("member",), local=True).subject == LOCAL_ID


@pytest.mark.parametrize("subject", ["local:alex", "local:" + "A" * 32, "local:"])
async def test_the_local_host_signs_only_a_minted_local_id(subject: str) -> None:
    binding = Binding()
    provider = create_umf_provider(lambda: binding, Authority(True), local=True)
    provider.sign(lambda _actor: IdentityStatement("person", subject))
    await provider.prepare()
    assert await run(provider) == {"error": {"code": "DENIED"}}
    assert binding.identities == []


async def test_only_the_local_hosts_provider_is_told_to_sign_and_before_it_serves() -> (
    None
):
    with pytest.raises(RuntimeError, match="only the local host"):
        create_umf_provider(Binding, Authority(True)).sign(lambda _actor: None)
    with pytest.raises(ValueError, match="by `sign`"):
        create_umf_provider(
            Binding, Authority(True), identify=lambda _actor: None, local=True
        )
    provider = create_umf_provider(Binding, Authority(True), local=True)
    await provider.prepare()
    with pytest.raises(RuntimeError, match="already serves"):
        provider.sign(lambda _actor: None)
