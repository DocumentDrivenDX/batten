import asyncio
import copy
import pickle
import traceback
from types import SimpleNamespace

import pytest
from batten.secrets import (
    Secret,
    SecretsError,
    create_secrets,
    parse_requirements,
    resolve,
)
from batten.secrets.cloudflare import CloudflareSecretSource
from batten.secrets.file import FileSecretSource

VALUE = "fabricated-token-value"


class Memory:
    def __init__(self, values, fail=False):
        self.values, self.fail, self.reads = values, fail, []

    async def read(self, key):
        self.reads.append(key)
        if self.fail:
            raise RuntimeError("/vault/secret/path leaked")
        return self.values.get(key)


class Audit:
    def __init__(self, deny=False):
        self.events, self.deny = [], deny

    async def check(self, purpose):
        if self.deny:
            raise SecretsError("permission_denied", purpose)

    async def observe(self, purpose, outcome):
        self.events.append((purpose, outcome))


class Context:
    def __init__(self, secrets):
        self._secrets = secrets

    def secrets(self):
        return self._secrets


def requirements():
    return parse_requirements([{"purpose": "crm-api", "description": "CRM token"}])


def test_secret_never_prints_or_pickles():
    secret = Secret("crm-api", VALUE)
    for text in (repr(secret), str(secret), f"{secret}", f"{secret!r}", format(secret)):
        assert VALUE not in text
    for action in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            action(secret)
    assert secret.reveal() == VALUE


async def test_resolves_declared_purpose_and_audits_without_value():
    audit = Audit()
    secrets = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({"crm": VALUE}), audit
    )
    secret = await resolve(Context(secrets), "crm-api")
    assert secret.reveal() == VALUE
    assert audit.events == [("crm-api", "resolved")]
    assert VALUE not in repr(audit.events)


async def test_undeclared_purpose_does_not_consult_the_source():
    source = Memory({"crm": VALUE})
    audit = Audit()
    secrets = create_secrets(requirements(), {"crm-api": "crm"}, source, audit)
    with pytest.raises(SecretsError) as error:
        await secrets.resolve("other")
    assert error.value.code == "unknown_secret_purpose"
    assert error.value.purpose == "other"
    assert source.reads == []
    assert audit.events == [("other", "unknown_secret_purpose")]

    audit.events.clear()
    with pytest.raises(SecretsError) as bad:
        await secrets.resolve("BAD /secret/value\r\n")
    assert bad.value.code == "unknown_secret_purpose"
    assert bad.value.purpose == "-"
    assert source.reads == []
    assert audit.events == [("-", "unknown_secret_purpose")]
    assert "BAD" not in str(bad.value) and "secret/value" not in str(bad.value)
    assert "BAD" not in repr(audit.events) and "secret/value" not in repr(audit.events)

    failing = create_secrets(requirements(), {"crm-api": "crm"}, source, FailingAudit())
    with pytest.raises(SecretsError) as refused:
        await failing.resolve("other")
    assert refused.value.code == "unknown_secret_purpose"
    assert refused.value.purpose == "other"
    assert source.reads == []


async def test_source_failure_reports_purpose_only():
    secrets = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({}, fail=True), Audit()
    )
    with pytest.raises(SecretsError) as error:
        await secrets.resolve("crm-api")
    assert error.value.code == "secret_unavailable"
    assert "vault" not in str(error.value)


async def test_missing_value_and_denied_actor():
    audit = Audit()
    secrets = create_secrets(requirements(), {"crm-api": "crm"}, Memory({}), audit)
    with pytest.raises(SecretsError, match="secret_unavailable"):
        await secrets.resolve("crm-api")
    denied = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({"crm": VALUE}), Audit(deny=True)
    )
    with pytest.raises(SecretsError, match="permission_denied"):
        await denied.resolve("crm-api")
    assert audit.events == [("crm-api", "secret_unavailable")]


class FailingAudit:
    def __init__(self, deny=False):
        self.deny = deny

    async def check(self, purpose):
        if self.deny:
            raise SecretsError("permission_denied", purpose)

    async def observe(self, purpose, outcome):
        raise RuntimeError("audit sink failed /internal/path")


def _resolver_frames_are_clean(exc: BaseException) -> None:
    seen: list[BaseException | None] = [exc, exc.__context__]
    for item in seen:
        tb = None if item is None else item.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_filename.endswith("_resolver.py"):
                assert VALUE not in repr(tb.tb_frame.f_locals)
                assert not any(
                    isinstance(v, Secret) or v == VALUE
                    for v in tb.tb_frame.f_locals.values()
                )
            tb = tb.tb_next


async def test_capture_failure_returns_audit_unavailable_without_secret():
    secrets = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({"crm": VALUE}), FailingAudit()
    )
    with pytest.raises(SecretsError) as error:
        await secrets.resolve("crm-api")
    assert error.value.code == "audit_unavailable"
    assert error.value.purpose == "crm-api"
    shown = "".join(traceback.format_exception(error.value))
    captured = "".join(
        traceback.TracebackException.from_exception(
            error.value, capture_locals=True
        ).format()
    )
    assert VALUE not in str(error.value)
    assert VALUE not in shown
    assert VALUE not in captured
    assert "audit sink failed" not in shown
    assert "/internal/path" not in shown
    _resolver_frames_are_clean(error.value)


async def test_cancelled_capture_clears_secret_from_resolver_frames():
    class CancellingAudit:
        async def check(self, purpose):
            return None

        async def observe(self, purpose, outcome):
            raise asyncio.CancelledError()

    secrets = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({"crm": VALUE}), CancellingAudit()
    )
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await secrets.resolve("crm-api")
    _resolver_frames_are_clean(cancelled.value)


async def test_refused_resolution_stays_refused_when_capture_fails():
    source = Memory({"crm": VALUE})
    denied = create_secrets(
        requirements(), {"crm-api": "crm"}, source, FailingAudit(deny=True)
    )
    with pytest.raises(SecretsError) as error:
        await denied.resolve("crm-api")
    assert error.value.code == "permission_denied"
    assert source.reads == []
    assert VALUE not in "".join(traceback.format_exception(error.value))

    missing = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({}), FailingAudit()
    )
    with pytest.raises(SecretsError) as error:
        await missing.resolve("crm-api")
    assert error.value.code == "secret_unavailable"

    failing = create_secrets(
        requirements(), {"crm-api": "crm"}, Memory({}, fail=True), FailingAudit()
    )
    with pytest.raises(SecretsError) as error:
        await failing.resolve("crm-api")
    assert error.value.code == "secret_unavailable"
    assert "vault" not in "".join(traceback.format_exception(error.value))


def test_admission_refuses_missing_binding_and_unknown_binding():
    with pytest.raises(SecretsError, match="capability_unavailable"):
        create_secrets(requirements(), {}, Memory({}))
    with pytest.raises(SecretsError, match="unknown_secret_purpose"):
        create_secrets(requirements(), {"crm-api": "a", "stray": "b"}, Memory({}))
    optional = parse_requirements([
        {"purpose": "crm-api", "description": "x", "required": False}
    ])
    assert create_secrets(optional, {}, Memory({})) is not None


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        [{"purpose": "Crm", "description": "x"}],
        [{"purpose": "a", "description": ""}],
        [{"purpose": "a", "description": "x", "extra": 1}],
        [{"purpose": "a", "description": "x", "required": "yes"}],
        [{"purpose": "a", "description": "x"}, {"purpose": "a", "description": "y"}],
    ],
)
def test_requirements_validate(bad):
    with pytest.raises(SecretsError, match="invalid_requirement"):
        parse_requirements(bad)


async def test_file_source_reads_only_inside_its_directory(tmp_path):
    (tmp_path / "crm").write_text(VALUE + "\n")
    outside = tmp_path.parent / "outside-secret"
    outside.write_text("no")
    (tmp_path / "link").symlink_to(outside)
    source = FileSecretSource(tmp_path)
    assert await source.read("crm") == VALUE
    assert await source.read("missing") is None
    for key in ("../outside-secret", "a/b", "..", "link", ".hidden/x", ""):
        assert await source.read(key) is None


async def test_cloudflare_source_returns_only_named_text_bindings():
    env = SimpleNamespace(CRM_SECRET=VALUE, DB=object())
    setattr(env, "__hidden__", VALUE)
    source = CloudflareSecretSource(env)
    assert await source.read("CRM_SECRET") == VALUE
    for key in ("DB", "MISSING", "__hidden__", "CRM.SECRET"):
        assert await source.read(key) is None
