"""The ontology binding for the Databricks host (internal; operator code calls it).

The provider is `ArrasHttpBackend`: it calls an Arras host (a separate app that embeds Arras and
mounts its operator surface) over the egress transport, as the signed-in person. The operator
supplies the binding settings (host, header names, action map), the person-token source
(`DatabricksIdentities.credentials`), the transport, and, when the Arras host is a Databricks
App behind workspace sign-in, a secret source that holds the gateway bearer. The permission
ledger gates every `ontology:*` operation (`ontology/read/<module>`, `ontology/invoke/<action>`)
through `compose_capabilities`; nothing here opens a second path."""

from __future__ import annotations

from collections.abc import Mapping

from batten.capabilities import OntologyBindingConfig
from batten.network.egress import Transport
from batten.network.egress.address import PUBLIC_ONLY
from batten.ontology.arras_http import (
    ArrasHttpBackend,
    Credentials,
    parse_arras_binding,
)
from batten.secrets import SecretSource


class SecretGateway:
    """`GatewayToken` read from a secret source key (a Databricks secret scope key)."""

    def __init__(self, source: SecretSource, key: str) -> None:
        self._source, self._key = source, key

    async def token(self) -> str | None:
        return await self._source.read(self._key)

    def __repr__(self) -> str:
        return "SecretGateway()"


def ontology_binding(
    settings: Mapping[str, object],
    *,
    credentials: Credentials,
    transport: Transport,
    secrets: SecretSource | None = None,
) -> OntologyBindingConfig:
    """Build the binding from an operator `batten.ontology.arras-http` settings mapping.

    Raises `OntologyError("invalid_requirement")` for a bad mapping and `ValueError` when the
    transport does not apply the public-address policy or a gateway secret has no source."""
    endpoint = parse_arras_binding(settings)
    if getattr(transport, "address_policy", None) is not PUBLIC_ONLY:
        raise ValueError("ontology transport must apply the public-address policy")
    gateway = None
    if endpoint.gateway_secret is not None:
        if secrets is None:
            raise ValueError("ontology gateway_secret needs a secrets source")
        gateway = SecretGateway(secrets, endpoint.gateway_secret)
    return OntologyBindingConfig(
        ArrasHttpBackend(endpoint, credentials, transport, gateway=gateway)
    )
