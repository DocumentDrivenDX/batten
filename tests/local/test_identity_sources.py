from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from batten.asgi import LocalIdentities
from batten.hosting.databricks import _deployment, _platforms
from batten.hosting.databricks._apps_headers import AppsHeaders, apps_token
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._platforms import (
    APPS_PLATFORM,
    process_platform,
    start_as,
)
from batten.hosting.databricks.apps import launch, run
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.local._cookie import CookieSource
from batten.hosting.sources import SignedIn
from batten.lakebase import read_secret
from starlette.requests import Request
from test_databricks_jobs_deployment import build, identities

PEOPLE = {"alex": {"name": "Alex"}}


def request(*pairs: tuple[str, str]) -> Request:
    headers = [(k.encode(), v.encode()) for k, v in pairs]
    return Request({"type": "http", "headers": headers})


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    return load(directory, archive, approval)


EMAIL = ("x-forwarded-email", "person@example.org")
USER = ("x-forwarded-user", "123@456")


@pytest.mark.parametrize(
    ("pairs", "reason"),
    [
        ((), "absent"),
        ((EMAIL, EMAIL, USER), "ambiguous"),
        ((EMAIL,), "ambiguous"),
        ((("x-forwarded-email", "person@example.org\x01"), USER), "malformed"),
        ((("x-forwarded-email", "a" * 300), USER), "malformed"),
    ],
)
async def test_the_apps_source_gives_the_reasons_it_gave_before(
    pairs: tuple[tuple[str, str], ...], reason: str
) -> None:
    assert await AppsHeaders().identify(request(*pairs)) == reason


async def test_the_apps_source_says_who_the_platform_vouches_for() -> None:
    found = await AppsHeaders().identify(request(EMAIL, USER, ("x-other", "1")))
    assert found == SignedIn(
        "databricks.apps", "123@456", "123@456", None, "person@example.org"
    )
    assert await AppsHeaders().still_signed_in("123@456")
    assert AppsHeaders().ready() and AppsHeaders().sign_in is None
    assert list(AppsHeaders().routes()) == []


def test_the_forwarded_token_is_not_carried_by_the_source() -> None:
    assert "token" not in SignedIn.__dataclass_fields__
    assert apps_token(request(("x-forwarded-access-token", "tok"))) == "tok"
    assert apps_token(request()) is None


async def test_the_host_maps_a_signed_in_person_to_an_actor_or_a_reason(
    deployment: Deployment,
) -> None:
    identity = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    found = await identity.identify(request(EMAIL, USER))
    assert (found.subject, found.session) == ("user:person@example.org", "123@456")
    cases = {
        "unknown": (("x-forwarded-email", "stranger@example.org"), USER),
        "mismatch": (EMAIL, ("x-forwarded-user", "987@456")),
        "absent": (),
    }
    for reason, pairs in cases.items():
        assert await identity.identify(request(*pairs)) == reason


def test_the_entry_point_names_the_platform_and_the_deployment_must_agree(
    deployment: Deployment,
) -> None:
    DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    other = replace(APPS_PLATFORM, name="container")
    with pytest.raises(ValueError, match="another host platform"):
        DatabricksIdentities(deployment, platform=other)


def test_a_host_document_without_a_platform_is_refused(tmp_path: Path) -> None:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    assert load(directory, archive, approval).platform == "apps"
    host = directory / "host.umf.json"
    host.write_text(host.read_text().replace('"platform": "apps",', ""))
    with pytest.raises(ValueError):
        load(directory, archive, approval)


async def test_the_local_source_resolves_the_fixture_people() -> None:
    people = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60)
    source = CookieSource(people)
    cookie = people.login("alex")
    assert cookie is not None
    signed = request(("cookie", f"batten_local={cookie}"))
    found = await source.identify(signed)
    assert found == SignedIn("batten.local", "alex", cookie)
    assert source.actor(signed) == people.resolve(cookie)
    assert await source.still_signed_in(cookie)
    assert source.ready() and source.sign_in is None
    assert await source.identify(request()) == "no_session"
    assert (
        await source.identify(request(("cookie", "batten_local=nope"))) == "no_session"
    )
    people.logout(cookie)
    assert not await source.still_signed_in(cookie)
    assert source.actor(signed) is None


def test_a_secret_comes_from_a_variable_or_a_mounted_file(tmp_path: Path) -> None:
    mounted = tmp_path / "secret"
    mounted.write_text("from-file\n")
    assert read_secret("S", {"S": "from-env"}) == "from-env"
    assert read_secret("S", {"S_FILE": str(mounted)}) == "from-file"
    assert read_secret("S", {}) is None
    with pytest.raises(ValueError, match="both set"):
        read_secret("S", {"S": "x", "S_FILE": str(mounted)})
    with pytest.raises(ValueError, match="cannot be read"):
        read_secret("S", {"S_FILE": str(tmp_path / "missing")})


def test_a_process_names_its_platform_once_and_has_no_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_platforms, "_STARTED", [])
    with pytest.raises(ValueError, match="no launcher"):
        process_platform()
    start_as(APPS_PLATFORM)
    assert process_platform() is APPS_PLATFORM
    with pytest.raises(ValueError, match="already set"):
        start_as(replace(APPS_PLATFORM, name="container"))


def test_the_apps_launcher_runs_a_script_and_a_module_as_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_platforms, "_STARTED", [])
    script = tmp_path / "entry.py"
    script.write_text(
        "import sys\nfrom batten.hosting.databricks._platforms import process_platform\n"
        "assert __name__ == '__main__' and sys.argv[1:] == ['x']\n"
        "assert process_platform().name == 'apps'\n"
        "open(sys.argv[1] + '.done', 'w').close()\n"
    )
    monkeypatch.chdir(tmp_path)
    launch([str(script), "x"])
    assert (tmp_path / "x.done").exists()
    ran: list[str] = []
    run(lambda: ran.append(process_platform().name))
    assert ran == ["apps"]


def test_the_pinned_sdk_offers_the_credential_strategies_the_record_names() -> None:
    from databricks.sdk import credentials_provider as sdk

    assert sdk.oauth_service_principal.auth_type() == "oauth-m2m"
    assert sdk.env_oidc.auth_type() == "env-oidc"
    assert sdk.file_oidc.auth_type() == "file-oidc"
    assert sdk.azure_cli.auth_type() == "azure-cli"
    offered = [p.auth_type() for p in sdk.DefaultCredentials()._auth_providers]
    assert {"oauth-m2m", "env-oidc", "file-oidc", "azure-cli"} <= set(offered)
    assert not [name for name in offered if "managed" in name or "msi" in name]


def test_no_identity_class_has_a_default_platform() -> None:
    import inspect

    from batten.hosting.databricks.identity import (
        DatabricksIdentities,
        DatabricksPersonIdentities,
    )

    for cls in (DatabricksIdentities, DatabricksPersonIdentities):
        assert inspect.signature(cls).parameters["platform"].default is inspect._empty


def test_an_embedded_host_does_not_start_without_a_launcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from batten.hosting.databricks.embedded import EmbeddedHost

    monkeypatch.setattr(_platforms, "_STARTED", [])
    with pytest.raises(ValueError, match="no launcher named the host platform"):
        EmbeddedHost.from_environment(
            Path("missing-bundle"), Path("missing-deployment")
        )


def test_a_host_builds_its_workspace_client_from_the_service_principal_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from batten.lakebase import _workspace

    built: list[dict[str, object]] = []

    class Client:
        def __init__(self, **given: object) -> None:
            built.append(given)

    monkeypatch.setattr("databricks.sdk.WorkspaceClient", Client)
    monkeypatch.setattr(_workspace, "_HOST", [])
    for name in ("DATABRICKS_HOST", "DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATABRICKS_CLIENT_SECRET_FILE", raising=False)
    monkeypatch.setenv("DATABRICKS_TOKEN", "fabricated-token")
    _workspace.workspace_client()
    assert built == [{}]
    _workspace.serve_as_service_principal()
    with pytest.raises(ValueError, match="DATABRICKS_HOST"):
        _workspace.workspace_client()
    monkeypatch.setenv("DATABRICKS_HOST", "workspace.example.invalid")
    monkeypatch.setenv("DATABRICKS_CLIENT_ID", "fabricated-client")
    with pytest.raises(ValueError, match="DATABRICKS_CLIENT_SECRET"):
        _workspace.workspace_client()
    monkeypatch.setenv("DATABRICKS_CLIENT_SECRET", "fabricated-secret")
    _workspace.workspace_client()
    assert built[-1] == {
        "host": "workspace.example.invalid",
        "client_id": "fabricated-client",
        "client_secret": "fabricated-secret",
        "auth_type": "oauth-m2m",
    }
