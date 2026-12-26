from __future__ import annotations

from collections.abc import Mapping

from batten.capabilities import OntologyBindingConfig, provider_secrets
from batten.network.egress import Transport
from batten.network.egress.address import PUBLIC_ONLY
from batten.ontology.arras_http import (
    ArrasHttpBackend,
    Credentials,
    parse_arras_binding,
)
from batten.secrets import SecretsError, SecretSource


class SecretGateway:
    def __init__(self, source: SecretSource, key: str) -> None:
        self._secrets = provider_secrets("ontology", {"gateway": key}, source)

    async def token(self) -> str | None:
        try:
            return (await self._secrets.resolve("gateway")).reveal()
        except SecretsError:
            return None

    def __repr__(self) -> str:
        return "SecretGateway()"


def ontology_binding(
    settings: Mapping[str, object],
    *,
    credentials: Credentials,
    transport: Transport,
    secrets: SecretSource | None = None,
) -> OntologyBindingConfig:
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
