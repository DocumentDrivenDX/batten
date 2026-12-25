from __future__ import annotations

import re
from pathlib import Path

import pytest
from batten.hosting.databricks import _permissions_cli as cli
from batten.hosting.local.artifacts import ArgumentParser

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "packages/batten-local/src/batten/hosting"

DOCUMENTED = [
    ["list", "--application", "a", "--status", "pending", "--unenforced"],
    ["approve", "r1", "--as", "user:x@example.com", "--note", "n", "--expires", "e"],
    ["reject", "r1", "--as", "user:x@example.com", "--note", "n", "--expires", "e"],
    [
        "approve-release",
        "b.bab",
        "d",
        "--as",
        "user:x@example.com",
        "--expect",
        "e.json",
        "--resource",
        "r",
        "--note",
        "n",
        "--dry-run",
    ],
    ["revoke", "g1", "--as", "user:x@example.com", "--reason", "why"],
    ["check", "--manifest", "m.json", "--application", "a", "--resource", "r"],
    ["orphans", "--live-applications", "l.json"],
    ["prune", "--application", "a", "--as", "user:x@example.com", "--reason", "why"],
]
SHORTENED = [
    ["approve", "r1", "--a", "user:x@example.com"],
    ["approve", "r1", "--as", "user:x@example.com", "--no", "n"],
    ["reject", "r1", "--a", "user:x@example.com"],
    ["revoke", "g1", "--a", "user:x@example.com", "--reason", "why"],
    ["revoke", "g1", "--as", "user:x@example.com", "--rea", "why"],
    ["approve-release", "b", "d", "--as", "user:x@example.com", "--exp", "e.json"],
    [
        "approve-release",
        "b",
        "d",
        "--as",
        "user:x@example.com",
        "--expect",
        "e",
        "--dry",
    ],
    ["list", "--appl", "a"],
    ["list", "--unenf"],
    ["--sch", "s", "list"],
    ["--ledg", "l", "list"],
]


@pytest.mark.parametrize("argv", DOCUMENTED, ids=lambda argv: argv[0])
def test_every_documented_option_is_accepted(argv: list[str]) -> None:
    assert cli.parser().parse_args(argv).command == argv[0]


@pytest.mark.parametrize("argv", SHORTENED, ids=lambda argv: " ".join(argv))
def test_a_shortened_option_is_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        cli.parser().parse_args(argv)
    assert refused.value.code == 2


def test_the_top_level_options_are_accepted_in_full() -> None:
    args = cli.parser().parse_args(["--schema", "s", "--ledger", "l", "list"])
    assert (args.schema, args.ledger) == ("s", "l")


def test_the_shared_parser_gives_its_subcommands_the_same_rule() -> None:
    top = ArgumentParser()
    sub = top.add_subparsers(dest="command").add_parser("go")
    sub.add_argument("--verbose", action="store_true")
    assert top.parse_args(["go", "--verbose"]).verbose is True
    with pytest.raises(SystemExit):
        top.parse_args(["go", "--verb"])


def test_no_command_builds_its_own_argparse_parser() -> None:
    commands = [
        *SOURCES.rglob("*.py"),
        ROOT / "examples/approval-desk/src/approval_desk/cli.py",
        ROOT / "scripts/prepare_databricks_app.py",
    ]
    own = [
        str(path.relative_to(ROOT))
        for path in commands
        if path.name != "_arguments.py"
        and re.search(
            r"argparse\.ArgumentParser\(|from argparse import[^\n]*\bArgumentParser\b",
            path.read_text(),
        )
    ]
    assert own == []


@pytest.mark.parametrize(
    "path",
    [
        "examples/approval-desk/src/approval_desk/cli.py",
        "scripts/prepare_databricks_app.py",
    ],
)
def test_the_other_commands_people_run_use_the_shared_parser(path: str) -> None:
    text = (ROOT / path).read_text()
    assert "batten.hosting.local.artifacts import" in text
    assert "parser = ArgumentParser(" in text


@pytest.mark.parametrize(
    "person", ["user:ana @example.com", "user:ana\t@example.com", "user:", "ana"]
)
def test_as_must_be_a_whole_principal(person: str) -> None:
    with pytest.raises(ValueError, match="--as must name a person"):
        cli.operator(person)
    assert cli.operator("user:Ana@Example.com").subject == "user:Ana@Example.com"
