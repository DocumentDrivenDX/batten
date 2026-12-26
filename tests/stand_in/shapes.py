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

SOURCE_ME_PLAN = (
    "batten-local-stand-ins-plan.md: 'Plan: one local stand-in for the Databricks workspace, so a whole "
    "installation runs and is checked on this machine' (section 1, rows 3 and 4)"
)
SOURCE_ME_DOCS = "https://docs.databricks.com/api/workspace/currentuser/me"
SOURCE_M2M_DOCS = "https://docs.databricks.com/aws/en/dev-tools/auth/oauth-m2m"
SOURCE_U2M_DOCS = "https://docs.databricks.com/aws/en/dev-tools/auth/oauth-u2m"
SOURCE_LAKEBASE_AUTH = "https://docs.databricks.com/aws/en/oltp/projects/authentication"
SOURCE_APP_LOGIN = (
    "batten-app-login-build-plan.md: 'Build plan: the Databricks host signs in to Lakebase as the App "
    "itself (no stored database password)' (the stand-in for the workspace's token endpoint)"
)
SOURCE_SECRETS_DOCS = "https://docs.databricks.com/api/workspace/secrets/getsecret"
SOURCE_JOBS_DOCS = "https://docs.databricks.com/api/workspace/jobs"
SOURCE_INDEPENDENT_RUN = (
    "batten-embedded-job-independent-run.md: 'Independent run of pull request 330's embedded-job stage "
    "(2026-12-25)'"
)
SOURCE_WORKSPACE_RUN = (
    "batten-embedded-job-workspace-run.md: 'Embedded application's declared job on the dev workspace "
    "(2026-12-25)'"
)
SOURCE_EXPERIMENT_3 = (
    "batten-job-venv-experiment-3.md: 'Batten embedded job: experiment 3 (final; the workspace stays "
    "signed out)'"
)
SOURCE_LAUNCHER_DESIGN = (
    "batten-job-launcher-design.md: SD-044, the job launcher design"
)
SOURCE_APPROVER_PLAN = (
    "batten-approver-identity-plan.md: 'Plan: the approver is the signed-in person, and every operator "
    "command checks which installation it is talking to' (section 1.2)"
)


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


@dataclass(frozen=True)
class Refusal:
    source: str
    status: int
    body: dict[str, Any]
    text: str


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
    source=f"{SOURCE_ME_PLAN}; {SOURCE_ME_DOCS}",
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
        "roles": [],
    },
)

ME_SERVICE_PRINCIPAL = Shape(
    source=f"{SOURCE_ME_PLAN}; {SOURCE_ME_DOCS}",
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
        "roles": [],
    },
)

HOST_METADATA = Shape(
    source=(
        "databricks-sdk 0.173.0, databricks/sdk/oauth/__init__.py: HostMetadata and get_host_metadata. "
        "No recorded workspace answer exists for this document; its fields are the ones the SDK parses"
    ),
    method="GET",
    path="/.well-known/databricks-config",
    body={"oidc_endpoint": ISSUER, "workspace_id": "7000000000000001", "cloud": "aws"},
)

WELL_KNOWN = Shape(
    source=f"{SOURCE_APP_LOGIN} (the OIDC well-known document); {SOURCE_M2M_DOCS}",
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
    source=f"{SOURCE_APP_LOGIN} (OAuth M2M); {SOURCE_M2M_DOCS}",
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
    source=f"{SOURCE_APPROVER_PLAN}; batten-local-stand-ins-plan.md section 8; {SOURCE_U2M_DOCS}",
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
    source=f"{SOURCE_APP_LOGIN} (POST /api/2.0/postgres/credentials); {SOURCE_LAKEBASE_AUTH}",
    method="POST",
    path="/api/2.0/postgres/credentials",
    request={"endpoint": ENDPOINT},
    body={"token": "database-credential-fabricated", "expire_time": EXPIRE_TIME},
)

SECRETS_GET = Shape(
    source=f"batten-local-stand-ins-plan.md section 1, row 10; {SOURCE_SECRETS_DOCS}",
    method="GET",
    path="/api/2.0/secrets/get",
    request={"scope": "approval-desk", "key": "identity-key"},
    body={"key": "identity-key", "value": "c2VjcmV0LXZhbHVlLWZhYnJpY2F0ZWQ="},
)
SECRETS_GET_DECODED = b"secret-value-fabricated"

JOB_SETTINGS: dict[str, Any] = {
    "name": "approval-desk-stamp",
    "run_as": {"service_principal_name": CLIENT_ID},
    "max_concurrent_runs": 1,
    "tasks": [
        {
            "task_key": "stamp",
            "spark_python_task": {
                "python_file": "/Workspace/Shared/approval-desk/job.py"
            },
            "environment_key": "default",
            "max_retries": 0,
            "disable_auto_optimization": True,
        }
    ],
    "environments": [
        {"environment_key": "default", "spec": {"environment_version": "2"}}
    ],
}

JOBS_CREATE = Shape(
    source=f"{SOURCE_INDEPENDENT_RUN} (max_retries 0 with disable_auto_optimization); {SOURCE_JOBS_DOCS}",
    method="POST",
    path="/api/2.2/jobs/create",
    request=JOB_SETTINGS,
    body={"job_id": 4001},
)

JOBS_GET = Shape(
    source=f"{SOURCE_INDEPENDENT_RUN} (read-back of the retry fields); {SOURCE_JOBS_DOCS}",
    method="GET",
    path="/api/2.2/jobs/get",
    request={"job_id": "4001"},
    body={
        "job_id": 4001,
        "creator_user_name": "ada.example@example.test",
        "run_as_user_name": CLIENT_ID,
        "created_time": 1893456000000,
        "settings": {
            **JOB_SETTINGS,
            "format": "MULTI_TASK",
            "queue": {"enabled": True},
            "performance_target": "PERFORMANCE_OPTIMIZED",
            "tasks": [
                {
                    **JOB_SETTINGS["tasks"][0],
                    "min_retry_interval_millis": 0,
                    "retry_on_timeout": False,
                }
            ],
        },
    },
)

JOBS_RUN_NOW = Shape(
    source=f"{SOURCE_EXPERIMENT_3} (an App starting a job, trigger ONE_TIME); {SOURCE_JOBS_DOCS}",
    method="POST",
    path="/api/2.2/jobs/run-now",
    request={
        "job_id": 4001,
        "idempotency_token": "run-key-fabricated",
        "job_parameters": {
            "run_key": "run-key-fabricated",
            "started_by": "ada.example@example.test",
        },
    },
    body={"run_id": 5001, "number_in_job": 5001},
)

JOBS_RUNS_GET_FAILED = Shape(
    source=f"{SOURCE_INDEPENDENT_RUN} (run 1: INTERNAL_ERROR / FAILED); {SOURCE_EXPERIMENT_3} (refusal reason)",
    method="GET",
    path="/api/2.2/jobs/runs/get",
    request={"run_id": "5001"},
    body={
        "job_id": 4001,
        "run_id": 5001,
        "number_in_job": 5001,
        "run_name": "approval-desk-stamp",
        "creator_user_name": CLIENT_ID,
        "run_as_user_name": CLIENT_ID,
        "trigger": "ONE_TIME",
        "attempt_number": 0,
        "start_time": 1893456000000,
        "end_time": 1893456060000,
        "state": {
            "life_cycle_state": "INTERNAL_ERROR",
            "result_state": "FAILED",
            "state_message": RUN_STATE_MESSAGE,
            "user_cancelled_or_timedout": False,
        },
        "tasks": [
            {
                "run_id": 5002,
                "task_key": "stamp",
                "attempt_number": 0,
                "state": {
                    "life_cycle_state": "TERMINATED",
                    "result_state": "FAILED",
                    "state_message": TASK_STATE_MESSAGE,
                    "user_cancelled_or_timedout": False,
                },
            }
        ],
    },
)

JOBS_RUNS_GET_SUCCEEDED = Shape(
    source=f"{SOURCE_EXPERIMENT_3} (TERMINATED / SUCCESS, trigger ONE_TIME); {SOURCE_JOBS_DOCS}",
    method="GET",
    path="/api/2.2/jobs/runs/get",
    request={"run_id": "5003"},
    body={
        "job_id": 4001,
        "run_id": 5003,
        "number_in_job": 5003,
        "trigger": "ONE_TIME",
        "state": {
            "life_cycle_state": "TERMINATED",
            "result_state": "SUCCESS",
            "state_message": "",
            "user_cancelled_or_timedout": False,
        },
        "tasks": [{"run_id": 5004, "task_key": "stamp", "attempt_number": 0}],
    },
)

JOBS_RUNS_GET_OUTPUT = Shape(
    source=(
        f"{SOURCE_EXPERIMENT_3} (the reason is only in get-run-output.error); "
        f"{SOURCE_INDEPENDENT_RUN} (error_trace, logs); {SOURCE_JOBS_DOCS}"
    ),
    method="GET",
    path="/api/2.2/jobs/runs/get-output",
    request={"run_id": "5002"},
    body={
        "error": LAUNCHER_REFUSAL,
        "error_trace": "An exception has occurred, use %tb to see the full traceback.",
        "logs": "job refused: permission_pending\n",
        "logs_truncated": False,
        "metadata": JOBS_RUNS_GET_FAILED.body,
    },
)

REFUSAL_RUN_AS = Refusal(
    source=f"{SOURCE_INDEPENDENT_RUN} (the refusal with run_as); {SOURCE_WORKSPACE_RUN} (assumption 1)",
    status=400,
    body={
        "error_code": "INVALID_PARAMETER_VALUE",
        "message": (
            f"Cannot bind the service principal provided in 'run_as' field ({CLIENT_ID} approval-desk-app) "
            "to the job. The user creating or updating the job must have 'servicePrincipal.user' role on "
            "the service principal."
        ),
    },
    text="Cannot bind the service principal provided in 'run_as' field",
)

REFUSAL_MANAGE_RUN = Refusal(
    source=f"{SOURCE_EXPERIMENT_3} (job starting a job, and an App with no permission on the job)",
    status=403,
    body={
        "error_code": "PERMISSION_DENIED",
        "message": (
            f"User {CLIENT_ID} does not have Manage Run or Owner or Admin permissions on job 4001."
        ),
    },
    text="does not have Manage Run or Owner or Admin permissions on job",
)

METADATA_SERVICE_REQUEST_HEADERS = {
    "X-Databricks-Metadata-Version": "1",
    "X-Databricks-Host": HOST,
}

METADATA_SERVICE = Shape(
    source=(
        f"{SOURCE_EXPERIMENT_3} (what was observed before the token expired); "
        f"{SOURCE_LAUNCHER_DESIGN} (MetadataServiceTokenSource)"
    ),
    method="GET",
    path="/",
    request_headers=METADATA_SERVICE_REQUEST_HEADERS,
    body={"access_token": APP_TOKEN, "token_type": "Bearer", "expires_on": EXPIRES_ON},
)

SIGN_IN_CONFLICT = (
    "more than one authorization method configured: metadata-service and oauth"
)
SIGN_IN_CONFLICT_SOURCE = (
    f"{SOURCE_EXPERIMENT_3} (the SDK's refusal when DATABRICKS_CLIENT_ID is also set)"
)

CLI_AUTH_TOKEN = Shape(
    source=f"{SOURCE_APPROVER_PLAN}; batten-local-stand-ins-plan.md section 8",
    method="EXEC",
    path="databricks auth token --profile example --output json",
    body={"access_token": PERSON_TOKEN, "token_type": "Bearer", "expiry": CLI_EXPIRY},
)

JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT = Shape(
    source=(
        "batten-job-venv-experiment-2.md: the job runtime reports SystemExit(0) as a failure; "
        f"{SOURCE_INDEPENDENT_RUN} (error: SystemExit)"
    ),
    method="GET",
    path="/api/2.2/jobs/runs/get-output",
    request={"run_id": "5002"},
    body={
        "error": "SystemExit: 0",
        "error_trace": "An exception has occurred, use %tb to see the full traceback.",
        "metadata": JOBS_RUNS_GET_FAILED.body,
    },
)
