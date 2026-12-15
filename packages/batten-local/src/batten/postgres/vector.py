"""Vector search on PostgreSQL with pgvector: exact ranking in SQL, readers in the same
statement as `ORDER BY ... LIMIT`.

`search_path` is `pg_catalog` inside every store transaction, so the `vector` type, its
functions and its operators are always schema qualified; the schema is found once from
`pg_extension`. A query ranks only rows the caller may read, so `LIMIT k` is `k` readable
rows. There is no approximate index: ranking is a scan of the collection, bounded by
`scan_timeout_ms`."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, LiteralString, cast

from batten.postgres import Component, ConnectionSource, Grant, Migration
from batten.vector import (
    CollectionSpec,
    Item,
    Match,
    Scalar,
    VectorError,
    words,
)
from psycopg import AsyncCursor, sql

CREATE_ITEMS = (
    "CREATE TABLE {schema}.vector_items ("
    ' scope text COLLATE "C" NOT NULL, collection text COLLATE "C" NOT NULL,'
    ' id text COLLATE "C" NOT NULL,'
    " embedding {vector_schema}.vector NOT NULL, fields text NOT NULL,"
    " filters jsonb NOT NULL,"
    " readers text[] NOT NULL CHECK (cardinality(readers) >= 1),"
    " PRIMARY KEY (scope, collection, id),"
    " CHECK ({vector_schema}.vector_dims(embedding) BETWEEN 1 AND 8192))"
)

COMPONENT = Component(
    "vector",
    (
        Migration(
            1,
            (CREATE_ITEMS,),
            (Grant("vector_items", ("SELECT", "INSERT", "UPDATE", "DELETE")),),
            additive=False,
        ),
        Migration(
            2,
            (
                "ALTER TABLE {schema}.vector_items ADD COLUMN words tsvector",
                "CREATE INDEX vector_items_words ON {schema}.vector_items USING gin (words)",
            ),
            (),
            additive=True,
        ),
    ),
    extensions=("vector",),
)

__all__ = ["COMPONENT", "PostgresVectorStore"]
EVERYONE = "*"  # the reader entry that means every caller
OPERATORS = {"cosine": "<=>", "dot": "<#>", "l2": "<->"}


def literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def lexemes(text: str) -> str:
    """A `tsvector` literal of `words(text)` with positions. Words hold only letters and
    digits, so quoting needs no escapes, and no server text-search configuration (which
    splits words differently from the other store) takes part."""
    at: dict[str, list[int]] = {}
    for position, word in enumerate(words(text), 1):
        at.setdefault(word, []).append(min(position, 16_383))
    return " ".join(f"'{w}':{','.join(map(str, p[:255]))}" for w, p in at.items())


def _filters(fields: Mapping[str, Scalar]) -> tuple[str, list[Any]]:
    """Type-aware equality on filter fields, and its arguments."""
    args: list[Any] = []
    for name, value in fields.items():
        args += [name, json.dumps(value)]
    clause = " AND COALESCE(filters -> %s, 'null'::jsonb) = %s::jsonb"
    return clause * len(fields), args


class PostgresVectorStore:
    """`batten.vector.Backend` over the family's connection source."""

    durable = True

    def __init__(
        self, source: ConnectionSource, scope: str, *, scan_timeout_ms: int = 5_000
    ) -> None:
        if not 100 <= scan_timeout_ms <= 60_000:
            raise ValueError("vector scan timeout out of range")
        self._source, self._scope = source, scope
        self._scan_timeout_ms = scan_timeout_ms
        self._space: str | None = None

    async def _vector_schema(self, cur: AsyncCursor[Any]) -> str:
        if self._space is None:
            await cur.execute(
                "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n"
                " ON n.oid = e.extnamespace WHERE e.extname = 'vector'"
            )
            row = await cur.fetchone()
            if row is None:
                raise VectorError("unavailable", "extension")
            self._space = str(row[0])
        return self._space

    def _table(self) -> sql.Identifier:
        return sql.Identifier(self._source.settings.schema, "vector_items")

    def _text(self, template: str, space: str) -> sql.Composed:
        """`{items}`, `{vs}` and `{op}` are filled from validated names only."""
        return sql.SQL(cast("LiteralString", template)).format(
            items=self._table(), vs=sql.Identifier(space)
        )

    async def upsert(
        self, spec: CollectionSpec, items: Sequence[Item], subject: str
    ) -> int:
        ordered = sorted(items, key=lambda i: i.id)
        subjects = [subject, EVERYONE]

        async def work(cur: AsyncCursor[Any]) -> int:
            space = await self._vector_schema(cur)
            statement = self._text(
                "INSERT INTO {items} (scope, collection, id, embedding, fields, filters,"
                " readers, words) VALUES"
                " (%s, %s, %s, %s::{vs}.vector, %s, %s::jsonb, %s, %s::tsvector)"
                " ON CONFLICT (scope, collection, id) DO UPDATE SET"
                " embedding = EXCLUDED.embedding, fields = EXCLUDED.fields,"
                " filters = EXCLUDED.filters, readers = EXCLUDED.readers,"
                " words = EXCLUDED.words"
                " WHERE vector_items.readers && %s::text[] RETURNING id",
                space,
            )
            for item in ordered:
                held = json.dumps(dict(item.fields), sort_keys=True)
                await cur.execute(
                    statement,
                    (
                        self._scope,
                        spec.id,
                        item.id,
                        literal(item.vector),
                        held,
                        held,
                        list(item.readers),
                        None if item.text is None else lexemes(item.text),
                        subjects,
                    ),
                )
                if await cur.fetchone() is None:
                    raise VectorError("permission_denied", "item")
            return len(ordered)

        return await self._source.run(work)

    async def delete(
        self, spec: CollectionSpec, ids: Sequence[str], subject: str
    ) -> int:
        subjects = [subject, EVERYONE]

        async def work(cur: AsyncCursor[Any]) -> int:
            await cur.execute(
                self._text(
                    "SELECT id, readers && %s::text[] FROM {items}"
                    " WHERE scope = %s AND collection = %s AND id = ANY(%s)"
                    " ORDER BY id FOR UPDATE",
                    "pg_catalog",
                ),
                (subjects, self._scope, spec.id, list(ids)),
            )
            found = await cur.fetchall()
            if not all(row[1] for row in found):
                raise VectorError("permission_denied", "item")
            if not found:
                return 0
            await cur.execute(
                self._text(
                    "DELETE FROM {items} WHERE scope = %s AND collection = %s"
                    " AND id = ANY(%s)",
                    "pg_catalog",
                ),
                (self._scope, spec.id, [row[0] for row in found]),
            )
            return len(found)

        return await self._source.run(work)

    async def _bound(self, cur: AsyncCursor[Any]) -> None:
        await cur.execute(
            sql.SQL("SET LOCAL statement_timeout = {}").format(
                sql.Literal(self._scan_timeout_ms)
            )
        )

    async def search(
        self,
        spec: CollectionSpec,
        terms: tuple[str, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]:
        """Keyword matches; readers are in the ranking statement here too. `ts_rank` uses
        only the row, never how common a word is."""
        wanted = " & ".join(f"'{term}'" for term in terms)
        where, filters = _filters(fields)

        async def work(cur: AsyncCursor[Any]) -> list[Match]:
            await self._bound(cur)
            await cur.execute(
                self._text(
                    "SELECT id, fields, ts_rank(words, %s::tsquery, 1) AS score"
                    " FROM {items} WHERE words @@ %s::tsquery"
                    " AND scope = %s AND collection = %s AND readers && %s::text[]"
                    f"{where} ORDER BY score DESC, id ASC LIMIT %s",
                    "pg_catalog",
                ),
                (
                    wanted,
                    wanted,
                    self._scope,
                    spec.id,
                    [subject, EVERYONE],
                    *filters,
                    k,
                ),
            )
            return [
                Match(row[0], float(row[2]), json.loads(row[1]))
                for row in await cur.fetchall()
            ]

        return await self._source.run(work)

    async def query(
        self,
        spec: CollectionSpec,
        vector: tuple[float, ...],
        k: int,
        fields: Mapping[str, Scalar],
        subject: str,
    ) -> Sequence[Match]:
        async def work(cur: AsyncCursor[Any]) -> list[Match]:
            space = await self._vector_schema(cur)
            await self._bound(cur)
            q = literal(vector)
            op = OPERATORS[spec.metric]
            distance = f"embedding OPERATOR({{vs}}.{op}) %s::{{vs}}.vector"
            if spec.metric == "cosine":
                score = (
                    "CASE WHEN (embedding OPERATOR({vs}.<#>) embedding) = 0"
                    " OR (%s::{vs}.vector OPERATOR({vs}.<#>) %s::{vs}.vector) = 0"
                    f" THEN 0.0 ELSE COALESCE(NULLIF(1 - ({distance}), 'NaN'::float8),"
                    " 0.0) END"
                )
                args: list[Any] = [q, q, q]
            else:
                score = f"-({distance})"
                args = [q]
            where, filters = _filters(fields)
            await cur.execute(
                self._text(
                    f"SELECT id, fields, {score} AS score FROM {{items}}"
                    " WHERE scope = %s AND collection = %s AND readers && %s::text[]"
                    " AND {vs}.vector_dims(embedding) = %s"
                    f"{where} ORDER BY score DESC, id ASC LIMIT %s",
                    space,
                ),
                (
                    *args,
                    self._scope,
                    spec.id,
                    [subject, EVERYONE],
                    spec.dimensions,
                    *filters,
                    k,
                ),
            )
            return [
                Match(row[0], float(row[2]), json.loads(row[1]))
                for row in await cur.fetchall()
            ]

        return await self._source.run(work)
