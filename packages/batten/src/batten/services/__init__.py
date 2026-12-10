"""Portable service discovery and binding (CONTRACT-009): records, exact resolution with no
fallback, host-issued bindings and use that rechecks the catalog, provider and grants.

Imports no ontology, transport or vendor module; `batten.services.sqlite` is the store.
"""

from ._client import (
    Authority,
    Binder,
    Operator,
    ServiceHandle,
    Services,
    ServicesContext,
    create_services,
    services,
)
from ._resolve import (
    Qualified,
    Resolution,
    evidence_for,
    resolve,
    startup_order,
    validate_catalog,
    verify_artifacts,
)
from ._store import Store
from ._values import (
    CODES,
    TRANSPORTS,
    Application,
    Catalog,
    Limits,
    ServiceBinding,
    ServiceExport,
    ServiceInterface,
    ServiceRequirement,
    ServicesError,
    check_binding,
    digest_of,
    parse_binding,
    parse_catalog,
)

__all__ = [
    "CODES",
    "TRANSPORTS",
    "Application",
    "Authority",
    "Binder",
    "Catalog",
    "Limits",
    "Operator",
    "Qualified",
    "Resolution",
    "ServiceBinding",
    "ServiceExport",
    "ServiceHandle",
    "ServiceInterface",
    "ServiceRequirement",
    "Services",
    "ServicesContext",
    "check_binding",
    "ServicesError",
    "Store",
    "create_services",
    "digest_of",
    "evidence_for",
    "parse_binding",
    "parse_catalog",
    "resolve",
    "services",
    "startup_order",
    "validate_catalog",
    "verify_artifacts",
]
