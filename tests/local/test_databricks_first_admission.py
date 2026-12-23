"""The Databricks gate records each person's first admission on a shared table installation
(SD-035 3.4), on every door, before the first call goes on. Nothing here ran against a
workspace."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import cast

from batten.contracts import Actor, Observations
from batten.hosting.databricks._admission import FirstAdmissions, permanent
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


async def test_no_record_without_a_shared_installation(tmp_path: Path) -> None:
    place = Place(deploy(tmp_path, [ADMITS]))
    assert await place.get() == 200
    assert firsts(place) == []


__all__ = ["cohort"]
