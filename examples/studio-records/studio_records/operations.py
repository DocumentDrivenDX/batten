"""The studio's operations in Python over the table port: each table command runs as the
person who called, under the model's row rules."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast

from batten.contracts import InstalledPerson, Operation, OperationCall, OperationOutcome
from batten.tables import TablePort

DECLARED = (
    Operation("create_team", True),
    Operation("register_app", True),
    Operation("save_version", True),
    Operation("studio_page", False),
    Operation("versions", False),
)
LIMITS = {"name": 80, "team": 64, "app": 64, "summary": 240, "document": 262144}


def text(call: OperationCall, name: str) -> str:
    value = call.inputs.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > LIMITS[name]:
        raise ValueError(name)
    return value.strip()


def derived(call: OperationCall, kind: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"batten.studio.{kind}/{call.key}").hex


def strings(values: Mapping[str, str]) -> dict[str, object]:
    return {name: {"string": value} for name, value in values.items()}


class StudioRecords:
    """The application's execution. `people` maps each native role to its installed person; the
    host fills it when it opens, so it is read when a call runs."""

    def __init__(
        self, tables: TablePort, people: Mapping[str, InstalledPerson]
    ) -> None:
        self.tables, self.people = tables, people

    async def prepare(self) -> None:
        await self.tables.prepare()

    async def aclose(self) -> None:
        await self.tables.aclose()

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        key = call.key or ""
        try:
            handler = getattr(self, call.operation)
        except AttributeError:
            return OperationOutcome("invalid", key, {}, "undeclared")
        try:
            return await handler(call)
        except ValueError as error:
            return OperationOutcome("invalid", key, {"input": str(error)}, "invalid")
        except Refused as refused:
            return OperationOutcome(
                refused.status, key, {"step": refused.step}, refused.code
            )

    def me(self, call: OperationCall) -> str:
        for role, person in self.people.items():
            if person.login == call.actor.subject:
                return role
        raise Refused("denied", "not_installed", "identity")

    async def create_team(self, call: OperationCall) -> OperationOutcome:
        team = derived(call, "team")
        if await self.read(call, "get_team", {"team_id": team}):
            return OperationOutcome(
                "succeeded", call.key or "", {"team": team, "admin": self.me(call)}
            )
        await self.write(
            call,
            "insert_team",
            "team",
            {
                "team_id": team,
                "team_name": text(call, "name"),
                "team_by": self.me(call),
                "team_at": now(),
            },
        )
        return OperationOutcome(
            "succeeded", call.key or "", {"team": team, "admin": self.me(call)}
        )

    async def register_app(self, call: OperationCall) -> OperationOutcome:
        app = derived(call, "app")
        await self.write(
            call,
            "insert_app",
            "app",
            {
                "app_id": app,
                "app_team": text(call, "team"),
                "app_name": text(call, "name"),
                "app_owner": self.me(call),
            },
        )
        return OperationOutcome("succeeded", call.key or "", {"app": app})

    async def save_version(self, call: OperationCall) -> OperationOutcome:
        app, me = text(call, "app"), self.me(call)
        document = text(call, "document")
        mine = derived(call, "version")
        found = await self.read(call, "find_version", {"ver_key": mine})
        if found:
            number = int(found[0]["ver_number"])
            return OperationOutcome(
                "succeeded", call.key or "", {"app": app, "version": number}
            )
        latest = await self.read(call, "list_versions", {"ver_app": app}, size=1)
        number = int(latest[0]["ver_number"]) + 1 if latest else 1
        await self.write(
            call,
            "insert_version",
            "version",
            {
                "ver_app": app,
                "ver_number": f"{number:06d}",
                "ver_by": me,
                "ver_at": now(),
                "ver_summary": text(call, "summary"),
                "ver_sha256": hashlib.sha256(document.encode()).hexdigest(),
                "ver_document": document,
                "ver_key": mine,
            },
        )
        return OperationOutcome(
            "succeeded", call.key or "", {"app": app, "version": number}
        )

    async def versions(self, call: OperationCall) -> OperationOutcome:
        found = await self.read(call, "list_versions", {"ver_app": text(call, "app")})
        listed = [
            {
                "version": int(row["ver_number"]),
                "by": self.person(row["ver_by"]),
                "at": row["ver_at"],
                "summary": row["ver_summary"],
                "sha256": row["ver_sha256"],
            }
            for row in found
        ]
        return OperationOutcome("succeeded", "", {"versions": listed})

    async def studio_page(self, call: OperationCall) -> OperationOutcome:
        """What the studio's page reads, assembled from table reads as this person."""
        teams = await self.read(call, "list_teams", {})
        apps = await self.read(call, "list_apps", {})
        members = {
            team["team_id"]: [
                {"principal": self.person(row["tm_principal"]), "role": row["tm_role"]}
                for row in await self.read(
                    call, "list_members", {"tm_team": team["team_id"]}
                )
            ]
            for team in teams
        }
        latest = {
            app["app_id"]: await self.read(
                call, "list_versions", {"ver_app": app["app_id"]}, size=1
            )
            for app in apps
        }
        return OperationOutcome(
            "succeeded",
            "",
            {
                "me": call.actor.subject,
                "teams": [
                    {
                        "id": t["team_id"],
                        "name": t["team_name"],
                        "members": members[t["team_id"]],
                    }
                    for t in teams
                ],
                "apps": [
                    {
                        "id": a["app_id"],
                        "name": a["app_name"],
                        "team": a["app_team"],
                        "owner": self.person(a["app_owner"]),
                        "version": int(latest[a["app_id"]][0]["ver_number"])
                        if latest[a["app_id"]]
                        else 0,
                    }
                    for a in apps
                ],
            },
        )

    def person(self, role: str) -> str:
        found = self.people.get(role)
        return role if found is None else found.login

    async def read(
        self,
        call: OperationCall,
        command: str,
        values: Mapping[str, str],
        *,
        size: int | None = None,
    ) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        cursor: str | None = None
        while True:
            native = await self.tables.execute(
                call.actor,
                command,
                strings(values),
                key=None,
                phase="invoke",
                mutation=False,
                cursor=cursor,
                size=size,
            )
            if "error" in native:
                raise Refused(*status(native["error"]), command)
            table = cast(dict[str, object], native["table"])
            rows.extend(cast(list[dict[str, str]], table["rows"]))
            cursor = cast("str | None", table.get("cursor"))
            if size is not None or not cursor:
                return rows

    async def write(
        self, call: OperationCall, command: str, part: str, values: Mapping[str, str]
    ) -> None:
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"batten.studio.{part}/{call.key}"))
        native = await self.tables.execute(
            call.actor,
            command,
            strings(values),
            key=key,
            phase=call.phase,
            mutation=True,
        )
        if "error" in native:
            raise Refused(*status(native["error"]), command)
        table = cast(dict[str, object], native["table"])
        if table.get("status") not in {"applied", "recovered"}:
            raise Refused("uncertain", "original_outcome_unconfirmed", command)
        receipt = cast(dict[str, object], table["receipt"])
        effects = cast(list[dict[str, object]], receipt["effects"])
        if effects[0].get("integerToken") != "1":
            raise Refused("denied", "row_rule", command)


class Refused(Exception):
    def __init__(self, status: str, code: str, step: str) -> None:
        super().__init__(code)
        self.status, self.code, self.step = status, code, step


def status(error: object) -> tuple[str, str]:
    code = (
        str(cast(dict[str, object], error).get("code"))
        if isinstance(error, dict)
        else ""
    )
    known = {
        "DENIED": "denied",
        "INVALID": "invalid",
        "PRECONDITION_FAILED": "precondition_failed",
        "CONFLICT": "precondition_failed",
        "WRITE_OUTCOME_UNKNOWN": "uncertain",
    }
    return known.get(code, "unavailable"), code or "provider_unavailable"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
