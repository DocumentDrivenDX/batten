"""The opt-in wheel install serves GraphQL on the desk's PostgreSQL cluster."""

from __future__ import annotations

import json
import re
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
PAGE = (
    "query Page($after: String) { requests(first: "
    f"{PAGE_SIZE}, after: $after) {{"
    " edges { node { id } } pageInfo { hasNextPage endCursor } } }"
)
ONE = "query One($id: ID!) { request(id: $id) { id } }"
SUBMIT = (
    "mutation Submit($title: String!, $key: String!) {"
    " submitRequest(title: $title, invocationKey: $key) {"
    " status invocationKey durability } }"
)
MISSING = "f" * 32
_LINTEL_PROBE = "\n".join((
    "import importlib.metadata as meta",
    "names = {item.metadata['Name'] for item in meta.distributions()}",
    "wanted = {'lintel-api', 'novirhyza-batten-lintel',"
    " 'umf-access-generated-executor'}",
    "print('opted' if names & wanted else 'absent')",
    "import lintel, batten.lintel",
))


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


def test_a_dirty_pinned_checkout_is_refused(tmp_path: Path) -> None:
    from prepare_approval import at_commit

    repo = tmp_path / "quality-lintel"
    repo.mkdir()
    git = ["git", "-c", "user.email=test@example.com", "-c", "user.name=test"]

    def run(*args: str) -> None:
        subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)

    run("init")
    (repo / "pyproject.toml").write_text("name='lintel'\n")
    (repo / ".gitignore").write_text("build/\n")
    run("add", "pyproject.toml", ".gitignore")
    run("commit", "-m", "pin")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (repo / "build").mkdir()
    (repo / "build" / "out").write_text("ignored")
    assert at_commit(repo, head) is True
    assert at_commit(repo, "0" * 40) is False
    (repo / "pyproject.toml").write_text("name='changed'\n")
    with pytest.raises(SystemExit, match="quality-lintel"):
        at_commit(repo, head)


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
    assert "novirhyza-batten-local[lintel]==0.1.0a4" in approval
    assert "novirhyza-batten-local[lintel]==0.1.0a4" not in prepared


def _runtime(value: object) -> Path:
    if isinstance(value, str) and value:
        return Path(value)
    return RUNTIME


def _lintel_state(runtime: Path) -> tuple[int, str, bool]:
    if not runtime.is_file():
        return 1, f"{runtime} is not installed", False
    probe = subprocess.run(
        [str(runtime), "-I", "-c", _LINTEL_PROBE],
        check=False,
        capture_output=True,
        text=True,
    )
    detail = probe.stderr.strip() or probe.stdout.strip()
    return probe.returncode, detail, probe.stdout.startswith("opted")


def _require_lintel(runtime: Path, required: bool) -> None:
    code, detail, opted = _lintel_state(runtime)
    if code == 0:
        return
    if required or opted:
        pytest.fail(detail)
    pytest.skip("Lintel was left out of this runtime; run prepare_approval.py --lintel")


def test_lintel_is_required_only_when_opted_in_or_by_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        f"{__name__}._lintel_state", lambda _runtime: (1, "no module", False)
    )
    with pytest.raises(pytest.skip.Exception, match="left out"):
        _require_lintel(RUNTIME, False)
    monkeypatch.setattr(
        f"{__name__}._lintel_state", lambda _runtime: (1, "ImportError: broken", True)
    )
    with pytest.raises(pytest.fail.Exception, match="ImportError"):
        _require_lintel(RUNTIME, False)
    monkeypatch.setattr(
        f"{__name__}._lintel_state",
        lambda _runtime: (1, "ModuleNotFoundError: lintel", False),
    )
    with pytest.raises(pytest.fail.Exception, match="ModuleNotFoundError"):
        _require_lintel(RUNTIME, True)


def _port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _config(path: Path, port: int) -> None:
    path.write_text(
        f"port = {port}\nmax_concurrency = 4\ntimeout_seconds = 30.0\n"
        "max_body_bytes = 16384\nmax_sessions = 8\nsession_ttl_seconds = 600.0\n"
    )


def _command(runtime: Path) -> list[str]:
    return [str(runtime), "-I", "-m", "approval_desk.cli"]


def _cli(runtime: Path, args: list[str]) -> str:
    result = subprocess.run(
        [*_command(runtime), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )
    return result.stdout


def _socket_host(runtime: Path, data: Path) -> str:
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
        [str(runtime), "-I", "-c", script, str(data)],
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
    return _send(origin, cookie, "graphql", {"query": query, "variables": variables})


def _send(
    origin: str, cookie: str, path: str, payload: dict[str, object]
) -> tuple[int, dict[str, object]]:
    status, raw, _cookie = _request(
        origin + "/apps/approval-desk/api/" + path,
        payload,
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
        raise AssertionError(f"{path} {status} {raw[:240]!r}") from error
    assert isinstance(parsed, dict)
    body = parsed
    return status, body


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AssertionError(type(value).__name__)
    return value


def _pages(origin: str, cookie: str, api: bool) -> list[str]:
    """Every request ID in order, through the API or GraphQL."""
    found: list[str] = []
    cursor: object = None
    while True:
        if api:
            ask: dict[str, object] = {"inputs": {}, "cursor": cursor}
            _status, body = _send(origin, cookie, "operations/list", ask)
            page = _object(body["result"])
            rows, cursor = page["rows"], page["cursor"]
        else:
            status, body = _graphql(origin, cookie, PAGE, {"after": cursor})
            assert status == 200
            page = _object(_object(body["data"])["requests"])
            rows, info = page["edges"], _object(page["pageInfo"])
            cursor = info["endCursor"]
            assert info["hasNextPage"] is (cursor is not None)
        assert isinstance(rows, list)
        if cursor is not None:
            assert cursor and isinstance(cursor, str)
            assert len(rows) == (50 if api else PAGE_SIZE)
        found += [str(_object(row if api else row["node"])["id"]) for row in rows]
        if not cursor:
            return found


def _seed(origin: str, cookie: str, keys: range) -> set[str]:
    created: set[str] = set()
    for index in keys:
        key = f"{index:032x}"
        status, body = _graphql(
            origin, cookie, SUBMIT, {"title": f"row {index}", "key": key}
        )
        result = _object(_object(body["data"])["submitRequest"])
        applied = result["status"] == "applied" and result["durability"] == "committed"
        if status != 200 or not applied or result["invocationKey"] != key:
            raise AssertionError((status, result))
        created.add(
            uuid.uuid5(uuid.NAMESPACE_URL, "batten.approval.request/" + key).hex
        )
    return created


def _same_null(origin: str, cookie: str, hidden: str) -> None:
    status, concealed = _graphql(origin, cookie, ONE, {"id": hidden})
    missing_status, missing = _graphql(origin, cookie, ONE, {"id": MISSING})
    if status != 200 or missing_status != 200 or concealed != missing:
        raise AssertionError((status, missing_status))
    if _object(concealed["data"])["request"] is not None:
        raise AssertionError(concealed)


def _same_rows(origin: str, alex: str) -> None:
    casey = _login(origin, "casey")
    created = _seed(origin, alex, range(53)), _seed(origin, casey, range(53, 55))
    everyone = _login(origin, "blake"), created[0] | created[1]
    for cookie, ids in ((alex, created[0]), (casey, created[1]), everyone):
        rows = _pages(origin, cookie, True)
        assert rows == _pages(origin, cookie, False)
        assert (len(rows), set(rows)) == (len(ids), ids)
    hidden = _pages(origin, alex, False)[PAGE_SIZE]  # on the second page
    for row in (hidden, MISSING):
        ask: dict[str, object] = {"inputs": {"id": row}}
        status, body = _send(origin, casey, "operations/get", ask)
        assert (status, _object(body["result"])["rows"]) == (200, [])
    _same_null(origin, casey, hidden)
    both = PAGE.replace("{ requests", "{ kept: request(id: $id) { id } requests")
    both = both.replace("($after", "($id: ID!, $after")
    status, body = _graphql(origin, alex, both, {"id": hidden})
    assert (status, _object(body["data"])["kept"]) == (200, {"id": hidden})
    _status, body = _graphql(origin, alex, both, {"id": hidden, "after": "x"})
    assert body["data"] is None and str(body["errors"]).count("message") == 1
    for key, known in ((f"{0:032x}", 200), (MISSING, 202)):
        look: dict[str, object] = {
            "inputs": {"title": "row 0"},
            "key": key,
            "phase": "observe",
        }
        assert _send(origin, alex, "operations/submit", look)[0] == known


def _page_queries(origin: str, cookie: str) -> None:
    """Send exactly the query texts and digest found in the page's installed script."""
    found: list[str] = []
    for name in ("requests.html", "requests.js"):
        url = f"{origin}/apps/approval-desk/assets/{name}"
        with urllib.request.urlopen(url, timeout=30) as served:
            found.append(served.read().decode())
    page, script = found
    assert 'src="./requests.js"' in page
    assert "relay-runtime" not in script and "mutation" not in script
    assert re.findall(r'schemaDigest = "([0-9a-f]+)"', script) == [API_DIGEST]
    texts = re.findall(r'"?text"?: `(query [^`]+)`', script)
    queries = {text.split("(")[0]: text for text in texts}
    assert set(queries) == {
        "query documentsRequestsQuery",
        "query documentsRequestQuery",
    }
    many, one = (
        queries[f"query documents{name}Query"] for name in ("Requests", "Request")
    )
    status, body = _graphql(origin, cookie, many, {"first": 10, "after": None})
    edges = _object(_object(body["data"])["requests"])["edges"]
    assert status == 200 and isinstance(edges, list) and len(edges) == 10
    row = _object(edges[0]["node"])
    assert set(row) == {"id", "owner", "title", "state", "revision", "decidedBy"}
    assert _graphql(origin, cookie, one, {"id": row["id"]})[1] == {
        "data": {"request": row}
    }


@pytest.mark.integration
def test_installed_graphql_reads_two_pages_on_a_unix_socket(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    runtime = _runtime(request.config.getoption("--approval-runtime"))
    _require_lintel(runtime, request.config.getoption("--require-lintel") is True)
    data = tmp_path / "approval"
    config = tmp_path / "local.toml"
    port = _port()
    _config(config, port)
    _cli(runtime, ["init", "--data", str(data), "--config", str(config)])
    assert _socket_host(runtime, data).startswith("/")
    origin = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    handle = log.open("wb")
    process = subprocess.Popen(
        [*_command(runtime), "serve", "--data", str(data), "--config", str(config)],
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait(origin, log)
        alex = _login(origin, "alex")
        _same_rows(origin, alex)
        _page_queries(origin, alex)
    finally:
        process.terminate()
        process.wait(timeout=60)
        handle.close()
