"""The opt-in wheel install serves GraphQL on the desk's PostgreSQL cluster."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest
from approval_desk.exposure import API_DIGEST
from approval_desk.operations import PAGE_SIZE

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / ".cache/approval-runtime/bin/python"
CLI = [str(RUNTIME), "-I", "-m", "approval_desk.cli"]
PAGE = (
    "query Page($after: String) { requests(first: "
    f"{PAGE_SIZE}, after: $after) {{"
    " edges { node { id } } pageInfo { hasNextPage endCursor } } }"
)
ONE = "query One($id: ID!) { request(id: $id) { id } }"
MISSING = "f" * 32


def _checkout_refs(workflow: str) -> dict[str, str]:
    refs: dict[str, str] = {}
    repository = ""
    for line in workflow.splitlines():
        stripped = line.strip()
        if stripped.startswith("repository:"):
            repository = stripped.removeprefix("repository:").strip()
        elif repository and stripped.startswith("ref:"):
            refs[repository] = stripped.removeprefix("ref:").strip()
            repository = ""
    return refs


def test_the_pinned_commits_match_ci() -> None:
    from prepare_approval import LINTEL_COMMIT, UMF_COMMIT

    refs = _checkout_refs((ROOT / ".github/workflows/ci.yml").read_text())
    assert refs.get("DocumentDrivenDX/lintel") == LINTEL_COMMIT
    assert refs.get("DocumentDrivenDX/umf") == UMF_COMMIT


def test_the_default_install_leaves_lintel_out() -> None:
    from prepare_approval import PACKAGES, arguments

    assert "batten-lintel" not in PACKAGES
    assert arguments([]).lintel is False
    assert arguments(["--lintel"]).lintel is True


def test_lintel_packages_come_from_the_local_wheels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import prepare_approval

    source = Path(prepare_approval.__file__).read_text()
    assert "pypi.org" not in source
    assert "def published" not in source
    assert "urllib" not in source
    checkouts: list[tuple[str, str]] = []
    commands: list[list[str]] = []
    names = {
        "quality-lintel": "lintel_api-0.1.0a8-py3-none-any.whl",
        "umf_access_generated_executor": (
            "umf_access_generated_executor-0.1.0a11-py3-none-any.whl"
        ),
    }

    def checkout(url: str, commit: str, dest: Path) -> None:
        checkouts.append((url, commit))

    def build(root: Path, project: Path, wheels: Path) -> Path:
        filename = names.get(project.name, f"{project.name}-0-py3-none-any.whl")
        return wheels / filename

    def run(args: list[str], cwd: Path) -> None:
        commands.append(args)

    monkeypatch.setattr(prepare_approval, "assets", lambda root: None)
    monkeypatch.setattr(prepare_approval, "constraints", lambda root, path: None)
    monkeypatch.setattr(prepare_approval, "checkout", checkout)
    monkeypatch.setattr(prepare_approval, "build", build)
    monkeypatch.setattr(prepare_approval, "run", run)
    monkeypatch.setattr(sys, "argv", ["prepare_approval.py", "--lintel"])
    prepare_approval.main()
    assert checkouts == [
        ("https://github.com/DocumentDrivenDX/lintel", prepare_approval.LINTEL_COMMIT),
        ("https://github.com/DocumentDrivenDX/umf", prepare_approval.UMF_COMMIT),
    ]
    installs = [cmd for cmd in commands if cmd[:3] == ["uv", "pip", "install"]]
    approval = next(
        cmd for cmd in installs if "approval-runtime" in cmd[cmd.index("--python") + 1]
    )
    prepared = next(
        cmd for cmd in installs if "prepared-runtime" in cmd[cmd.index("--python") + 1]
    )
    lintel = "lintel_api-0.1.0a8-py3-none-any.whl"
    executor = "umf_access_generated_executor-0.1.0a11-py3-none-any.whl"
    assert any(item.endswith(lintel) for item in approval)
    assert any(item.endswith(executor) for item in approval)
    assert not any(
        item.endswith(lintel) or item.endswith(executor) for item in prepared
    )
    text = " ".join(approval)
    assert "lintel-api==" not in text
    assert "umf-access-generated-executor==" not in text
    assert "pypi.org" not in text
    assert "novirhyza-batten-local[lintel]==0.1.0a3" in approval
    assert "novirhyza-batten-local[lintel]==0.1.0a3" not in prepared


def _lintel_installed() -> bool:
    if not RUNTIME.is_file():
        return False
    probe = subprocess.run(
        [str(RUNTIME), "-I", "-c", "import lintel, batten.lintel"],
        check=False,
        capture_output=True,
    )
    return probe.returncode == 0


def _require_lintel() -> None:
    if not _lintel_installed():
        pytest.fail("prepare_approval.py --lintel has not been run")


def test_a_missing_lintel_install_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{__name__}._lintel_installed", lambda: False)
    with pytest.raises(pytest.fail.Exception, match="--lintel"):
        _require_lintel()


def _port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _config(path: Path, port: int) -> None:
    path.write_text(
        f"port = {port}\nmax_concurrency = 4\ntimeout_seconds = 30.0\n"
        "max_body_bytes = 16384\nmax_sessions = 8\nsession_ttl_seconds = 60.0\n"
    )


def _cli(args: list[str]) -> str:
    result = subprocess.run(
        [*CLI, *args], check=True, capture_output=True, text=True, timeout=180
    )
    return result.stdout


def _submit(data: Path, config: Path, key: str, title: str) -> None:
    outcome = json.loads(
        _cli([
            "call",
            "--data",
            str(data),
            "--config",
            str(config),
            "--actor",
            "alex",
            "--operation",
            "submit",
            "--inputs",
            json.dumps({"title": title}),
            "--key",
            key,
        ])
    )
    assert outcome["status"] == "succeeded"


def _socket_host(data: Path) -> str:
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from pgserver.postgres_server import get_server\n"
        "from psycopg.conninfo import conninfo_to_dict\n"
        "server = get_server(Path(sys.argv[1]) / 'pgdata', cleanup_mode='stop')\n"
        "try:\n"
        "    print(conninfo_to_dict(server.get_uri()).get('host', ''))\n"
        "finally:\n"
        "    server.cleanup()\n"
    )
    result = subprocess.run(
        [str(RUNTIME), "-I", "-c", script, str(data)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result.stdout.strip()


def _request(
    url: str, payload: dict[str, object] | None, headers: dict[str, str]
) -> tuple[int, bytes, str]:
    raw = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return (
                response.status,
                response.read(),
                response.headers.get("Set-Cookie", ""),
            )
    except urllib.error.HTTPError as error:
        return error.code, error.read(), ""


def _wait(origin: str, log: Path) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(origin + "/", timeout=5) as page:
                if b"Approval desk" in page.read():
                    return
        except OSError:
            time.sleep(0.5)
    raise AssertionError(log.read_text(errors="replace")[-2000:])


def _login(origin: str, actor: str) -> str:
    status, _body, header = _request(
        origin + "/apps/approval-desk/api/local-session",
        {"actor": actor},
        {
            "content-type": "application/json",
            "origin": origin,
            "host": origin.removeprefix("http://"),
        },
    )
    assert status == 200
    assert header.startswith("batten_local=")
    return header.split(";", 1)[0]


def _graphql(
    origin: str, cookie: str, query: str, variables: dict[str, object]
) -> tuple[int, dict[str, object]]:
    status, raw, _cookie = _request(
        origin + "/apps/approval-desk/graphql/",
        {"query": query, "variables": variables},
        {
            "content-type": "application/json",
            "origin": origin,
            "host": origin.removeprefix("http://"),
            "cookie": cookie,
            "x-lintel-api": API_DIGEST,
        },
    )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AssertionError(f"graphql {status} {raw[:240]!r}") from error
    assert isinstance(parsed, dict)
    body = parsed
    return status, body


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AssertionError(type(value).__name__)
    return value


def _ids(page: dict[str, object]) -> set[str]:
    edges = page["edges"]
    if not isinstance(edges, list):
        raise AssertionError(type(edges).__name__)
    found: set[str] = set()
    for edge in edges:
        row_id = _object(_object(edge)["node"])["id"]
        if not isinstance(row_id, str):
            raise AssertionError(type(row_id).__name__)
        found.add(row_id)
    return found


def _past(origin: str, cookie: str, created: set[str]) -> str:
    status, first = _graphql(origin, cookie, PAGE, {"after": None})
    page = _object(_object(first["data"])["requests"])
    seen = _ids(page)
    info = _object(page["pageInfo"])
    token = info["endCursor"]
    if status != 200 or len(seen) != PAGE_SIZE or info["hasNextPage"] is not True:
        raise AssertionError((status, len(seen), info))
    if not isinstance(token, str) or not token or not seen <= created:
        raise AssertionError(token)
    status, second = _graphql(origin, cookie, PAGE, {"after": token})
    later = _object(_object(second["data"])["requests"])
    past = _ids(later) - seen
    if status != 200 or len(past) != 1 or not past <= created:
        raise AssertionError((status, past))
    return next(iter(past))


def _same_null(origin: str, cookie: str, hidden: str) -> None:
    status, concealed = _graphql(origin, cookie, ONE, {"id": hidden})
    missing_status, missing = _graphql(origin, cookie, ONE, {"id": MISSING})
    if status != 200 or missing_status != 200 or concealed != missing:
        raise AssertionError((status, missing_status))
    if _object(concealed["data"])["request"] is not None:
        raise AssertionError(concealed)


@pytest.mark.integration
def test_installed_graphql_reads_two_pages_on_a_unix_socket(tmp_path: Path) -> None:
    _require_lintel()
    data = tmp_path / "approval"
    config = tmp_path / "local.toml"
    port = _port()
    _config(config, port)
    _cli(["init", "--data", str(data), "--config", str(config)])
    assert _socket_host(data).startswith("/")
    created = set()
    for index in range(PAGE_SIZE + 1):
        key = f"{index:032x}"
        _submit(data, config, key, f"row {index}")
        created.add(
            uuid.uuid5(uuid.NAMESPACE_URL, "batten.approval.request/" + key).hex
        )
    assert MISSING not in created
    origin = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    handle = log.open("wb")
    process = subprocess.Popen(
        [*CLI, "serve", "--data", str(data), "--config", str(config)],
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait(origin, log)
        alex = _login(origin, "alex")
        past = _past(origin, alex, created)
        status, found = _graphql(origin, alex, ONE, {"id": past})
        row_id = _object(_object(found["data"])["request"])["id"]
        if status != 200 or row_id != past:
            raise AssertionError((status, row_id))
        _same_null(origin, _login(origin, "casey"), past)
    finally:
        process.terminate()
        process.wait(timeout=60)
        handle.close()
