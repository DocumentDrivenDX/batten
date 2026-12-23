"""The hooks of the deployed-host transfer tests."""

from __future__ import annotations

from typing import Any, cast

from batten.asgi import Transfers
from batten.capabilities import Context, InvocationContext, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.storage import Any as AnyVersion
from batten.storage import StorageError

BODY = b"fabricated,figures\n" * 10_000


def hooks(transfers: Transfers) -> dict[str, Any]:
    async def attach(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.upload(
            call,
            resource="attachments",
            key=str(call.inputs["name"]),
            size_bytes=len(BODY),
            media_type="text/csv",
        )
        return OperationOutcome("succeeded", "", {"token": token})

    async def attach_new(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token, object_id = await transfers.upload_assigned(
            call,
            resource="attachments",
            size_bytes=len(BODY),
            media_type="text/csv",
        )
        return OperationOutcome("succeeded", "", {"token": token, "id": object_id})

    async def fetch(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.download(
            call,
            resource="attachments",
            key=str(call.inputs["name"]),
            media_type="text/csv",
            filename="figures.csv",
        )
        return OperationOutcome("succeeded", "", {"token": token})

    async def fetch_new(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.download_assigned(
            call,
            resource="attachments",
            object_id=str(call.inputs["name"]),
            media_type="text/csv",
            filename="figures.csv",
        )
        return OperationOutcome("succeeded", "", {"token": token})

    async def overwrite(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        """What a careless hook could do: write without a condition, at a caller's key."""
        store = cast(InvocationContext, context).storage("attachments")
        try:
            await store.write(str(call.inputs["name"]), b"bad", condition=AnyVersion())
        except StorageError as error:
            return OperationOutcome("succeeded", "", {"code": error.code})
        return OperationOutcome("succeeded", "", {"code": "written"})

    async def look(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        files = cast(InvocationContext, context)
        page = await files.storage("attachments").list(recursive=True, limit=2)
        found = await files.assigned("attachments").stat(str(call.inputs["name"]))
        keys = [item.key for item in page.items]
        return OperationOutcome(
            "succeeded", "", {"keys": keys, "id": found.key, "size": found.size_bytes}
        )

    return {
        "attach": attach,
        "attach_new": attach_new,
        "fetch": fetch,
        "fetch_new": fetch_new,
        "overwrite": overwrite,
        "look": look,
    }
