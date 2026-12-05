"""Portable secrets capability `batten.secrets/1`. Importing it reads no file."""

from ._resolver import (
    Authority,
    SecretRequirement,
    Secrets,
    SecretsContext,
    SecretSource,
    create_secrets,
    parse_requirements,
    resolve,
)
from ._secret import Secret, SecretsError

__all__ = [
    "Authority",
    "Secret",
    "SecretRequirement",
    "SecretSource",
    "Secrets",
    "SecretsContext",
    "SecretsError",
    "create_secrets",
    "parse_requirements",
    "resolve",
]
