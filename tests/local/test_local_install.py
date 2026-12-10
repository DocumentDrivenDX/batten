"""Prepared local installation (`batten tables-install`) pins its inputs."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest
from batten.umf_postgres.local import _local_install


def test_a_migration_that_differs_from_its_digest_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(*args: object, **kwargs: object) -> None:
        raise AssertionError("unpinned migration bytes reached the migration runtime")

    monkeypatch.setattr(
        _local_install, "describe_prepared_table_migration", unreachable
    )
    binding = b"{}"
    prepared = _local_install.PreparedLocalInstall(
        migration=b"fabricated altered migration",
        artifact_sha256=sha256(b"fabricated approved migration").hexdigest(),
        binding=binding,
        binding_sha256=sha256(binding).hexdigest(),
        approved_digest="0" * 64,
    )

    with pytest.raises(ValueError, match="prepared table artifact digest differs"):
        _local_install.install_local(
            tmp_path / "data", tmp_path / "model.json", {}, {}, {}, prepared
        )
    assert not (tmp_path / "data").exists()
