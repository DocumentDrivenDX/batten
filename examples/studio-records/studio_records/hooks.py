"""The operator's hooks. They run in the host's process, around the person's own call."""

from __future__ import annotations

import hashlib
import json
import uuid

from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.tables.batch import BatchTablesError
from umf import validate_document


async def validated_save(
    call: OperationCall, _context: Context, proceed: Proceed
) -> OperationOutcome:
    """A saved version must be a valid UMF document, stored in canonical form; the version is
    written as the caller."""
    key = call.key or ""
    source = call.inputs.get("document")
    if not isinstance(source, str):
        return OperationOutcome("invalid", key, {"input": "document"}, "invalid")
    try:
        document = json.loads(source)
    except ValueError:
        return OperationOutcome("invalid", key, {"input": "document"}, "not_json")
    verdict = validate_document(document)
    errors = [d for d in verdict.diagnostics if d.severity == "error"]
    if not verdict.valid or errors:
        found = [
            {"code": d.code, "path": d.path, "message": d.message} for d in errors[:8]
        ]
        return OperationOutcome("invalid", key, {"errors": found}, "definition_invalid")
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    claimed = call.inputs.get("sha256")
    if (
        claimed is not None
        and claimed != hashlib.sha256(canonical.encode()).hexdigest()
    ):
        return OperationOutcome("invalid", key, {"input": "sha256"}, "sha256_mismatch")
    return await proceed({**call.inputs, "document": canonical})


async def team_with_admin(
    call: OperationCall, context: Context, proceed: Proceed
) -> OperationOutcome:
    """The caller makes the team; the application records them as its admin. People may not
    write memberships themselves, so the membership is a batch write (CONTRACT-035 rule 6)."""
    made = await proceed()
    if made.status != "succeeded":
        return made
    team, admin = str(made.result["team"]), str(made.result["admin"])
    member = {"tm_team": team, "tm_principal": admin, "tm_role": "admin"}
    write_key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"batten.studio.admin/{call.key}"))
    try:
        await context.batch_tables().write(
            "insert_member",
            {k: {"string": v} for k, v in member.items()},
            key=write_key,
        )
    except BatchTablesError as error:
        status = "uncertain" if error.code == "uncertain" else "unavailable"
        return OperationOutcome(status, call.key or "", {"team": team}, error.code)
    return OperationOutcome("succeeded", call.key or "", {"team": team})


HOOKS: dict[str, Hook] = {
    "create_team": team_with_admin,
    "save_version": validated_save,
}
