"""Prove row security under SET LOCAL ROLE with the runtime login, over verify-full TLS."""

from __future__ import annotations

import json
import os
import uuid

import psycopg

PEOPLE = ("approval_ana", "approval_ben", "approval_cam")


def main() -> None:
    title = f"proof-{uuid.uuid4().hex[:8]}"
    result: dict[str, object] = {}
    with psycopg.connect(os.environ["BATTEN_DATABASE_URL"], autocommit=True) as db:
        flags = db.execute(
            "SELECT rolsuper, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        result["login"] = db.execute("SELECT current_user").fetchone()[0]
        result["login_flags"] = dict(
            zip(("super", "createrole", "bypassrls"), flags or ())
        )
        result["ssl"] = db.execute(
            "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
        ).fetchone()[0]
        for person in PEOPLE:
            with db.transaction():
                db.execute(f"SET LOCAL ROLE {person}")
                result[f"{person}_current"] = db.execute(
                    "SELECT current_user"
                ).fetchone()[0]
        with db.transaction():
            db.execute("SET LOCAL ROLE approval_ana")
            try:
                db.execute(
                    "INSERT INTO approval_app.requests (id, owner, title, state, revision, decided_by) VALUES (%s, %s, %s, 'pending', 1, '')",
                    (title, "approval_ana", title),
                )
                result["ana_insert"] = "ok"
            except psycopg.Error as error:
                result["ana_insert"] = (
                    f"{type(error).__name__} {error.sqlstate}: {error}".strip()
                )
        for person in PEOPLE:
            with db.transaction():
                db.execute(f"SET LOCAL ROLE {person}")
                rows = db.execute("SELECT title FROM approval_app.requests").fetchall()
                result[f"{person}_sees"] = [r[0] for r in rows]
        with db.transaction():
            db.execute("SET LOCAL ROLE approval_cam")
            try:
                done = db.execute(
                    "UPDATE approval_app.requests SET title = 'taken' WHERE title = %s RETURNING 1",
                    (title,),
                ).fetchall()
                result["cam_update_rows"] = len(done)
            except psycopg.Error as error:
                result["cam_update_rows"] = f"refused {error.sqlstate}"
    mine = result.get("approval_ana_sees")
    result["ok"] = (
        isinstance(mine, list)
        and title in mine
        and title not in result["approval_cam_sees"]
        and title in result["approval_ben_sees"]
        and result["cam_update_rows"] in (0, "refused 42501")
        and not result["login_flags"]["super"]
        and not result["login_flags"]["createrole"]
    )
    result["title"] = title
    print(json.dumps(result))


if __name__ == "__main__":
    main()
