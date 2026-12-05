"""Local default-allow: approve every request, keep the record (CONTRACT-027).

For a developer machine only. Every request is decided by the named approver
`local-default`, so the ledger shows that nothing was reviewed. Credentials take one such
approval instead of two operators, which is why this needs a ledger built with
`LOCAL_POLICY`: a production ledger refuses it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from ._ledger import Ledger
from ._policy import DEFAULT_RULES, Policy, Rule
from ._values import Approver, Draft, PermissionsError
from ._view import GrantSet

LOCAL_APPROVER = Approver("local-default", frozenset({"operator", "local-default"}))
REQUESTER = "local-application"

LOCAL_POLICY = Policy({
    risk: replace(rule, lifetime_days=None)
    if risk != "credential"
    else Rule(frozenset({"local-default"}))
    for risk, rule in DEFAULT_RULES.items()
})


async def default_allow(
    ledger: Ledger,
    application: str,
    revision: str,
    artifact_sha256: str,
    drafts: Sequence[Draft],
) -> GrantSet:
    """Submit what the manifest asks for and approve all of it as `local-default`.
    Idempotent: a second call decides only what is still pending."""
    if ledger.policy != LOCAL_POLICY:
        raise PermissionsError(
            "invalid_request", "default allow needs the local policy"
        )
    await ledger.submit(
        application, revision, artifact_sha256, drafts, requested_by=REQUESTER
    )
    for item in await ledger.pending(LOCAL_APPROVER):
        request = item.request
        if (request.application, request.revision) != (application, revision):
            continue
        await ledger.decide(
            request.id,
            "approve",
            LOCAL_APPROVER,
            decision_id=f"local-default-{request.id}-{item.version}",
            expected_version=item.version,
            note="default allow: not reviewed",
        )
    return await ledger.grants(application, revision)
