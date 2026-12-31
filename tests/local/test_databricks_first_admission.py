from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from batten.contracts import Actor, Observations
from batten.hosting.databricks._admission import FirstAdmissions, enter, permanent
from batten.hosting.databricks._relational import DataBinding
from batten.hosting.databricks._signed import signed_person
from test_databricks_admission import ADMITS, ANA, Place, cohort, deploy
from test_databricks_identity import PERSON, TOKEN


class Seen:
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}
        self.broken = False

    async def first(
        self, subject: str, path: str, recorded: Callable[[], Awaitable[None]]
    ) -> bool:
        if self.broken:
            raise OSError("no route")
        if subject in self.rows:
            return False
        await recorded()
        self.rows[subject] = path
        return True


def shared(tmp_path: Path) -> tuple[Place, Seen]:
    place = Place(deploy(tmp_path, [ADMITS]))
    seen = Seen()
    place.identity.first_admissions = FirstAdmissions(
        seen, cast(Observations, place.log)
    )
    return place, seen


def firsts(place: Place) -> list[str]:
    return [who for who, op, _ in place.log.frames if op == "identity:first_admission"]


async def test_each_door_records_a_permanent_id_once(tmp_path: Path) -> None:
    place, seen = shared(tmp_path)
    place.answers[TOKEN + "-roster"] = ("123", "person@example.org", frozenset())
    assert [await place.get() for _ in range(3)] == [200] * 3
    assert await place.get(PERSON, TOKEN + "-roster") == 200
    assert await place.get(PERSON, TOKEN + "-roster") == 200
    assert seen.rows == {"workspace-user:11": "group", "workspace-user:123": "roster"}
    assert firsts(place) == [ANA.subject, PERSON.subject]
    assert permanent(place.identity, ANA) == ("workspace-user:11", "group")
    assert permanent(place.identity, Actor("user:nobody@example.org")) is None

    assert place.identity.permanent_id(ANA) == "workspace-user:11"
    assert place.identity.permanent_id(Actor("user:nobody@example.org")) is None
    statement = signed_person(place.identity)(ANA)
    assert statement is not None and statement.subject == "workspace-user:11"


async def test_without_a_shared_installation_there_is_the_same_permanent_id(
    tmp_path: Path,
) -> None:
    place = Place(deploy(tmp_path, [ADMITS], data=DataBinding()))
    place.identity.admit_added({ANA.subject: "11"})
    assert await place.get() == 200
    assert permanent(place.identity, ANA) == ("workspace-user:11", "group")
    assert place.identity.permanent_id(ANA) == "workspace-user:11"


async def test_a_failed_record_refuses_the_call_until_it_is_written(
    tmp_path: Path,
) -> None:
    place, seen = shared(tmp_path)
    seen.broken = True
    assert await place.get() == 403
    assert place.log.reasons()[-1] == "audit_unavailable"
    assert seen.rows == {} and firsts(place) == []
    seen.broken = False
    assert await place.get() == 200
    assert seen.rows == {"workspace-user:11": "group"}
    place.log.broken = True
    assert await place.identity.refusal(ANA, TOKEN) is None


class Held:
    def __init__(self, entries: dict[str, dict[str, object]]) -> None:
        self.entries = entries

    def entry(self, subject: str) -> dict[str, object] | None:
        return self.entries.get(subject)


class Doors:
    def __init__(self, people: dict[str, dict[str, object]], invited: object) -> None:
        self.people, self.invited = people, invited
        self.guests = Held({})


async def test_an_invited_person_is_known_by_the_id_minted_for_them() -> None:
    key = "invited:" + "d" * 32
    held = Held({"user:guest@example.org": {"key": key}})
    invited = type("Invited", (), {"held": held})()
    doors = cast(Any, Doors({}, invited))
    guest = Actor("user:guest@example.org", session="77@456")
    assert permanent(doors, guest) == (key, "invitation")
    assert permanent(cast(Any, Doors({}, None)), guest) is None


async def test_somebody_without_a_permanent_id_is_refused(tmp_path: Path) -> None:
    seen = Seen()
    first = FirstAdmissions(
        seen, cast(Observations, Place(deploy(tmp_path, [ADMITS])).log)
    )
    service = Actor("user:robot@example.org", session="robot")
    doors = cast(Any, Doors({service.subject: {"id": "app-id-of-a-robot"}}, None))
    assert await enter(first, doors, service) == "no_permanent_id"
    assert seen.rows == {}


async def test_no_record_without_a_shared_installation(tmp_path: Path) -> None:
    place = Place(deploy(tmp_path, [ADMITS], data=DataBinding()))
    place.identity.admit_added({ANA.subject: "11"})
    assert await place.get() == 200
    assert firsts(place) == []


__all__ = ["cohort"]
