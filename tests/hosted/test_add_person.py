"""The operator adds one person to installed UMF tables (SD-033), and a group admits only the
people added that way. On a PostgreSQL 18 cluster that imitates Lakebase; fabricated people
and ids. Nothing here ran on a workspace."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks.identity import Verified
from batten.umf_postgres.local import _people, _prepared_tables
from batten.umf_postgres.local.tables import (
    add_person,
    apply_upgrade,
    install_tables,
    plan_upgrade,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from table_deployment import (
    ANA,
    BEN,
    CAM,
    CONFIGURATION,
    MEMBERSHIPS,
    MODEL,
    PEOPLE,
    SUBJECTS,
    headers,
    unseeded,
    with_text_column,
)
from test_served_tables import Place, cohort, listed, running, submit
from test_tables_install import Operator

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake"]

INSTALLED = {ANA: PEOPLE[ANA], BEN: PEOPLE[BEN]}  # Cam comes later
CAM_ID = SUBJECTS[CAM].split("@")[0]
CAM_ROLE = f"approval_u{CAM_ID}"
ADMITTING = "777"


def install(fake: LakebaseFake, database: str) -> None:
    with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as db:
        install_tables(db, MODEL, CONFIGURATION, INSTALLED, MEMBERSHIPS, APP)


def add(
    fake: LakebaseFake,
    database: str,
    subject: str = CAM,
    user: str = CAM_ID,
    *groups: str,
) -> dict[str, object]:
    with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as db:
        return add_person(db, subject, user, list(groups), APP)


def run(place: Place, *statements: str) -> None:
    with psycopg.connect(
        place.fake.admin + f" dbname={place.database}", autocommit=True
    ) as db:
        for statement in statements:
            db.execute(statement.encode())


def state(place: Place) -> list[Any]:
    """Everything an add could change."""
    return [
        place.sql("SELECT metadata FROM batten_tables.installation"),
        place.sql(
            "SELECT rolname FROM pg_roles WHERE rolname LIKE 'approval%' ORDER BY 1"
        ),
        place.sql(
            "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
            " WHERE r.rolname LIKE 'approval%'"
        ),
        place.sql("SELECT to_regclass('batten_tables.people_added')::text"),
    ]


@pytest.fixture
async def place(lakebase_fake: LakebaseFake, tmp_path: Path) -> Any:
    with lakebase_fake.database() as database:
        found = Place(lakebase_fake, database, tmp_path, "standalone")
        await found.provision()
        install(lakebase_fake, database)
        yield found


@pytest.mark.parametrize("groups", [(), ("reviewers",)])
async def test_a_person_added_later_reads_and_writes_their_own_rows(
    place: Place, groups: tuple[str, ...]
) -> None:
    async with running(place.app()) as client:
        assert (await submit(client, ANA, "laptop")).status_code == 200
        assert (await submit(client, CAM, "chair")).status_code != 200
        done = add(place.fake, place.database, CAM, CAM_ID, *groups)
        assert done == {
            "status": "added",
            "subject": CAM,
            "role": CAM_ROLE,
            "groups": list(groups),
        }
        # The running host learns of them when it starts again.
        assert (await submit(client, CAM, "chair")).status_code != 200
    async with running(place.app()) as client:
        assert (await submit(client, CAM, "chair")).status_code == 200
        seen = ["chair", "laptop"] if groups else ["chair"]
        assert await listed(client, CAM) == seen
        assert await listed(client, ANA) == ["laptop"]
    owner = place.sql("SELECT owner FROM approval_app.requests WHERE id = 'chair'")
    assert owner == [(CAM_ROLE,)]


async def test_a_second_run_changes_nothing_and_says_so(place: Place) -> None:
    add(place.fake, place.database)
    before = state(place)
    again = add(place.fake, place.database)
    assert again["status"] == "unchanged"
    assert state(place) == before
    assert place.sql("SELECT count(*) FROM batten_tables.people_added") == [(1,)]


async def test_the_audit_row_is_written_with_the_role(place: Place) -> None:
    add(place.fake, place.database, CAM, CAM_ID, "reviewers")
    rows = place.sql(
        "SELECT subject, user_id, role, groups, added_by, added_at IS NOT NULL"
        " FROM batten_tables.people_added"
    )
    provisioner = place.sql(
        "SELECT rolname FROM pg_roles WHERE rolcreaterole AND NOT rolsuper"
    )
    assert rows == [(CAM, CAM_ID, CAM_ROLE, ["reviewers"], provisioner[0][0], True)]
    people = place.sql("SELECT metadata->'people' FROM batten_tables.installation")
    assert people == [({**INSTALLED, CAM: CAM_ROLE},)]


@pytest.mark.parametrize(
    ("subject", "user", "groups", "why"),
    [
        ("cam@example.org", CAM_ID, (), "malformed"),
        (CAM, "3a", (), "malformed"),
        (CAM, CAM_ID, ("auditors",), "unknown_group"),
        (ANA, "1", (), "collision"),  # installed with the tables
        ("user:dan@example.org", CAM_ID, (), "collision"),  # the user id is Cam's
        (CAM, CAM_ID, ("reviewers",), "collision"),  # other groups than the first run
        (CAM, "4", (), "collision"),  # another user id for an added login
    ],
)
async def test_unknown_and_colliding_names_are_refused_and_change_nothing(
    place: Place, subject: str, user: str, groups: tuple[str, ...], why: str
) -> None:
    add(place.fake, place.database)
    before = state(place)
    with pytest.raises(ValueError, match=why):
        add(place.fake, place.database, subject, user, *groups)
    assert state(place) == before


async def test_a_role_of_that_name_made_elsewhere_is_a_collision(place: Place) -> None:
    run(place, f"CREATE ROLE {CAM_ROLE} NOLOGIN")
    before = state(place)
    with pytest.raises(ValueError, match="collision"):
        add(place.fake, place.database)
    assert state(place) == before


async def test_the_limit_of_people_is_kept(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_people, "LIMIT", 2)
    before = state(place)
    with pytest.raises(ValueError, match="limit"):
        add(place.fake, place.database)
    assert state(place) == before


async def test_the_runtime_login_cannot_make_roles_or_hand_out_the_person_role(
    place: Place,
) -> None:
    add(place.fake, place.database)
    for statement in (
        "CREATE ROLE fabricated_extra NOLOGIN",
        f"GRANT approval_person TO {CAM_ROLE}",
        f"GRANT {CAM_ROLE} TO approval_reviewers",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(place, f"SET ROLE {APP}", statement)
    # An operator who gave the login such a right gets a refusal, and nothing changes.
    run(place, f"ALTER ROLE {APP} CREATEROLE")  # roles belong to the whole cluster
    try:
        before = state(place)
        with pytest.raises(ValueError, match="runtime_login_too_strong"):
            add(place.fake, place.database, "user:dan@example.org", "4")
        assert state(place) == before
    finally:
        run(place, f"ALTER ROLE {APP} NOCREATEROLE")


async def test_only_the_runtime_login_of_the_tables_is_accepted(place: Place) -> None:
    with (
        psycopg.connect(
            place.fake.provisioning_dsn(place.database), autocommit=True
        ) as db,
        pytest.raises(ValueError, match="not the runtime login"),
    ):
        add_person(db, CAM, CAM_ID, [], "approval_person")


async def test_an_upgrade_after_an_add_checks_and_keeps_the_person(
    place: Place, tmp_path: Path
) -> None:
    add(place.fake, place.database, CAM, CAM_ID, "reviewers")
    upgrade = tmp_path / "next.umf.json"
    upgrade.write_bytes(with_text_column(MODEL.read_bytes(), "note"))
    with psycopg.connect(
        place.fake.provisioning_dsn(place.database), autocommit=True
    ) as db:
        plan, new, head = plan_upgrade(db, MODEL, upgrade, "002")
        done = apply_upgrade(db, plan, new, plan["digest"], head, APP)
    assert done["people"] == {**INSTALLED, CAM: CAM_ROLE}


async def test_an_installation_nobody_was_added_to_serves_as_before(
    place: Place,
) -> None:
    async with running(place.app()) as client:
        assert (await submit(client, ANA, "laptop")).status_code == 200
        assert await listed(client, BEN) == ["laptop"]
    assert place.sql("SELECT to_regclass('batten_tables.people_added')") == [(None,)]


# The command, as an operator runs it.


def command(
    place: Place, monkeypatch: pytest.MonkeyPatch, *argv: str
) -> tuple[int, str]:
    monkeypatch.setattr(
        _data_commands,
        "provisioning_dsn",
        lambda _data: place.fake.provisioning_dsn(place.database),
    )
    code = _data_commands.tables_command(
        ["bundle", "deployment", "--login", APP, *argv],
        lambda *_: place.deployment,
    )
    return code, ""


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("--add-person", "dan@example.org", "--user-id", "4"), "not_admissible"),
        (("--add-person", "cam@example.org", "--user-id", "9"), "another user id"),
        (("--add-person", "cam@example.org"), "needs --user-id"),
        (("--add-person", "cam@example.org", "--user-id", "3", "--plan"), "alone"),
        (("--grant-batch", "--group", "reviewers"), "go with --add-person"),
    ],
)
async def test_the_command_refuses_a_person_the_environment_would_not_let_in(
    place: Place,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
    said: str,
) -> None:
    before = state(place)
    assert command(place, monkeypatch, *argv)[0] == 2
    assert said in capsys.readouterr().out
    assert state(place) == before


async def test_the_command_adds_a_roster_person_once(
    place: Place, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ("--add-person", "cam@example.org", "--user-id", CAM_ID)
    assert command(place, monkeypatch, *argv)[0] == 0
    assert json.loads(capsys.readouterr().out)["status"] == "added"
    assert command(place, monkeypatch, *argv)[0] == 0
    assert json.loads(capsys.readouterr().out)["status"] == "unchanged"


# Admission by group with UMF tables.


def admitting_roster() -> dict[str, object]:
    """Ana and Ben on the roster; a workspace group admits members. Cam is on no roster."""
    return {
        "identityBindings": [
            {"principal": p, "subject": SUBJECTS[p], "key": f"key-{SUBJECTS[p]}"}
            for p in (ANA, BEN)
        ],
        "roles": [
            {"role": "member", "principals": [ANA, BEN]},
            {"role": "reviewer", "principals": [BEN]},
        ],
        "groupRoles": [{"group": ADMITTING, "roles": ["member"], "admit": True}],
    }


def token_of(person: str) -> str:
    return "token-" + person.removeprefix("user:").split("@")[0]


class Workspace:
    """What `Me` says about each token: user id, email and groups."""

    def __init__(self) -> None:
        self.groups: dict[str, frozenset[str]] = {CAM: frozenset({ADMITTING})}

    async def verify(self, token: str) -> Verified | None:
        for person in (ANA, BEN, CAM, DAN):
            if token_of(person) == token:
                user = SUBJECTS.get(person, "4@456").split("@")[0]
                email = person.removeprefix("user:")
                return (user, email, self.groups.get(person, frozenset()))
        return None


DAN = "user:dan@example.org"


async def ask(client: Any, person: str, user: str | None = None) -> int:
    sent = headers(person) if person in SUBJECTS else headers(CAM)
    if person not in SUBJECTS:
        sent["x-forwarded-email"] = person.removeprefix("user:")
        sent["x-forwarded-user"] = f"{user}@456"
    answer = await client.post(
        "/api/operations/list_requests",
        headers={**sent, "x-forwarded-access-token": token_of(person)},
        json={"inputs": {}, "key": None},
    )
    return int(answer.status_code)


@pytest.fixture
async def admitting(lakebase_fake: LakebaseFake, tmp_path: Path) -> Any:
    workspace = Workspace()
    with lakebase_fake.database() as database:
        found = Place(
            lakebase_fake,
            database,
            tmp_path,
            "standalone",
            verifier=workspace.verify,
            people=admitting_roster(),
        )
        await found.provision()
        install(lakebase_fake, database)
        yield found, workspace


def refused(place: Place) -> list[str]:
    return [
        status
        for (status,) in place.sql(
            "SELECT status FROM batten_store.audit_events"
            " WHERE operation = 'identity:refused' ORDER BY seq"
        )
    ]


async def test_a_group_admits_only_the_people_the_operator_added(
    admitting: tuple[Place, Workspace],
) -> None:
    place, workspace = admitting
    async with running(place.app()) as client:
        assert await ask(client, ANA) == 200  # the roster does not change
        assert await ask(client, CAM) == 403  # in the group, not added
        add(place.fake, place.database)
        assert await ask(client, CAM) == 403  # added, before the restart
    assert refused(place) == ["not_added", "not_added"]
    async with running(place.app()) as client:
        assert await ask(client, CAM) == 200
        workspace.groups[CAM] = frozenset()
        assert await ask(client, DAN, "4") == 403  # in no group either
    admitted = place.sql(
        "SELECT actor FROM batten_store.audit_events WHERE operation = 'identity:admitted'"
    )
    assert admitted == [(CAM,)]


async def test_an_added_login_with_another_user_id_is_refused(
    admitting: tuple[Place, Workspace],
) -> None:
    place, workspace = admitting
    add(place.fake, place.database, DAN, "9")
    workspace.groups[DAN] = frozenset({ADMITTING})
    async with running(place.app()) as client:
        assert await ask(client, DAN, "4") == 403
    assert refused(place) == ["mismatch"]


# A login that passes to somebody else, on the roster.


async def test_a_roster_login_added_under_another_user_id_refuses_the_start(
    place: Place, tmp_path: Path
) -> None:
    """Cam was added with user id 3 and wrote a row. The roster then gives the login to user
    id 9. Without the check at start, the new person acts as Cam's role and reads that row."""
    add(place.fake, place.database)
    async with running(place.app()) as client:
        assert (await submit(client, CAM, "chair")).status_code == 200
    passed = Place(
        place.fake,
        place.database,
        tmp_path / "passed",
        "standalone",
        people=roster_with(CAM, "9@456"),
    )
    with pytest.raises(ValueError, match="another workspace user id"):
        async with running(passed.app()):
            pytest.fail("the host started")


def roster_with(person: str, subject: str) -> dict[str, object]:
    """The usual roster, with `person` bound to another workspace user id."""
    given = {**SUBJECTS, person: subject}
    return {
        "identityBindings": [
            {"principal": p, "subject": s, "key": f"key-{s}"} for p, s in given.items()
        ],
        "roles": [
            {"role": "member", "principals": [ANA, BEN, CAM]},
            {"role": "reviewer", "principals": [BEN]},
        ],
    }


# An upgrade and an add at the same time.


def overlapping(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, dsn: str
) -> dict[str, Any]:
    """Let an add start while the upgrade is between its read of the installation and its
    write: it commits then unless the upgrade holds the lock."""
    original, seen = getattr(module, name), {}

    def run_add() -> None:
        with psycopg.connect(dsn, autocommit=True) as db:
            seen["add"] = add_person(db, DAN, "4", [], APP)

    def applying(*args: Any, **kwargs: Any) -> Any:
        if "thread" not in seen:
            seen["thread"] = threading.Thread(target=run_add)
            seen["thread"].start()
            seen["thread"].join(timeout=2.0)  # returns at once if nothing blocks it
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, applying)
    return seen


async def test_an_upgrade_and_an_add_at_once_keep_the_person(
    place: Place, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import umf_access.lifecycle

    dsn = place.fake.provisioning_dsn(place.database)
    seen = overlapping(monkeypatch, umf_access.lifecycle, "apply_table_migration", dsn)
    upgrade = tmp_path / "next.umf.json"
    upgrade.write_bytes(with_text_column(MODEL.read_bytes(), "note"))
    with psycopg.connect(dsn, autocommit=True) as db:
        plan, new, head = plan_upgrade(db, MODEL, upgrade, "002")
        apply_upgrade(db, plan, new, plan["digest"], head, APP)
    seen["thread"].join()
    assert seen["add"]["status"] == "added"
    people = place.sql("SELECT metadata->'people' FROM batten_tables.installation")
    assert people == [({**INSTALLED, DAN: "approval_u4"},)]


def test_a_prepared_upgrade_and_an_add_at_once_keep_the_person(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = unseeded()
    operator = Operator(
        tmp_path, monkeypatch, capsys, first, with_text_column(first, "note")
    )
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
        head = operator.install()
        seen = overlapping(
            monkeypatch, _prepared_tables, "apply_prepared_table_migration", dsn
        )
        operator.upgrade(2, head)
        seen["thread"].join()
        assert seen["add"]["status"] == "added"
        with psycopg.connect(dsn) as db:
            people = db.execute(
                "SELECT metadata->'people' FROM batten_tables.installation"
            ).fetchone()
        assert people == ({**PEOPLE, DAN: "approval_u4"},)


async def test_a_half_state_is_repaired_by_the_same_arguments(place: Place) -> None:
    """`people` lost the person while the role and the record stayed, as an upgrade without
    the lock could leave it. The gate ignores the record meanwhile; a rerun puts them back."""
    add(place.fake, place.database)
    place.sql(
        "UPDATE batten_tables.installation"
        f" SET metadata = metadata #- '{{people,{CAM}}}' RETURNING 1"
    )
    assert add(place.fake, place.database)["status"] == "repaired"
    assert add(place.fake, place.database)["status"] == "unchanged"
    async with running(place.app()) as client:
        assert (await submit(client, CAM, "chair")).status_code == 200
