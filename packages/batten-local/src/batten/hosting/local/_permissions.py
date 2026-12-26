from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence

from batten.capabilities import PermissionBindingConfig, permission_drafts
from batten.contracts import ArtifactRef
from batten.permissions import LOCAL_POLICY, Ledger, default_allow
from batten.permissions.sqlite import SqliteEventStore

from ._profile import CapabilityProfile

LOG = logging.getLogger("batten.permissions")


async def bind_permissions(
    profile: CapabilityProfile,
    artifact: ArtifactRef,
    settings: Mapping[str, object],
    browser_hosts: Mapping[str, Sequence[str]] | None = None,
) -> PermissionBindingConfig | None:
    section = profile.permissions
    if section is None:
        return None
    ledger = Ledger(SqliteEventStore(section.ledger), LOCAL_POLICY)
    revision = artifact.digest
    sha = hashlib.sha256(revision.encode()).hexdigest()
    drafts = permission_drafts(settings, browser_hosts)
    grants = await default_allow(ledger, artifact.id, revision, sha, drafts)
    LOG.warning(
        "default allow: %d requests approved without review for %s",
        len(grants.items),
        artifact.id,
    )
    return PermissionBindingConfig(ledger, artifact.id, revision, grants)
