"""Check docs/services.json against the public API inventory and the tree."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

Service = dict[str, Any]

STATUSES = ("shipped", "designed", "requested")
KINDS = ("module", "capability")
REQUEST_FIELDS = ("problem", "needed_when", "origin")
KEYS = (
    "id",
    "status",
    "kind",
    "package",
    "imports",
    "summary",
    "contract",
    "guide",
    "tests",
    "gaps",
)


def path_problems(root: Path, name: str, service: Service) -> list[str]:
    found: list[str] = []
    for field in ("contract", "guide"):
        path = service[field]
        if path is not None and not (root / path).is_file():
            found.append(f"{name}: {field} {path} does not exist")
    found.extend(
        f"{name}: test path {path} does not exist"
        for path in service["tests"]
        if not (root / path).exists()
    )
    return found


def interface_problems(
    root: Path, name: str, service: Service, interfaces: dict[str, str]
) -> list[str]:
    """A capability names one interface id and version that its contract declares."""
    interface = service.get("interface")
    if service["kind"] == "module":
        return [f"{name}: a module has no interface"] if interface else []
    if interface is None:
        return (
            []
            if service["gaps"]
            else [f"{name}: capability needs an interface or a gap"]
        )
    if not isinstance(interface, dict) or set(cast("dict[str, Any]", interface)) != {
        "id",
        "version",
    }:
        return [f"{name}: interface must be {{id, version}}"]
    ref = f"{interface['id']}/{interface['version']}"
    found: list[str] = []
    if ref in interfaces:
        found.append(f"{name}: {ref} also declared by {interfaces[ref]}")
    interfaces[ref] = name
    contract = service["contract"]
    if contract and (root / contract).is_file():
        if f"`{ref}`" not in (root / contract).read_text():
            found.append(f"{name}: {contract} does not declare {ref}")
    return found


def status_problems(name: str, service: Service) -> list[str]:
    status = service["status"]
    if status == "requested":
        claims = [key for key in ("package", "contract", "guide") if service[key]]
        claims += [key for key in ("imports", "tests") if service[key]]
        return [f"{name}: requested service must not claim {key}" for key in claims]
    found: list[str] = []
    gaps = service["gaps"]
    if not service["contract"] and not (status == "shipped" and gaps):
        found.append(f"{name}: {status} service needs a contract or a listed gap")
    if status != "shipped":
        if service["imports"] or service["tests"]:
            found.append(f"{name}: {status} service must not claim imports or tests")
        return found
    if not service["imports"] or not service["package"]:
        found.append(f"{name}: shipped service needs a package and imports")
    if not service["tests"]:
        found.append(f"{name}: shipped service needs tests")
    if not service["guide"] and not gaps:
        found.append(f"{name}: no guide; list the missing documentation in gaps")
    return found


def request_problems(name: str, service: Service, ids: set[str]) -> list[str]:
    """A request says what is needed, when, and from where, before any contract."""
    if service["status"] != "requested":
        return (
            [f"{name}: only a requested service has a request"]
            if service.get("request")
            else []
        )
    request = service.get("request")
    if not isinstance(request, dict):
        return [f"{name}: requested service needs a request"]
    entry = cast("dict[str, Any]", request)
    found = [
        f"{name}: request needs a non-empty {field}"
        for field in REQUEST_FIELDS
        if not isinstance(entry.get(field), str) or not entry[field].strip()
    ]
    if service["kind"] == "capability" and not service.get("interface"):
        found.append(f"{name}: requested capability needs a proposed interface")
    overlaps = entry.get("overlaps", [])
    found.extend(
        f"{name}: overlaps unknown service {other}"
        for other in overlaps
        if other not in ids or other == name
    )
    return found


def service_problems(
    root: Path, service: Service, api: set[str], claimed: dict[str, str]
) -> list[str]:
    name = str(service.get("id", "?"))
    missing = [key for key in KEYS if key not in service]
    if missing:
        return [f"{name}: missing keys {missing}"]
    found: list[str] = []
    if service["status"] not in STATUSES:
        found.append(f"{name}: unknown status {service['status']!r}")
    if service["kind"] not in KINDS:
        found.append(f"{name}: unknown kind {service['kind']!r}")
    for module in service["imports"]:
        if module in claimed:
            found.append(f"{name}: {module} also claimed by {claimed[module]}")
        claimed[module] = name
        if module not in api:
            found.append(f"{name}: {module} is not in scripts/public-api.json")
    return found + path_problems(root, name, service) + status_problems(name, service)


def problems(root: Path, services: list[Service], api: set[str]) -> list[str]:
    found: list[str] = []
    claimed: dict[str, str] = {}
    interfaces: dict[str, str] = {}
    names = [str(service.get("id", "?")) for service in services]
    found.extend(
        f"{name}: duplicate id" for name in sorted(set(names)) if names.count(name) > 1
    )
    for service in services:
        found.extend(service_problems(root, service, api, claimed))
        if all(key in service for key in KEYS) and service["kind"] in KINDS:
            name = str(service["id"])
            found.extend(interface_problems(root, name, service, interfaces))
            found.extend(request_problems(name, service, set(names)))
    found.extend(
        f"{module} is in scripts/public-api.json but belongs to no service"
        for module in sorted(api - set(claimed))
    )
    return found


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    services = json.loads((root / "docs/services.json").read_text())["services"]
    api = set(json.loads((root / "scripts/public-api.json").read_text()))
    found = problems(root, services, api)
    if found:
        raise SystemExit("services inventory problems:\n  " + "\n  ".join(found))
    print("Service inventory is consistent with the public API.")


if __name__ == "__main__":
    main()
