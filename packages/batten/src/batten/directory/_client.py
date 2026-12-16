"""Client for `batten.directory/1` (CONTRACT-036): people and groups, as the person asking."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from batten.contracts import Actor, outcome_of, recorded

from ._values import (
    DEFAULT_PAGE,
    MAX_CALLS,
    MAX_ENTRIES,
    MAX_LISTING,
    DirectoryError,
    Found,
    GroupIdentity,
    Page,
    UserIdentity,
    check_id,
    check_limit,
    check_text,
    make_cursor,
    read_cursor,
)

T = TypeVar("T", UserIdentity, GroupIdentity)
R = TypeVar("R")
DEADLINE_SECONDS = 5.0


class Backend(Protocol):
    """A directory, asked as `actor`, who is always a person. It must show them only what that
    directory lets them see, keep nothing from one call for another, and make at most three
    requests for one call.

    It raises `DirectoryError("permission_denied")` when the directory refuses the person, and
    never answers a refusal with an empty result. Anything else it raises is `unavailable`.

    A listing has a fixed order. `start` counts entries from 0 and `count` is the most to
    return. `text` matches anywhere in a display name or a login, without regard to case, and is
    plain text: a provider that puts it in a filter must quote it."""

    async def current(self, actor: Actor) -> UserIdentity: ...

    async def user(self, actor: Actor, id: str) -> UserIdentity | None:
        """The person, or None when the directory shows `actor` nobody with that id."""
        ...

    async def users(
        self,
        actor: Actor,
        start: int,
        count: int,
        *,
        text: str | None = None,
        group_id: str | None = None,
    ) -> Found[UserIdentity]:
        """Everyone, those `text` matches, or the members of one group."""
        ...

    async def groups(
        self,
        actor: Actor,
        start: int,
        count: int,
        *,
        text: str | None = None,
        user_id: str | None = None,
    ) -> Found[GroupIdentity]:
        """Every group, those `text` matches, or the groups of one person."""
        ...


class Authority(Protocol):
    """Allows and audits each operation."""

    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class _Admitted:
    """The authority, asked only after the call's own checks have passed."""

    def __init__(self, authority: Authority, first: Callable[[], None]) -> None:
        self._authority, self._first = authority, first

    async def check(self, operation: str) -> None:
        self._first()
        await self._authority.check(operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        await self._authority.observe(operation, outcome, mutation)


class _Budget:
    """What one invocation may still read. A call takes its share before it asks and gives back
    what it did not use, so calls made at once cannot pass the ceiling together."""

    def __init__(self) -> None:
        self._calls, self._entries = MAX_CALLS, MAX_ENTRIES

    def take(self, count: int) -> int:
        if self._calls < 1 or self._entries < 1:
            raise DirectoryError("limit_reached")
        granted = min(count, self._entries)
        self._calls -= 1
        self._entries -= granted
        return granted

    def give_back(self, count: int) -> None:
        self._entries += count


def _sound(item: object, kind: type[T]) -> bool:
    """Whether a provider's entry has the declared shape."""
    if not isinstance(item, kind):
        return False
    try:
        check_id(item.id)
    except DirectoryError:
        return False
    names = [item.display_name]
    if isinstance(item, UserIdentity):
        names += [item.subject, item.login]
        if item.active is not None and type(item.active) is not bool:
            return False
    return all(name is None or isinstance(name, str) for name in names)


def _checked(found: object, kind: type[T], start: int, count: int) -> Found[T]:
    """The provider's page, or `unavailable` when it is not one this call can have."""
    if isinstance(found, Found):
        items, after = found.items, found.next
        if (
            isinstance(items, tuple)
            and len(items) <= count
            and all(_sound(item, kind) for item in items)
            and (
                after is None or (type(after) is int and start < after <= start + count)
            )
        ):
            return found
    raise DirectoryError("unavailable")


class IdentityDirectory:
    """The directory as one person sees it, for one invocation. Every method only reads, and a
    result is never authority: it is an id to show and to store.

    `own_id` is the directory's id for the person, when the host knows it."""

    def __init__(
        self,
        declared: frozenset[str],
        backend: Backend,
        actor: Actor,
        own_id: str | None,
        authority: Authority,
        deadline: float = DEADLINE_SECONDS,
    ) -> None:
        self._declared, self._backend, self._actor = declared, backend, actor
        self._own_id, self._authority, self._deadline = own_id, authority, deadline
        self._budget = _Budget()

    async def get_current_user_identity(self) -> UserIdentity:
        """The person who is asking."""
        found = await self._one(
            "self",
            "get_current_user_identity",
            lambda: None,
            lambda: self._backend.current(self._actor),
        )
        if found is None:  # `_one` has already refused it
            raise DirectoryError("unavailable")
        return found

    async def list_user_identities(
        self,
        *,
        group_id: str | None = None,
        limit: int = DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> Page[UserIdentity]:
        """Everyone, or with `group_id` the members of that group."""
        return await self._page(
            "people" if group_id is None else "members",
            "list_user_identities",
            UserIdentity,
            lambda: None if group_id is None else check_id(group_id),
            (limit, cursor),
            lambda group, start, count: self._backend.users(
                self._actor, start, count, group_id=group
            ),
        )

    async def find_user_identities(
        self, text: str, *, limit: int = DEFAULT_PAGE, cursor: str | None = None
    ) -> Page[UserIdentity]:
        """People with `text` in their display name or login; 2 to 64 characters, any case."""
        return await self._page(
            "people",
            "find_user_identities",
            UserIdentity,
            lambda: check_text(text),
            (limit, cursor),
            lambda wanted, start, count: self._backend.users(
                self._actor, start, count, text=wanted
            ),
        )

    async def get_user_by_id(self, id: str) -> UserIdentity | None:
        """One person. None means that nobody with that id is shown to the person asking. It
        does not mean that there is nobody."""
        return await self._one(
            "people",
            "get_user_by_id",
            lambda: check_id(id),
            lambda: self._backend.user(self._actor, id),
            id,
        )

    async def list_groups(
        self, *, limit: int = DEFAULT_PAGE, cursor: str | None = None
    ) -> Page[GroupIdentity]:
        return await self._page(
            "groups",
            "list_groups",
            GroupIdentity,
            lambda: None,
            (limit, cursor),
            lambda _, start, count: self._backend.groups(self._actor, start, count),
        )

    async def find_groups(
        self, text: str, *, limit: int = DEFAULT_PAGE, cursor: str | None = None
    ) -> Page[GroupIdentity]:
        """Groups with `text` in their display name; 2 to 64 characters, any case."""
        return await self._page(
            "groups",
            "find_groups",
            GroupIdentity,
            lambda: check_text(text),
            (limit, cursor),
            lambda wanted, start, count: self._backend.groups(
                self._actor, start, count, text=wanted
            ),
        )

    async def get_groups_by_user_id(
        self, id: str, *, limit: int = DEFAULT_PAGE, cursor: str | None = None
    ) -> Page[GroupIdentity]:
        """The groups of one person. The caller's own need `self`; anyone else's, `members`."""
        own = self._own_id is not None and id == self._own_id
        return await self._page(
            "self" if own else "members",
            "get_groups_by_user_id",
            GroupIdentity,
            lambda: check_id(id),
            (limit, cursor),
            lambda person, start, count: self._backend.groups(
                self._actor, start, count, user_id=person
            ),
        )

    async def _one(
        self,
        kind: str,
        method: str,
        check: Callable[[], object],
        ask: Callable[[], Awaitable[UserIdentity | None]],
        wanted: str | None = None,
    ) -> UserIdentity | None:
        """One person, or None when an id was asked for and nobody is shown."""

        async def call() -> tuple[UserIdentity | None, int, bool]:
            self._budget.take(1)
            used = 0
            try:
                found = await self._answer(ask)
                if found is None and wanted is not None:
                    return None, 0, False
                if not _sound(found, UserIdentity) or (
                    found is not None and wanted not in {None, found.id}
                ):
                    raise DirectoryError("unavailable")
                used = 1
                return found, 1, False
            finally:
                self._budget.give_back(1 - used)

        return await self._run(kind, method, check, call)

    async def _page(
        self,
        kind: str,
        method: str,
        entry: type[T],
        check: Callable[[], str | None],
        window: tuple[int, str | None],
        ask: Callable[[str | None, int, int], Awaitable[Found[T]]],
    ) -> Page[T]:
        """One page. `check` returns the checked argument that the cursor is tied to."""
        limit, cursor = window

        def place() -> tuple[str | None, int]:
            check_limit(limit)
            argument = check()
            return argument, read_cursor(cursor, method, argument)

        async def call() -> tuple[Page[T], int, bool]:
            argument, start = place()
            granted = self._budget.take(min(limit, MAX_LISTING - start))
            used = 0
            try:
                answer = await self._answer(lambda: ask(argument, start, granted))
                found = _checked(answer, entry, start, granted)
                used = len(found.items)
            finally:
                self._budget.give_back(granted - used)
            more = found.next is not None and found.next < MAX_LISTING
            page = Page(
                found.items,
                make_cursor(method, argument, found.next)
                if more and found.next is not None
                else None,
                found.next is not None and not more,
            )
            return page, used, page.truncated

        return await self._run(kind, method, place, call)

    async def _answer(self, ask: Callable[[], Awaitable[R]]) -> R:
        """The provider's answer in time. Nothing it raised is passed on except a refusal."""
        try:
            async with asyncio.timeout(self._deadline):
                return await ask()
        except DirectoryError as error:
            refused = error.code == "permission_denied"
        except Exception:
            refused = False
        raise DirectoryError("permission_denied" if refused else "unavailable")

    async def _run(
        self,
        kind: str,
        method: str,
        check: Callable[[], object],
        call: Callable[[], Awaitable[tuple[R, int, bool]]],
    ) -> R:
        """Check, ask and record. The audit has the method and how many entries came back,
        never who was asked about, the text or an answer."""
        told = ""

        def first() -> None:
            if self._actor.kind != "person":
                raise DirectoryError("no_person", method)
            if kind not in self._declared:
                raise DirectoryError("not_declared", method)
            check()

        async def counted() -> R:
            nonlocal told
            value, items, truncated = await call()
            told = f"ok items={items} truncated={str(truncated).lower()}"
            return value

        return await recorded(
            _Admitted(self._authority, first),
            f"directory:read:{kind}:{method}",
            False,
            counted,
            DirectoryError,
            lambda error: told if error is None else outcome_of(error),
        )


def create_directory(
    declared: frozenset[str],
    backend: Backend,
    actor: Actor,
    own_id: str | None,
    authority: Authority,
) -> IdentityDirectory:
    """Composition-root constructor. `actor` is the host's authenticated caller, never input."""
    return IdentityDirectory(declared, backend, actor, own_id, authority)
