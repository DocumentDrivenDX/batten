"""Bind the permission ledger for a local application from its profile."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping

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
) -> PermissionBindingConfig | None:
    """Default-allow the application's requests when the profile asks for it, and return the
    binding to pass as `LocalApplication.permissions`; `None` when the profile has no
    `permissions` section, so a host with no ledger behaves as before."""
    section = profile.permissions
    if section is None:
        return None
    ledger = Ledger(SqliteEventStore(section.ledger), LOCAL_POLICY)
    revision = artifact.digest
    sha = hashlib.sha256(revision.encode()).hexdigest()
    drafts = permission_drafts(settings)
    grants = await default_allow(ledger, artifact.id, revision, sha, drafts)
    LOG.warning(
        "default allow: %d requests approved without review for %s",
        len(grants.items),
        artifact.id,
    )
    return PermissionBindingConfig(ledger, artifact.id, revision, grants)
