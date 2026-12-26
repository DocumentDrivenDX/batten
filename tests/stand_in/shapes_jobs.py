from __future__ import annotations

from typing import Any

from shapes import (
    CLIENT_ID,
    EXPERIMENT_2,
    EXPERIMENT_3,
    INDEPENDENT_RUN,
    JOBS_DOCS,
    LAUNCHER_REFUSAL,
    RUN_STATE_MESSAGE,
    SDK_PARSER,
    TASK_STATE_MESSAGE,
    Refusal,
    Shape,
    recorded_in,
    unrecorded,
)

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
    source=unrecorded(
        f"public documentation {JOBS_DOCS} and the {SDK_PARSER} JobSettings; the request fields max_retries and disable_auto_optimization are in the record titled '{INDEPENDENT_RUN}', the answer is not"
    ),
    recorded=False,
    method="POST",
    path="/api/2.2/jobs/create",
    request=JOB_SETTINGS,
    body={"job_id": 4001},
)

JOBS_GET = Shape(
    source=recorded_in(
        INDEPENDENT_RUN,
        "the read-back of max_retries, disable_auto_optimization, min_retry_interval_millis and retry_on_timeout; the other fields are unrecorded",
    ),
    recorded=True,
    recorded_part="the read-back of the four retry fields",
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

RUN_PARAMETERS = [
    {"name": "run_key", "value": "run-key-fabricated", "default": ""},
    {"name": "started_by", "value": "ada.example@example.test", "default": ""},
]

JOB_NAME = "approval-desk.job.stamp"

JOBS_LIST = Shape(
    source=unrecorded(
        f"public documentation {JOBS_DOCS} and the {SDK_PARSER} ListJobsResponse; "
        "batten looks a job up by name before it starts a run"
    ),
    method="GET",
    path="/api/2.2/jobs/list",
    request={"name": JOB_NAME},
    body={
        "jobs": [
            {
                "job_id": 4001,
                "created_time": 1893456000000,
                "creator_user_name": "ada.example@example.test",
                "settings": {"name": JOB_NAME},
            }
        ],
        "has_more": False,
    },
)

JOBS_RUN_NOW = Shape(
    source=unrecorded(
        f"public documentation {JOBS_DOCS} and the {SDK_PARSER} RunNowResponse; batten's own request fields"
    ),
    recorded=False,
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
    source=recorded_in(
        INDEPENDENT_RUN,
        "the INTERNAL_ERROR and FAILED states, both state messages and trigger ONE_TIME; the other fields are unrecorded",
    ),
    recorded=True,
    recorded_part="the two states, both state messages and the trigger",
    method="GET",
    path="/api/2.2/jobs/runs/get",
    request={"run_id": "5001"},
    body={
        "job_id": 4001,
        "run_id": 5001,
        "number_in_job": 5001,
        "run_name": "approval-desk-stamp",
        "creator_user_name": CLIENT_ID,
        "trigger": "ONE_TIME",
        "job_parameters": RUN_PARAMETERS,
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
    source=recorded_in(
        EXPERIMENT_3,
        "TERMINATED and SUCCESS with trigger ONE_TIME; the other fields are unrecorded",
    ),
    recorded=True,
    recorded_part="TERMINATED, SUCCESS and the trigger",
    method="GET",
    path="/api/2.2/jobs/runs/get",
    request={"run_id": "5003"},
    body={
        "job_id": 4001,
        "run_id": 5003,
        "number_in_job": 5003,
        "trigger": "ONE_TIME",
        "job_parameters": RUN_PARAMETERS,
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
    source=recorded_in(
        EXPERIMENT_3,
        "the reason is only in the error field, and error_trace reads as below; the other fields are unrecorded",
    ),
    recorded=True,
    recorded_part="the error field and the error_trace text",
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
    source=recorded_in(
        INDEPENDENT_RUN,
        "the refusal text with run_as; the error_code and wrapper are unrecorded",
    ),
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
    source=recorded_in(
        EXPERIMENT_3,
        "the text of the refusal, with an ellipsis after the user; the sentence form and error_code are reconstructed",
    ),
    status=403,
    body={
        "error_code": "PERMISSION_DENIED",
        "message": (
            f"User {CLIENT_ID} does not have Manage Run or Owner or Admin permissions on job 4001."
        ),
    },
    text="does not have Manage Run or Owner or Admin permissions on job",
)

JOBS_RUNS_GET_OUTPUT_SYSTEM_EXIT = Shape(
    source=unrecorded(
        f"the records name SystemExit as a finding (records titled '{EXPERIMENT_2}' and '{INDEPENDENT_RUN}'), not this body"
    ),
    recorded=False,
    method="GET",
    path="/api/2.2/jobs/runs/get-output",
    request={"run_id": "5002"},
    body={
        "error": "SystemExit: 0",
        "error_trace": "An exception has occurred, use %tb to see the full traceback.",
        "metadata": JOBS_RUNS_GET_FAILED.body,
    },
)
