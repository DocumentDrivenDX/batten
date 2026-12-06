"""Build `NotifyBindingConfig` from operator settings, shared by the local profile and the
Databricks host. Errors name the setting, never a value, an address or a secret."""

from __future__ import annotations

import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from batten.capabilities import NotifyBindingConfig
from batten.network.egress import Transport
from batten.notify import ChannelBinding, Directory, Limits, SendLedger, Template
from batten.notify.https import HttpsBackend, HttpsBackendConfig
from batten.notify.smtp import SmtpBackend
from batten.secrets import SecretSource

CHANNEL = {"backend", "templates", "limits", "recipients", "lease_seconds"}
LIMITS = {"sends", "window_seconds", "per_recipient", "daily"}
HTTPS = {
    "kind", "host", "target", "request", "sender", "credential", "idempotency_header",
    "success_json", "id_path", "refused_statuses", "timeout_ms", "format",
}  # fmt: skip
SMTP = {"kind", "host", "port", "sender", "tls", "credential", "timeout"}
CREDENTIAL = {"secret", "header", "scheme"}
SMTP_CREDENTIAL = {"secret_user", "secret_password"}


@dataclass(frozen=True)
class BuiltNotify:
    binding: NotifyBindingConfig
    secrets: tuple[
        tuple[str, str], ...
    ]  # (setting name, secret key) the backends read at send


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"notify setting {name} must be an object")
    return cast("Mapping[str, object]", value)


def _only(name: str, found: Mapping[str, object], allowed: set[str]) -> None:
    extra = sorted(set(found) - allowed)
    if extra:
        raise ValueError(f"unknown notify setting {name}.{extra[0]}")


def _limits(value: object, name: str, default: Limits) -> Limits:
    if value is None:
        return default
    section = _mapping(value, name)
    _only(name, section, LIMITS)
    merged = {
        "sends": default.sends,
        "window_seconds": default.window_seconds,
        "per_recipient": default.per_recipient,
        "daily": default.daily,
        **section,
    }
    try:
        return Limits(**cast("dict[str, int]", merged))
    except (ValueError, TypeError):
        raise ValueError(f"notify setting {name} is out of range") from None


def _templates(value: object, name: str) -> dict[str, Template]:
    found: dict[str, Template] = {}
    for key, item in _mapping(value, name).items():
        text = _mapping(item, f"{name}.{key}")
        _only(f"{name}.{key}", text, {"subject", "body"})
        subject, body = text.get("subject"), text.get("body")
        if not isinstance(subject, str) or not isinstance(body, str):
            raise ValueError(f"notify setting {name}.{key} needs subject and body")
        found[key] = Template(subject, body)
    return found


def _secret_key(
    section: object, name: str, field: str, key_for: Mapping[str, str] | None
) -> str:
    ref = _mapping(section, name).get(field)
    if not isinstance(ref, str) or not ref:
        raise ValueError(f"notify setting {name}.{field} must name a secret")
    if key_for is None:
        return ref
    mapped = key_for.get(ref)
    if mapped is None:
        raise ValueError(f"notify setting {name}.{field} names an unconfigured secret")
    return mapped


def _format(value: object) -> Literal["plain", "html", "chat"]:
    if value in (None, "plain"):
        return "plain"
    if value in ("html", "chat"):
        return cast("Literal['html', 'chat']", value)
    raise ValueError("notify format must be plain, html or chat")


def _pair(value: object) -> tuple[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(cast("list[object]", value)) != 2:
        raise ValueError("notify success_json must be a name and a value")
    name, expected = cast("list[object]", value)
    if not isinstance(name, str):
        raise ValueError("notify success_json must be a name and a value")
    return name, expected


def _https(
    section: Mapping[str, object],
    name: str,
    secrets: SecretSource,
    key_for: Mapping[str, str] | None,
    transport: Transport,
    needed: list[tuple[str, str]],
) -> HttpsBackend:
    _only(name, section, HTTPS)
    raw = {k: v for k, v in section.items() if k != "kind"}
    credential = raw.pop("credential", None)
    header, scheme, key = "Authorization", "Bearer", None
    if credential is not None:
        _only(
            f"{name}.credential", _mapping(credential, f"{name}.credential"), CREDENTIAL
        )
        secret = _secret_key(credential, f"{name}.credential", "secret", key_for)
        needed.append((f"{name}.credential.secret", secret))
        cred = _mapping(credential, name)
        header = cast("str", cred.get("header", header))
        scheme = cast("str", cred.get("scheme", scheme))

        async def key() -> str:
            value = await secrets.read(secret)
            if value is None:
                raise RuntimeError("secret unreadable")
            return value

    success = raw.get("success_json")
    statuses = raw.get("refused_statuses", [])
    try:
        config = HttpsBackendConfig(
            host=cast("str", raw.get("host")),
            target=cast("str", raw.get("target")),
            request=cast("Mapping[str, object]", raw.get("request")),
            sender=cast("str", raw.get("sender")),
            credential_header=header if credential is not None else None,
            credential_scheme=scheme if credential is not None else None,
            idempotency_header=cast("str | None", raw.get("idempotency_header")),
            success_json=_pair(success),
            id_path=cast("str | None", raw.get("id_path")),
            refused_statuses=frozenset(cast("list[int]", statuses)),
            timeout_ms=cast("int", raw.get("timeout_ms", 10_000)),
            format=_format(raw.get("format")),
        )
    except (ValueError, TypeError):
        raise ValueError(f"notify setting {name} is invalid") from None
    return HttpsBackend(transport, key, config)


def _smtp(
    section: Mapping[str, object],
    name: str,
    secrets: SecretSource,
    key_for: Mapping[str, str] | None,
    context: ssl.SSLContext | None,
    needed: list[tuple[str, str]],
) -> SmtpBackend:
    _only(name, section, SMTP)
    credential = section.get("credential")
    provider = None
    if credential is not None:
        _only(
            f"{name}.credential",
            _mapping(credential, f"{name}.credential"),
            SMTP_CREDENTIAL,
        )
        user = _secret_key(credential, f"{name}.credential", "secret_user", key_for)
        word = _secret_key(credential, f"{name}.credential", "secret_password", key_for)
        needed += [
            (f"{name}.credential.secret_user", user),
            (f"{name}.credential.secret_password", word),
        ]

        async def provider() -> tuple[str, str] | None:
            pair = (await secrets.read(user), await secrets.read(word))
            return (
                (pair[0], pair[1])
                if pair[0] is not None and pair[1] is not None
                else None
            )

    try:
        if section.get("tls", "starttls") not in ("starttls", "implicit"):
            raise ValueError("tls")
        return SmtpBackend(
            cast("str", section.get("host")),
            cast("int", section.get("port")),
            cast("str", section.get("sender")),
            timeout=cast("float", section.get("timeout", 10.0)),
            tls="implicit" if section.get("tls") == "implicit" else "starttls",
            context=context,
            credentials=provider,
        )
    except (ValueError, TypeError):
        raise ValueError(f"notify setting {name} is invalid") from None


def _lease(
    backend: object, section: Mapping[str, object], name: str, lease: object
) -> float:
    if type(lease) not in (int, float) or not 0 < cast("float", lease) <= 3600:
        raise ValueError(f"notify setting {name}.lease_seconds is out of range")
    backend_section = _mapping(section.get("backend"), f"{name}.backend")
    if isinstance(backend, HttpsBackend):
        worst = cast("int", backend_section.get("timeout_ms", 10_000)) / 1000 + 5
    else:
        worst = 6 * cast("float", backend_section.get("timeout", 10.0))
    if cast("float", lease) <= worst:
        raise ValueError(
            f"notify setting {name}.lease_seconds must exceed the backend's worst case"
        )
    return float(cast("float", lease))


def build_notify(
    settings: Mapping[str, object],
    *,
    ledger: SendLedger,
    directory: Directory,
    secrets: SecretSource,
    transport: Transport,
    key_for: Mapping[str, str] | None = None,
    defaults: Limits = Limits(),
    context: ssl.SSLContext | None = None,
) -> BuiltNotify:
    """`settings["channels"]` maps a channel id to `backend`, `templates`, and optionally
    `limits`, `recipients` (identity allowlist) and `lease_seconds` (default 120).

    `key_for` maps a credential's secret name to a key in `secrets` (the local profile's
    `secrets.purposes`); `None` uses the name as the key."""
    channels = _mapping(settings.get("channels", {}), "channels")
    built: dict[str, ChannelBinding] = {}
    needed: list[tuple[str, str]] = []
    for ident, item in channels.items():
        name = f"channels.{ident}"
        section = _mapping(item, name)
        _only(name, section, CHANNEL)
        spec = _mapping(section.get("backend"), f"{name}.backend")
        kind = spec.get("kind")
        if kind == "https":
            backend: HttpsBackend | SmtpBackend = _https(
                spec, f"{name}.backend", secrets, key_for, transport, needed
            )
        elif kind == "smtp":
            backend = _smtp(spec, f"{name}.backend", secrets, key_for, context, needed)
        else:
            raise ValueError(
                f"notify setting {name}.backend.kind must be https or smtp"
            )
        allowed = section.get("recipients")
        if allowed is not None and (
            not isinstance(allowed, list)
            or not all(isinstance(r, str) for r in cast("list[object]", allowed))
        ):
            raise ValueError(f"notify setting {name}.recipients must be a list")
        built[ident] = ChannelBinding(
            backend,
            _templates(section.get("templates"), f"{name}.templates"),
            _limits(section.get("limits"), f"{name}.limits", defaults),
            None if allowed is None else frozenset(cast("list[str]", allowed)),
            _lease(backend, section, name, section.get("lease_seconds", 120)),
        )
    return BuiltNotify(NotifyBindingConfig(built, directory, ledger), tuple(needed))
