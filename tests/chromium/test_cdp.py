import asyncio
import json
import os

import pytest
from batten.chromium._cdp import CdpError, CdpPipe


def pair(limit=1 << 20, handler=None):
    """The host's pipe and the fake browser's two ends."""
    to_browser_r, to_browser_w = os.pipe()
    from_browser_r, from_browser_w = os.pipe()
    pipe = CdpPipe(from_browser_r, to_browser_w, limit, handler)
    pipe.start()
    return pipe, to_browser_r, from_browser_w


def browser_says(fd, message):
    os.write(fd, json.dumps(message).encode() + b"\0")


async def test_a_reply_resolves_its_command_and_events_reach_the_handler():
    events = []
    pipe, received, out = pair(handler=events.append)
    task = asyncio.ensure_future(pipe.call("Page.enable", {"a": 1}))
    await asyncio.sleep(0.05)
    sent = json.loads(os.read(received, 4096).rstrip(b"\0"))
    assert sent["method"] == "Page.enable" and sent["params"] == {"a": 1}
    browser_says(out, {"method": "Page.loadEventFired", "params": {}})
    browser_says(out, {"id": sent["id"], "result": {"ok": True}})
    assert await task == {"ok": True}
    assert [e["method"] for e in events] == ["Page.loadEventFired"]
    pipe.close()


async def test_an_error_reply_raises():
    pipe, received, out = pair()
    task = asyncio.ensure_future(pipe.call("Bad.method"))
    await asyncio.sleep(0.05)
    sent = json.loads(os.read(received, 4096).rstrip(b"\0"))
    browser_says(out, {"id": sent["id"], "error": {"code": -1}})
    with pytest.raises(CdpError):
        await task
    pipe.close()


async def test_a_session_id_is_carried():
    pipe, received, _ = pair()
    pipe.send("X.y", {}, session="s-1")
    assert json.loads(os.read(received, 4096).rstrip(b"\0"))["sessionId"] == "s-1"
    pipe.close()


async def test_messages_split_across_reads_are_reassembled():
    events = []
    pipe, _, out = pair(handler=events.append)
    raw = json.dumps({"method": "A.b", "params": {}}).encode() + b"\0"
    os.write(out, raw[:5])
    await asyncio.sleep(0.05)
    os.write(out, raw[5:])
    await asyncio.sleep(0.05)
    assert len(events) == 1
    pipe.close()


async def test_a_message_over_the_cap_closes_the_pipe_and_fails_waiters():
    pipe, _, out = pair(limit=1000)
    waiting = pipe.send("Page.captureScreenshot")
    os.write(out, b"x" * 5000)
    await asyncio.wait_for(pipe.closed.wait(), 2)
    assert pipe.overflowed
    with pytest.raises(CdpError):
        await waiting


async def test_end_of_file_closes_the_pipe():
    pipe, _, out = pair()
    os.close(out)
    await asyncio.wait_for(pipe.closed.wait(), 2)
    with pytest.raises(CdpError):
        pipe.send("X.y")
