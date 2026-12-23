from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from batten.capabilities import permission_drafts
from batten.capabilities.compose import LateGate
from batten.chromium import ChromiumConfig, SourceConfig
from batten.contracts import ArtifactRef, Execution, Observations
from batten.governed import Credentials
from batten.hosting.databricks import _capabilities
from batten.hosting.databricks._browser import BrowserOperator
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    compose_capabilities,
)
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.permissions import Draft, Store

SOURCE = "shot"
HOSTS = ("zeta.example.com", "alpha.example.com", "mid.example.com")
UNUSED = object()


class _Submitted(Exception):
    """Raised once the host's ledger submit is captured, so composition stops there."""


class _RecordingLedger:
    """Stands in for the permissions ledger and captures what the host submits."""

    def __init__(self) -> None:
        self.submitted: tuple[Draft, ...] = ()

    async def submit(
        self,
        application: str,
        revision: str,
        digest: str,
        drafts: tuple[Draft, ...],
        **kwargs: object,
    ) -> tuple[()]:
        self.submitted = drafts
        return ()

    async def grants(self, *args: object, **kwargs: object) -> None:
        raise _Submitted()


def _deployment() -> Deployment:
    return Deployment(
        artifact=ArtifactRef(id="app", digest="rev-1"),
        command=None,
        operation_names=(),
        identities={},
        source=b"",
        worker=b"",
        renderer={},
        title="t",
        resource="res",
        ddl=(),
        settings={"browser": {"sources": [{"id": SOURCE}]}},
        hooks=(),
        stores=StoresPlan(schema="batten_store", components=("identity",)),
    )


@pytest.fixture
def recording_ledger(monkeypatch: pytest.MonkeyPatch) -> _RecordingLedger:
    ledger = _RecordingLedger()
    monkeypatch.setattr(_capabilities, "Ledger", lambda store, policy: ledger)
    return ledger


async def test_the_databricks_submit_path_persists_the_browsers_bound_hosts(
    recording_ledger: _RecordingLedger,
) -> None:
    bindings = DatabricksBindings(
        ledger=cast(Store, SimpleNamespace(durable=True)),
        browser=BrowserOperator(
            chromium=ChromiumConfig(
                sources={
                    SOURCE: SourceConfig(sandbox="", hosts=HOSTS, approved_by="ops")
                },
                own_hosts=("app.example.com",),
            )
        ),
    )
    with pytest.raises(_Submitted):
        await compose_capabilities(
            _deployment(),
            bindings,
            cast(Credentials, UNUSED),
            cast(Observations, UNUSED),
            cast(Execution, UNUSED),
            cast(LateGate, UNUSED),
        )

    (draft,) = recording_ledger.submitted
    assert draft.key == f"browser/source/{SOURCE}"
    assert draft.params["hosts"] == sorted(HOSTS)
    assert draft.params["connection"] is None


def test_a_caller_with_no_browser_binding_gets_an_empty_host_list() -> None:
    settings = {"browser": {"sources": [{"id": SOURCE}]}}
    (draft,) = permission_drafts(settings)
    assert draft.key == f"browser/source/{SOURCE}"
    assert draft.params["hosts"] == []
