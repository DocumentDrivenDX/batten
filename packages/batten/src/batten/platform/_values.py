"""Platform asset manifests, validation and the error type (CONTRACT-010)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

CODES = frozenset({
    "asset_invalid",
    "asset_unsupported",
    "dependency_unavailable",
    "ownership_conflict",
    "deployment_stale",
    "asset_denied",
    "deployment_unsettled",
    "asset_not_ready",
    "capability_unavailable",
    "audit_unavailable",
})


class AssetError(Exception):
    """A refusal with a stable code from CONTRACT-010's table (or `capability_unavailable`
    or `audit_unavailable`)."""

    def __init__(self, code: str, detail: str = "") -> None:
        code = code if code in CODES else "asset_denied"  # e.g. permission_denied
        super().__init__(code)
        self.code, self.detail = code, detail


class NativeUnsettled(Exception):
    """A native call failed after it may have taken effect. `operation` is the native
    operation ID and `resources` the partial native resource IDs, for the receipt."""

    def __init__(
        self, operation: str = "", resources: Mapping[str, str] | None = None
    ) -> None:
        super().__init__("native effect unsettled")
        self.operation = operation
        self.resources = dict(resources or {})


@dataclass(frozen=True)
class Ref:
    """An artifact reference: an inventory ID and its SHA-256."""

    id: str
    sha256: str


@dataclass(frozen=True)
class Pin:
    """An exact interface, format or profile pin."""

    id: str
    version: str


@dataclass(frozen=True)
class Output:
    id: str
    interface: Pin
    contract: Ref


@dataclass(frozen=True)
class Package:
    id: str
    format: Pin
    entry: Ref
    sources: tuple[Ref, ...]
    outputs: tuple[Output, ...]
    depends_on: tuple[str, ...]
    initialize: tuple[str, ...] = ()  # planned initialization phases, in order


@dataclass(frozen=True)
class Readiness:
    profile: Pin
    predicates: Ref


@dataclass(frozen=True)
class Source:
    """Managed: `package` and `output`. External: `release` and `output`."""

    kind: str
    output: str
    package: str = ""
    release: Ref | None = None


@dataclass(frozen=True)
class Requirement:
    id: str
    required: bool
    interface: Pin
    contract: Ref
    access: tuple[str, ...]
    readiness: Readiness
    source: Source


@dataclass(frozen=True)
class Release:
    """A published external release: trusted records carry its owner and outputs."""

    ref: Ref
    version: str
    owner: str
    outputs: tuple[Output, ...]


@dataclass(frozen=True)
class Manifest:
    requirement: str
    packages: tuple[Package, ...]
    requirements: tuple[Requirement, ...]
    digest: str


def _bad(detail: str) -> AssetError:
    return AssetError("asset_invalid", detail)


def _obj(value: object, keys: set[str], where: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not keys <= value.keys():
        raise _bad(where)
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise _bad(where)
    return value


def _items(value: object, where: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _bad(where)
    return value


def _strings(value: object, where: str) -> tuple[str, ...]:
    found = tuple(_text(item, where) for item in _items(value, where))
    if len(set(found)) != len(found):
        raise _bad(where)
    return found


def _ref(value: object, where: str) -> Ref:
    item = _obj(value, {"id", "sha256"}, where)
    digest = _text(item["sha256"], where)
    if len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        raise _bad(where)
    return Ref(_text(item["id"], where), digest)


def _pin(value: object, where: str) -> Pin:
    item = _obj(value, {"id", "version"}, where)
    return Pin(_text(item["id"], where), _text(item["version"], where))


def _output(value: object) -> Output:
    item = _obj(value, {"id", "interface", "contract"}, "output")
    return Output(
        _text(item["id"], "output"),
        _pin(item["interface"], "output"),
        _ref(item["contract"], "output"),
    )


def _package(value: object) -> Package:
    item = _obj(
        value, {"id", "format", "entry", "sources", "outputs", "depends_on"}, "package"
    )
    sources = tuple(_ref(s, "package") for s in _items(item["sources"], "package"))
    outputs = tuple(_output(o) for o in _items(item["outputs"], "package"))
    entry = _ref(item["entry"], "package")
    if not sources or not outputs or entry not in sources:
        raise _bad("package")
    if len({o.id for o in outputs}) != len(outputs):
        raise _bad("package")
    return Package(
        _text(item["id"], "package"),
        _pin(item["format"], "package"),
        entry,
        sources,
        outputs,
        _strings(item["depends_on"], "package"),
        _phases(item["initialize"]) if "initialize" in item else (),
    )


def _phases(value: object) -> tuple[str, ...]:
    found = _strings(value, "initialize")
    if not all(re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name) for name in found):
        raise _bad("initialize")
    return found


def _source(value: object) -> Source:
    item = _obj(value, {"kind", "output"}, "source")
    output = _text(item["output"], "source")
    if item["kind"] == "managed":
        link = _obj(item, {"package"}, "source")
        return Source("managed", output, package=_text(link["package"], "source"))
    if item["kind"] == "external":
        link = _obj(item, {"release"}, "source")
        return Source("external", output, release=_ref(link["release"], "source"))
    raise _bad("source")


def _requirement(value: object) -> Requirement:
    keys = {"id", "required", "interface", "contract", "access", "readiness", "source"}
    item = _obj(value, keys, "requirement")
    ready = _obj(item["readiness"], {"profile", "predicates"}, "readiness")
    access = _strings(item["access"], "access")
    if not access or not isinstance(item["required"], bool):
        raise _bad("requirement")
    return Requirement(
        _text(item["id"], "requirement"),
        item["required"],
        _pin(item["interface"], "requirement"),
        _ref(item["contract"], "requirement"),
        access,
        Readiness(
            _pin(ready["profile"], "readiness"), _ref(ready["predicates"], "readiness")
        ),
        _source(item["source"]),
    )


def digest_of(value: object) -> str:
    """SHA-256 of the canonical JSON encoding (sorted keys, no spaces)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def parse_manifest(settings: object) -> Manifest:
    """Shape-check a manifest against `platform-assets.schema.json`; unknown fields are kept
    in its digest but carry no meaning here."""
    item = _obj(
        settings, {"kind", "requirement", "packages", "requirements"}, "manifest"
    )
    if item["kind"] != "platform-assets":
        raise _bad("kind")
    try:
        digest = digest_of(item)
    except (TypeError, ValueError):
        raise _bad("manifest") from None
    return Manifest(
        _text(item["requirement"], "requirement"),
        tuple(_package(p) for p in _items(item["packages"], "packages")),
        tuple(_requirement(r) for r in _items(item["requirements"], "requirements")),
        digest,
    )


def parse_release(settings: object) -> Release:
    """An external release record: immutable `id`, `sha256`, `version`, `owner`, `outputs`."""
    item = _obj(settings, {"id", "sha256", "version", "owner", "outputs"}, "release")
    outputs = tuple(_output(o) for o in _items(item["outputs"], "release"))
    return Release(
        _ref(item, "release"),
        _text(item["version"], "release"),
        _text(item["owner"], "release"),
        outputs,
    )


def source_digest(package: Package) -> str:
    """The digest of a package's complete source closure and format."""
    closure: list[object] = [
        package.format.id,
        package.format.version,
        package.entry.id,
        sorted((s.id, s.sha256) for s in package.sources),
    ]
    if package.initialize:  # absent for a package without phases, so old digests hold
        closure.append(list(package.initialize))
    return digest_of(closure)
