from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

HOST = "https://workspace.example.test"
ISSUER = f"{HOST}/oidc"
CLIENT_ID = "00000000-0000-4000-8000-0000000000a1"
CLIENT_SECRET = "dose-0000000000000000000000000000fake"
PERSON_TOKEN = "person-access-token-fabricated"
APP_TOKEN = "app-access-token-fabricated"
REFRESH_TOKEN = "refresh-token-fabricated"
ENDPOINT = "projects/example/branches/main/endpoints/primary"
EXPIRES_IN = 3600
EXPIRE_TIME = "2030-01-01T01:00:00Z"
EXPIRES_ON = 1893459600
CLI_EXPIRY = "2030-01-01T01:00:00.000000+00:00"

RUN_STATE_MESSAGE = (
    "Task run failed with message: Workload failed, see run output for details."
)
TASK_STATE_MESSAGE = "Workload failed, see run output for details"
LAUNCHER_REFUSAL = "RuntimeError: job refused: permission_pending"
ROLE_CREATED = "Role created successfully."

PLAN = (
    "Plan: one local stand-in for the Databricks workspace, so a whole installation runs "
    "and is checked on this machine"
)
APP_LOGIN = (
    "Build plan: the Databricks host signs in to Lakebase as the App itself "
    "(no stored database password)"
)
INDEPENDENT_RUN = (
    "Independent run of pull request 330's embedded-job stage (2026-12-25)"
)
WORKSPACE_RUN = "Embedded application's declared job on the dev workspace (2026-12-25)"
EXPERIMENT_2 = (
    "Experiment 2: the launcher, sign-in and the App's principal (2026-12-25)"
)
EXPERIMENT_3 = (
    "Batten embedded job: experiment 3 (final; the workspace stays signed out)"
)
LAUNCHER_DESIGN = (
    "SD-044: A declared job starts in the locked environment on serverless job compute"
)
APPROVER_PLAN = (
    "Plan: the approver is the signed-in person, and every operator command checks "
    "which installation it is talking to"
)
ME_DOCS = "https://docs.databricks.com/api/workspace/currentuser/me"
M2M_DOCS = "https://docs.databricks.com/aws/en/dev-tools/auth/oauth-m2m"
U2M_DOCS = "https://docs.databricks.com/aws/en/dev-tools/auth/oauth-u2m"
SECRETS_DOCS = "https://docs.databricks.com/api/workspace/secrets/getsecret"
JOBS_DOCS = "https://docs.databricks.com/api/workspace/jobs"
LAKEBASE_AUTH_DOCS = "https://docs.databricks.com/aws/en/oltp/projects/authentication"
SDK_PARSER = "databricks-sdk 0.173.0"


def recorded_in(record: str, part: str) -> str:
    return f"record titled '{record}': {part}"


def unrecorded(basis: str) -> str:
    return f"unrecorded: {basis}"


@dataclass(frozen=True)
class Shape:
    source: str
    method: str
    path: str
    status: int = 200
    request: dict[str, Any] | None = None
    request_headers: dict[str, str] = field(default_factory=dict)
    request_form: dict[str, str] | None = None
    body: dict[str, Any] | None = None
    recorded: bool = False
    recorded_part: str = ""


@dataclass(frozen=True)
class Refusal:
    source: str
    status: int
    body: dict[str, Any]
    text: str
    recorded: bool = True
    recorded_part: str = "the message text"


GROUPS = [
    {
        "value": "1001",
        "display": "approval-desk-users",
        "type": "direct",
        "$ref": "Groups/1001",
    },
    {
        "value": "1002",
        "display": "approval-desk-approvers",
        "type": "direct",
        "$ref": "Groups/1002",
    },
]

ME_PERSON = Shape(
    source=unrecorded(
        f"the SDK User fields and public documentation {ME_DOCS}; the plan lists the call (record titled '{PLAN}') but holds no body"
    ),
    recorded=False,
    method="GET",
    path="/api/2.0/preview/scim/v2/Me",
    request_headers={"Authorization": f"Bearer {PERSON_TOKEN}"},
    body={
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
        "id": "2001",
        "userName": "ada.example@example.test",
        "displayName": "Ada Example",
        "active": True,
        "emails": [
            {"value": "ada.example@example.test", "type": "work", "primary": True}
        ],
        "groups": GROUPS,
        "entitlements": [{"value": "workspace-access"}],
    },
)

ME_SERVICE_PRINCIPAL = Shape(
    source=unrecorded(
        f"the SDK User fields and public documentation {ME_DOCS}; the plan lists the call (record titled '{PLAN}') but holds no body"
    ),
    recorded=False,
    method="GET",
    path="/api/2.0/preview/scim/v2/Me",
    request_headers={"Authorization": f"Bearer {APP_TOKEN}"},
    body={
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
        "id": "3001",
        "userName": CLIENT_ID,
        "displayName": "approval-desk-app",
        "active": True,
        "groups": GROUPS[:1],
        "entitlements": [{"value": "workspace-access"}],
    },
)

HOST_METADATA = Shape(
    source=unrecorded(f"the fields the {SDK_PARSER} HostMetadata parser reads"),
    recorded=False,
    method="GET",
    path="/.well-known/databricks-config",
    body={"oidc_endpoint": ISSUER, "workspace_id": "7000000000000001", "cloud": "aws"},
)

WELL_KNOWN = Shape(
    source=unrecorded(
        f"RFC 8414 document and public documentation {M2M_DOCS}; the record titled '{APP_LOGIN}' names the document but holds no body"
    ),
    recorded=False,
    method="GET",
    path="/oidc/.well-known/oauth-authorization-server",
    body={
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/v1/authorize",
        "token_endpoint": f"{ISSUER}/v1/token",
        "jwks_uri": f"{ISSUER}/v1/keys",
        "response_types_supported": ["code", "id_token"],
        "grant_types_supported": [
            "client_credentials",
            "authorization_code",
            "refresh_token",
        ],
        "token_endpoint_auth_methods_supported": [
            "client_secret_basic",
            "client_secret_post",
        ],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["all-apis", "sql", "offline_access"],
    },
)

TOKEN_CLIENT_CREDENTIALS = Shape(
    source=unrecorded(f"RFC 6749 token answer and public documentation {M2M_DOCS}"),
    recorded=False,
    method="POST",
    path="/oidc/v1/token",
    request_form={"grant_type": "client_credentials", "scope": "all-apis"},
    request_headers={"Authorization": "Basic <client id and secret>"},
    body={
        "access_token": APP_TOKEN,
        "token_type": "Bearer",
        "expires_in": EXPIRES_IN,
        "scope": "all-apis",
    },
)

TOKEN_REFRESH = Shape(
    source=unrecorded(
        f"RFC 6749 refresh grant and public documentation {U2M_DOCS}; the plan (record titled '{PLAN}', section 8) names the grant but holds no body"
    ),
    recorded=False,
    method="POST",
    path="/oidc/v1/token",
    request_form={"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN},
    body={
        "access_token": PERSON_TOKEN,
        "token_type": "Bearer",
        "expires_in": EXPIRES_IN,
        "refresh_token": REFRESH_TOKEN,
        "scope": "all-apis offline_access",
    },
)

POSTGRES_CREDENTIALS = Shape(
    source=recorded_in(APP_LOGIN, "the path and the field names token and expire_time"),
    recorded=True,
    recorded_part="the path and the field names token and expire_time",
    method="POST",
    path="/api/2.0/postgres/credentials",
    request={"endpoint": ENDPOINT},
    body={"token": "database-credential-fabricated", "expire_time": EXPIRE_TIME},
)

SECRETS_GET = Shape(
    source=unrecorded(
        f"the {SDK_PARSER} GetSecretResponse and public documentation {SECRETS_DOCS}"
    ),
    recorded=False,
    method="GET",
    path="/api/2.0/secrets/get",
    request={"scope": "approval-desk", "key": "identity-key"},
    body={"key": "identity-key", "value": "c2VjcmV0LXZhbHVlLWZhYnJpY2F0ZWQ="},
)
SECRETS_GET_DECODED = b"secret-value-fabricated"

METADATA_SERVICE_REQUEST_HEADERS = {
    "X-Databricks-Metadata-Version": "1",
    "X-Databricks-Host": HOST,
}

METADATA_SERVICE = Shape(
    source=recorded_in(
        EXPERIMENT_3, "the field names, an epoch expires_on and the two request headers"
    ),
    recorded=True,
    recorded_part="the field names, epoch expires_on and the request headers",
    method="GET",
    path="/",
    request_headers=METADATA_SERVICE_REQUEST_HEADERS,
    body={"access_token": APP_TOKEN, "token_type": "Bearer", "expires_on": EXPIRES_ON},
)

SIGN_IN_CONFLICT = (
    "more than one authorization method configured: metadata-service and oauth"
)
SIGN_IN_CONFLICT_SOURCE = recorded_in(
    EXPERIMENT_3, "the SDK refusal when DATABRICKS_CLIENT_ID is also set"
)

CLI_AUTH_TOKEN = Shape(
    source=unrecorded(
        f"the plan (record titled '{APPROVER_PLAN}') says the call prints these three keys; the expiry text is invented"
    ),
    recorded=False,
    method="EXEC",
    path="databricks auth token --profile example --output json",
    body={"access_token": PERSON_TOKEN, "token_type": "Bearer", "expiry": CLI_EXPIRY},
)

ROLE_CREATE_SQL = "SELECT databricks_create_role(%s, 'SERVICE_PRINCIPAL')"

ROLE_CREATE = Shape(
    source=recorded_in(
        APP_LOGIN,
        "stage 1 of the trial: the role has LOGIN and no other attribute, no memberships, "
        "ADMIN for its creator, and the call answers 'Role created successfully.'",
    ),
    recorded=True,
    recorded_part="the answer text and the role's attributes",
    method="SQL",
    path=ROLE_CREATE_SQL,
    request={"name": CLIENT_ID, "kind": "SERVICE_PRINCIPAL"},
    body={
        "answer": ROLE_CREATED,
        "attributes": {
            "rolcanlogin": True,
            "rolsuper": False,
            "rolbypassrls": False,
            "rolcreaterole": False,
            "rolcreatedb": False,
            "rolreplication": False,
        },
        "memberships": [],
    },
)
