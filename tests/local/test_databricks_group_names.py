from __future__ import annotations

from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks.identity import (
    DatabricksIdentities,
    TokenVerifier,
    Verified,
)
from test_databricks_groups import read_me
from test_databricks_identity import PERSON, TOKEN
from test_databricks_jobs_deployment import build, identities

EDITORS, OTHER = "777", "888"
LISTED = [{"group": EDITORS, "name": "editors"}]
NAMED = {EDITORS: "Editors", OTHER: "Finance team"}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def deploy(
    tmp_path: Path, names: object, *, jobs: object = None, service: bool = False
) -> Deployment:
    people: dict[str, object] = dict(identities(service=service))
    if names is not None:
        people["groupNames"] = names
    archive, directory, approval = build(tmp_path, jobs, people)
    return load(directory, archive, approval)


class Workspace:
    def __init__(self, groups: dict[str, str] | None) -> None:
        self.groups, self.reads = groups, 0

    def verifier(self) -> TokenVerifier:
        async def verify(token: str) -> Verified | None:
            self.reads += 1
            if token != TOKEN or self.groups is None:
                return None
            return "123", "person@example.org", dict(self.groups)

        return verify


async def seen(tmp_path: Path, names: object, groups: dict[str, str]) -> list[str]:
    identity = DatabricksIdentities(
        deploy(tmp_path, names), Workspace(groups).verifier(), platform=APPS_PLATFORM
    )
    assert await identity.refusal(PERSON, TOKEN) is None
    return identity.effective_people[PERSON.subject]["attributes"]["groups"]


async def test_a_listed_group_also_passes_its_name_and_an_unlisted_one_its_id_alone(
    tmp_path: Path,
) -> None:
    assert await seen(tmp_path, LISTED, NAMED) == [EDITORS, OTHER, "editors"]
    assert await seen(tmp_path, [], NAMED) == [EDITORS, OTHER]


async def test_the_workspace_form_passes_display_names_it_can_tell_from_an_id(
    tmp_path: Path,
) -> None:
    groups = {
        **NAMED,
        "901": "12345",
        "902": "two\nlines",
        "903": "x" * 257,
        "904": "",
    }
    shown = await seen(tmp_path, "workspace", groups)
    assert shown == sorted([*groups, "Editors", "Finance team"])


async def test_without_group_names_a_person_has_no_groups_attribute(
    tmp_path: Path,
) -> None:
    identity = DatabricksIdentities(
        deploy(tmp_path, None), Workspace(NAMED).verifier(), platform=APPS_PLATFORM
    )
    assert await identity.refusal(PERSON, TOKEN) is None
    assert "attributes" not in identity.effective_people[PERSON.subject]


async def test_a_failed_read_refuses_where_group_names_are_shown(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, LISTED)
    workspace = Workspace(None)
    identity = DatabricksIdentities(
        deployment, workspace.verifier(), platform=APPS_PLATFORM
    )
    assert await identity.refusal(PERSON, TOKEN) is not None
    assert not await identity.check(PERSON, "submit")

    async def no_groups(token: str) -> Verified | None:
        return "123", "person@example.org"

    unread = DatabricksIdentities(deployment, no_groups, platform=APPS_PLATFORM)
    assert await unread.refusal(PERSON, TOKEN) is None
    assert not await unread.check(PERSON, "submit")
    (tmp_path / "plain").mkdir()
    plain = DatabricksIdentities(
        deploy(tmp_path / "plain", None), no_groups, platform=APPS_PLATFORM
    )
    assert await plain.refusal(PERSON, TOKEN) is None
    assert await plain.check(PERSON, "submit")


def test_group_names_need_token_verification(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="group names need token verification"):
        DatabricksIdentities(deploy(tmp_path, "workspace"), platform=APPS_PLATFORM)


@pytest.mark.parametrize(
    "names",
    [
        "every",
        {"group": EDITORS, "name": "editors"},
        [{"group": EDITORS}],
        [{"group": EDITORS, "name": "editors", "extra": 1}],
        [{"group": "g-777", "name": "editors"}],
        [{"group": EDITORS, "name": "7editors"}],
        [{"group": EDITORS, "name": "Editors"}],
        [{"group": EDITORS, "name": "e" * 65}],
        [{"group": EDITORS, "name": "a"}, {"group": EDITORS, "name": "b"}],
        [{"group": EDITORS, "name": "a"}, {"group": OTHER, "name": "a"}],
    ],
)
def test_malformed_group_names_are_refused_at_start(
    tmp_path: Path, names: object
) -> None:
    with pytest.raises(ValueError, match="group name"):
        deploy(tmp_path, names)


async def test_the_workspace_form_names_a_shared_display_name_once(
    tmp_path: Path,
) -> None:
    shown = await seen(tmp_path, "workspace", {EDITORS: "Editors", OTHER: "Editors"})
    assert shown == [EDITORS, OTHER, "Editors"]


async def test_more_than_a_thousand_groups_is_a_failed_read() -> None:
    base = {"id": "123", "userName": "person@example.org"}
    listed = [{"value": str(n), "display": f"g{n}"} for n in range(1, 1002)]
    assert await read_me({**base, "groups": listed}) is None
    kept = await read_me({**base, "groups": listed[:1000]})
    assert kept is not None and len(kept) == 3 and len(kept[2]) == 1000


async def test_a_call_past_two_windows_reads_the_groups_again_without_group_roles(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, LISTED)
    assert not deployment.group_roles
    workspace, now = Workspace(NAMED), [0.0]
    identity = DatabricksIdentities(
        deployment,
        workspace.verifier(),
        clock=lambda: now[0],
        platform=APPS_PLATFORM,
    )
    assert await identity.refusal(PERSON, TOKEN) is None
    now[0] = 2 * 60.0 + 10
    with identity.vault.hold(PERSON, TOKEN):
        assert await identity.check(PERSON, "submit")
    assert workspace.reads == 2
