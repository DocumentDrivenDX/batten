"""Client for `batten.search.vector/1` (CONTRACT-026): ranked matches the caller may read."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

from batten.contracts import Actor

from ._values import (
    EVERYONE,
    IDENT,
    CollectionSpec,
    Item,
    Match,
    Scalar,
    VectorError,
    check_text,
    check_vector,
    storable_text,
    words,
)

T = TypeVar("T")
MAX_SEARCH_WORDS = 64


class Backend(Protocol):
    """Storage and ranking. `subject` is the caller; a backend must hide what they may not read."""

    async def upsert(
        self, spec: CollectionSpec, items: Sequence[Item], subject: str
    ) -> int: ...

    async def delete(
        self, spec: CollectionSpec, ids: Sequence[str], subject: str
    ) -> int: ...

    async def query(
        self,
        spec: CollectionSpec,
        vector: tuple[float, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]: ...


@runtime_checkable
class KeywordBackend(Protocol):
    """What a backend adds to serve collections that declare `text`. Items arrive with
    `text`; `terms` are distinct `words()`, and an item matches when it holds them all.
    A score may depend only on the item and the terms: one built from how common a word is
    in the collection would tell a caller about items they may not read."""

    async def search(
        self,
        spec: CollectionSpec,
        terms: tuple[str, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class Limits:
    """Host caps: results per query and items per upsert or delete."""

    max_k: int = 100
    max_batch: int = 100


def _scalar(value: object) -> Scalar:
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not math.isfinite(value):
            raise VectorError("invalid_value", "field")
        if isinstance(value, str) and not storable_text(value):
            raise VectorError("invalid_value", "field")
        return value
    raise VectorError("invalid_value", "field")


class Collection:
    def __init__(self, owner: Vectors, spec: CollectionSpec) -> None:
        self._owner, self.spec = owner, spec

    async def upsert(self, items: Sequence[Item]) -> int:
        """Add or replace items; returns how many. Each item names who may read its source."""
        return await self._owner.upsert(self.spec, items)

    async def delete(self, ids: Sequence[str]) -> int:
        return await self._owner.delete(self.spec, ids)

    async def query(
        self,
        vector: Sequence[float],
        *,
        k: int = 10,
        filter: Mapping[str, object] | None = None,
    ) -> Sequence[Match]:
        """The `k` best matches the caller may read, highest score first.

        `filter` is equality on declared `filter_fields`.
        """
        return await self._owner.query(self.spec, vector, k, filter or {})

    async def search(
        self,
        text: str,
        *,
        k: int = 10,
        filter: Mapping[str, object] | None = None,
    ) -> Sequence[Match]:
        """The `k` best matches the caller may read whose text holds every word of `text`.

        Only for a collection that declares `text`. Scores rank one result; do not compare
        them with `query` scores or with another provider's.
        """
        return await self._owner.search(self.spec, text, k, filter or {})


class Vectors:
    def __init__(
        self,
        specs: Sequence[CollectionSpec],
        backend: Backend,
        limits: Limits,
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._specs = {spec.id: spec for spec in specs}
        self._backend, self._limits = backend, limits
        self._actor, self._authority = actor, authority

    def collection(self, id: str) -> Collection:
        spec = self._specs.get(id)
        if spec is None:
            raise VectorError("unknown_collection", id)
        return Collection(self, spec)

    def _declared(self, spec: CollectionSpec) -> CollectionSpec:
        """The declaration held under that id, and only if `spec` is that declaration."""
        declared = self.collection(spec.id).spec
        if declared != spec:
            raise VectorError("invalid_request", "collection")
        return declared

    def _item(self, spec: CollectionSpec, item: Item) -> Item:
        if not isinstance(item, Item) or not IDENT.fullmatch(str(item.id)):
            raise VectorError("invalid_request", "id")
        readers = item.readers
        if not isinstance(readers, Sequence) or isinstance(readers, (str, bytes)):
            raise VectorError("invalid_request", "readers")
        if not readers or not all(
            isinstance(r, str) and r and storable_text(r) for r in readers
        ):
            raise VectorError("invalid_request", "readers")
        fields = self._fields(spec, item.fields)
        vector = check_vector(item.vector, spec.dimensions)
        if item.text is not None and not spec.text:
            raise VectorError("invalid_value", "text")
        text = None if item.text is None else check_text(item.text)
        return Item(item.id, vector, tuple(dict.fromkeys(readers)), fields, text)

    @staticmethod
    def _fields(
        spec: CollectionSpec, fields: Mapping[str, object]
    ) -> dict[str, Scalar]:
        if not isinstance(fields, Mapping):
            raise VectorError("invalid_value", "fields")
        if not set(fields) <= set(spec.filter_fields):
            raise VectorError("invalid_value", "field")
        return {k: _scalar(v) for k, v in fields.items()}

    async def upsert(self, spec: CollectionSpec, items: Sequence[Item]) -> int:
        spec = self._declared(spec)
        if (
            not isinstance(items, Sequence)
            or not 1 <= len(items) <= self._limits.max_batch
        ):
            raise VectorError("limit_exceeded", "items")
        found = [self._item(spec, i) for i in items]
        if len({i.id for i in found}) != len(found):
            raise VectorError("invalid_request", "ids")
        subject = self._actor.subject
        return await self._run(
            f"vector:upsert:{spec.id}",
            True,
            lambda: self._backend.upsert(spec, found, subject),
        )

    async def delete(self, spec: CollectionSpec, ids: Sequence[str]) -> int:
        spec = self._declared(spec)
        if not isinstance(ids, Sequence) or not 1 <= len(ids) <= self._limits.max_batch:
            raise VectorError("limit_exceeded", "ids")
        if not all(isinstance(i, str) and IDENT.fullmatch(i) for i in ids):
            raise VectorError("invalid_request", "ids")
        subject = self._actor.subject
        return await self._run(
            f"vector:delete:{spec.id}",
            True,
            lambda: self._backend.delete(spec, list(ids), subject),
        )

    async def query(
        self,
        spec: CollectionSpec,
        vector: Sequence[float],
        k: int,
        fields: Mapping[str, object],
    ) -> Sequence[Match]:
        spec = self._declared(spec)
        self._check_k(k)
        point = check_vector(vector, spec.dimensions)
        wanted = self._fields(spec, fields)
        subject = self._actor.subject
        return await self._run(
            f"vector:query:{spec.id}",
            False,
            lambda: self._backend.query(spec, point, k, wanted, subject),
        )

    def _check_k(self, k: int) -> None:
        if type(k) is not int or k < 1:
            raise VectorError("invalid_request", "k")
        if k > self._limits.max_k:
            raise VectorError("limit_exceeded", "k")

    async def search(
        self, spec: CollectionSpec, text: str, k: int, fields: Mapping[str, object]
    ) -> Sequence[Match]:
        spec = self._declared(spec)
        if not spec.text:
            raise VectorError("invalid_request", "text")
        self._check_k(k)
        terms = tuple(dict.fromkeys(words(check_text(text))))
        if not terms:
            raise VectorError("invalid_value", "text")
        if len(terms) > MAX_SEARCH_WORDS:
            raise VectorError("limit_exceeded", "text")
        wanted = self._fields(spec, fields)
        backend, subject = self._backend, self._actor.subject
        if not isinstance(backend, KeywordBackend):
            raise VectorError("capability_unavailable", "text")
        return await self._run(
            f"vector:search:{spec.id}",
            False,
            lambda: backend.search(spec, terms, k, wanted, subject),
        )

    async def _run(
        self, name: str, mutation: bool, call: Callable[[], Awaitable[T]]
    ) -> T:
        outcome = "ok"
        try:
            if self._authority is not None:
                await self._authority.check(name)
            try:
                return await call()
            except VectorError:
                raise
            except Exception:
                raise VectorError("unavailable", name) from None
        except VectorError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                await self._authority.observe(name, outcome, mutation)


def can_read(readers: Sequence[str], subject: str) -> bool:
    """The access rule backends apply: the caller is named, or the item is for everyone."""
    return subject in readers or EVERYONE in readers


class VectorContext(Protocol):
    def vectors(self) -> Vectors: ...


def collection(context: VectorContext, id: str) -> Collection:
    return context.vectors().collection(id)


def create_vectors(
    specs: Sequence[CollectionSpec],
    backend: Backend,
    limits: Limits,
    actor: Actor,
    authority: Authority | None = None,
) -> Vectors:
    return Vectors(specs, backend, limits, actor, authority)
