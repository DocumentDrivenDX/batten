from __future__ import annotations

import httpx2 as httpx
import psycopg
import pytest
from _databricks_place import Place, cohort, headers, place
from _stream import free_port, serving
from batten.hosting.databricks._server import DrainingServer
from pgsupport import q

pytestmark = pytest.mark.integration
__all__ = ["cohort", "place"]


async def test_the_standalone_host_answers_options_before_the_gate(
    place: Place,
) -> None:
    app = place.standalone(place.path / "audit")
    port = free_port()
    async with (
        serving(app, port, make=lambda c: DrainingServer(c, app.state.drain)),
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as http,
    ):
        for sent in ({}, headers("ana")):
            for path in ("/api/operations/submit", "/api/session", "/nowhere", "/"):
                found = await http.request("OPTIONS", path, headers=sent)
                assert (found.status_code, found.content) == (204, b""), path
        assert (await http.get("/api/session")).status_code == 403
    with psycopg.connect(
        place.server.conninfo("postgres", place.database), autocommit=True
    ) as db:
        rows = db.execute(
            q("SELECT operation FROM batten_store.audit_events")
        ).fetchall()
    assert ("identity:refused",) in rows
    assert rows.count(("identity:refused",)) == 1
    assert ("ingress:options",) in rows


async def test_the_standalone_host_answers_a_listed_preflight_itself(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = "https://reader.example.test"
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", listed)
    app = place.standalone(place.path / "audit")
    port = free_port()
    asked = {"origin": listed, "access-control-request-method": "GET"}
    async with (
        serving(app, port),
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as http,
    ):
        for path in ("/api/operations/submit", "/api/session", "/nowhere"):
            found = await http.request("OPTIONS", path, headers=asked)
            assert (found.status_code, found.content) == (204, b""), path
            assert found.headers["access-control-allow-origin"] == listed
            assert "access-control-allow-credentials" not in found.headers


def test_a_bad_cors_setting_stops_the_standalone_host_at_start(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATTEN_CORS_ORIGINS", "http://reader.example.test")
    with pytest.raises(ValueError, match="exact https origins"):
        place.standalone(place.path / "audit")
