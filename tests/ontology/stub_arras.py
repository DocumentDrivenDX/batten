"""A stand-in for an Arras host's operator surface, as an egress `Transport`.

It answers the subset of the wire the client uses and checks what a real host checks: who the
person is (from a person header), per-person module and action grants (an unreadable module is
the same 404 as an unknown one), limits, a JSON body, idempotency, and a gateway bearer when it
is behind sign-in. Faults can be queued. It records every request."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping
from typing import cast

from batten.network.egress import EgressError, RawResponse

COLUMNS = [{"name": "id"}, {"name": "total"}]
ROWS = [{"id": f"o{n}", "total": f"{n}.00"} for n in range(1, 4)]


def reply(status: int, body: object, **headers: str) -> RawResponse:
    return RawResponse(status, headers, json.dumps(body).encode())


def failure(kind: str, status: int) -> RawResponse:
    return reply(status, {"error": {"type": kind, "message": "secret detail abc123"}})


class StubArras:
    def __init__(
        self,
        people: Mapping[str, str],
        modules: Mapping[str, set[str]],
        actions: Mapping[str, set[str]],
        *,
        person_header: str = "authorization",
        scheme: str = "Bearer ",
        gateway: str | None = None,
    ) -> None:
        self.people, self.modules, self.actions = people, modules, actions
        self.person_header, self.scheme, self.gateway = person_header, scheme, gateway
        self.requests: list[dict[str, object]] = []
        self.faults: deque[RawResponse | EgressError] = deque()
        self.seen: dict[str, tuple[object, dict[str, object]]] = {}

    def headers(self, index: int = 0) -> Mapping[str, str]:
        return cast("Mapping[str, str]", self.requests[index]["headers"])

    async def send(self, **request: object) -> RawResponse:
        self.requests.append(request)
        if self.faults:
            fault = self.faults.popleft()
            if isinstance(fault, EgressError):
                raise fault
            return fault
        sent = cast("Mapping[str, str]", request["headers"])
        headers = {k.lower(): v for k, v in sent.items()}
        refused = self._admit(headers)
        if refused is not None:
            return refused
        person = self.people[headers[self.person_header].removeprefix(self.scheme)]
        body = request["body"]
        if not isinstance(body, bytes) or len(body) > 256 * 1024:
            return failure("Invalid", 413)
        data = json.loads(body)
        target = str(request["target"]).split("?")[0]
        if target.endswith("/query"):
            return self._query(person, data)
        parts = target.strip("/").split("/")
        if len(parts) >= 4 and parts[-1] == "invoke" and parts[-4] == "actions":
            return self._invoke(person, parts[-3], parts[-2], data)
        return failure("Refused", 404)

    def _admit(self, headers: Mapping[str, str]) -> RawResponse | None:
        if self.gateway is not None and headers.get("authorization") != (
            f"Bearer {self.gateway}"
        ):
            return RawResponse(302, {"location": "https://signin.example.test"}, b"")
        raw = headers.get(self.person_header, "")
        if raw.removeprefix(self.scheme) not in self.people:
            return failure("Refused", 401)
        if headers.get("content-type") != "application/json":
            return failure("Invalid", 400)
        return None

    def _query(self, person: str, data: dict[str, object]) -> RawResponse:
        module = str(data.get("module"))
        if module not in self.modules.get(person, set()):
            return failure("Refused", 404)
        limit = data.get("limit")
        if type(limit) is not int or not 1 <= limit <= 100:
            return failure("Invalid", 400)
        if len(str(data.get("sql", ""))) > 4000:
            return failure("Invalid", 400)
        page = ROWS[:limit]
        return reply(
            200,
            {
                "columns": COLUMNS,
                "rows": page,
                "truncated": len(page) < len(ROWS),
                "freshness": {
                    "backend": "memory",
                    "asOf": "pos-1",
                    "at": "2026-01-01T00:00:00Z",
                    "consistency": data.get("consistency"),
                },
                "revision": 1,
            },
        )

    def _invoke(
        self, person: str, module: str, action: str, data: dict[str, object]
    ) -> RawResponse:
        if f"{module}/{action}" not in self.actions.get(person, set()):
            return failure("Refused", 404)
        key = data.get("idempotency_key")
        inputs = data.get("inputs")
        if not isinstance(inputs, dict):
            return failure("Invalid", 400)
        receipt: dict[str, object] = {
            "created": 1,
            "updated": 0,
            "deleted": 0,
            "linked": 0,
            "unlinked": 0,
            "token": "tok-1",
            "replayed": False,
            "group": "g-1",
        }
        if isinstance(key, str):
            earlier = self.seen.get(f"{person}/{key}")
            if earlier is not None:
                if earlier[0] != inputs:
                    return failure("Conflict", 409)
                return reply(200, {**earlier[1], "replayed": True})
            self.seen[f"{person}/{key}"] = (inputs, receipt)
        return reply(200, receipt)
