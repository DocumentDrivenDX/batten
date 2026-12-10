"""One render over DevTools: intercept every request, refuse anything outside the approval,
navigate, wait, capture."""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Callable
from typing import Any

from batten.browser import BrowserError, Job

from ._cdp import CdpError, CdpPipe, Message
from ._policy import INNER_SCHEMES, RequestPolicy

IDLE_SECONDS = 0.5
PDF_CHUNK = 1 << 16
OTHER_REFUSALS = {
    "Network.webSocketCreated",
    "Page.javascriptDialogOpening",
    "Browser.downloadWillBegin",
}


class Session:
    """Owns the protocol conversation for one job. `refuse()` is called on the first thing
    that is not allowed; it records the fact and asks the owner to kill the browser."""

    def __init__(
        self,
        job: Job,
        policy: RequestPolicy,
        credential: str,
        refuse: Callable[[], None],
        pipe_factory: Callable[[Callable[[Message], None]], CdpPipe],
    ) -> None:
        self._job, self._policy, self._credential = job, policy, credential
        self._refuse = refuse
        self.pipe = pipe_factory(self._on_event)
        self._tasks: set[asyncio.Task[None]] = set()
        self._main = ""
        self._frame = ""
        self._main_requests: set[str] = set()
        self.main_failed = False
        self.loaded = asyncio.Event()
        self._activity = time.monotonic()
        self._known_pages: set[str] = set()
        # Qualification only: navigate somewhere a caller could never ask for.
        self.url: str | None = None

    # --- events -----------------------------------------------------------------------

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.get_running_loop().create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _on_event(self, message: Message) -> None:
        method = str(message["method"])
        params = message.get("params", {})
        session = message.get("sessionId")
        if method.startswith("Network."):
            self._activity = time.monotonic()
        if method in OTHER_REFUSALS:
            self._refuse()
        elif method == "Fetch.requestPaused":
            self._spawn(self._paused(params, session))
        elif method == "Fetch.authRequired":
            self._spawn(self._auth(params, session))
        elif method == "Target.attachedToTarget":
            self._spawn(self._attached(params))
        elif method == "Target.targetCreated":
            self._created(params)
        elif method.startswith(("Page.", "Network.")):
            self._page_event(method, params, session)

    def _created(self, params: Message) -> None:
        info = params.get("targetInfo", {})
        if info.get("type") == "page" and info.get("targetId") not in self._known_pages:
            self._refuse()

    def _page_event(self, method: str, params: Message, session: str | None) -> None:
        if method == "Page.frameRequestedNavigation":
            self._navigation(str(params.get("url", "")))
        elif method == "Page.frameNavigated":
            self._navigation(str(params.get("frame", {}).get("url", "")))
        elif method == "Page.loadEventFired" and session == self._main:
            self.loaded.set()
        elif method == "Network.requestWillBeSent" and session == self._main:
            self._note_request(params)
        elif method == "Network.responseReceived" and session == self._main:
            if params.get("requestId") in self._main_requests:
                self.main_failed |= params.get("response", {}).get("status", 200) >= 400
        elif method == "Network.loadingFailed" and session == self._main:
            self.main_failed |= params.get("requestId") in self._main_requests

    def _note_request(self, params: Message) -> None:
        if params.get("type") == "Document" and params.get("frameId") == self._frame:
            self._main_requests.add(str(params.get("requestId")))

    def _navigation(self, url: str) -> None:
        scheme = url.partition(":")[0]
        if url.startswith("chrome-error:"):
            self.main_failed = True
        elif url and scheme != "https" and scheme not in INNER_SCHEMES:
            self._refuse()

    async def _paused(self, params: Message, session: str | None) -> None:
        request = params.get("request", {})
        if not self._policy.allows(
            str(request.get("url", "")), str(request.get("method"))
        ):
            self._refuse()
            return
        await self._quiet(
            "Fetch.continueRequest", {"requestId": params["requestId"]}, session
        )

    async def _auth(self, params: Message, session: str | None) -> None:
        proxy = params.get("authChallenge", {}).get("source") == "Proxy"
        response: Message = {"response": "CancelAuth"}
        if proxy:
            response = {
                "response": "ProvideCredentials",
                "username": "job",
                "password": self._credential,
            }
        await self._quiet(
            "Fetch.continueWithAuth",
            {"requestId": params["requestId"], "authChallengeResponse": response},
            session,
        )

    async def _attached(self, params: Message) -> None:
        session = str(params["sessionId"])
        kind = params.get("targetInfo", {}).get("type")
        if kind in {"page", "browser"}:
            return
        if "worker" in str(kind):
            # The Fetch domain cannot be enabled on a worker, so its requests could not be
            # checked against the path prefix or method. v1 refuses workers outright.
            self._refuse()
            return
        await self._quiet_all(session)
        await self._quiet("Runtime.runIfWaitingForDebugger", {}, session)

    async def _quiet_all(self, session: str) -> None:
        try:
            await self._instrument(session)
        except CdpError:
            return

    async def _quiet(self, method: str, params: Message, session: str | None) -> None:
        try:
            await self.pipe.call(method, params, session)
        except CdpError:
            return

    # --- setup ------------------------------------------------------------------------

    async def _instrument(self, session: str) -> None:
        pipe = self.pipe
        await pipe.call(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
            session,
        )
        await pipe.call(
            "Fetch.enable",
            {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True},
            session,
        )
        await pipe.call("Network.enable", {}, session)
        await pipe.call("Page.enable", {}, session)

    async def open(self) -> None:
        """Instrument the browser and its one page, deny downloads, size the viewport."""
        pipe = self.pipe
        await pipe.call("Browser.setDownloadBehavior", {"behavior": "deny"})
        targets = await pipe.call("Target.getTargets")
        pages = [t for t in targets["targetInfos"] if t["type"] == "page"]
        self._known_pages = {t["targetId"] for t in pages}
        await pipe.call("Target.setDiscoverTargets", {"discover": True})
        attached = await pipe.call(
            "Target.attachToTarget", {"targetId": pages[0]["targetId"], "flatten": True}
        )
        self._main = str(attached["sessionId"])
        await self._instrument(self._main)
        tree = await pipe.call("Page.getFrameTree", {}, self._main)
        self._frame = str(tree["frameTree"]["frame"]["id"])
        width, height = self._job.viewport
        await pipe.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            self._main,
        )

    # --- navigate and capture ---------------------------------------------------------

    async def navigate(self, load_seconds: float) -> None:
        """Load the page. No load by the deadline is `render_limit`; a failed main frame is
        a plain error, which the client reports as `unavailable`."""
        result = await self.pipe.call(
            "Page.navigate", {"url": self.url or self._job.url}, self._main
        )
        if result.get("errorText"):
            self.main_failed = True
            return
        await self._loaded(load_seconds)
        if not self.main_failed:
            await self._idle(load_seconds)

    async def _loaded(self, seconds: float) -> None:
        """Wait for the load event, a failed main frame, or the pipe closing."""
        waits = {
            asyncio.ensure_future(self.loaded.wait()),
            asyncio.ensure_future(self.pipe.closed.wait()),
        }
        done, pending = await asyncio.wait(
            waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if self.pipe.closed.is_set():
            raise CdpError("closed")
        if not done and not self.main_failed:
            raise BrowserError("render_limit", "load")

    async def _idle(self, load_seconds: float) -> None:
        end = time.monotonic() + max(0.0, load_seconds) / 4
        while time.monotonic() < end:
            if time.monotonic() - self._activity >= IDLE_SECONDS:
                return
            await asyncio.sleep(0.05)

    async def capture(self) -> bytes:
        job = self._job
        if job.format == "png":
            width, height = job.viewport
            shot = await self.pipe.call(
                "Page.captureScreenshot",
                {
                    "format": "png",
                    "clip": {
                        "x": 0,
                        "y": 0,
                        "width": width,
                        "height": height,
                        "scale": 1,
                    },
                },
                self._main,
            )
            return base64.b64decode(shot["data"])
        return await self._pdf()

    async def _pdf(self) -> bytes:
        pipe, job = self.pipe, self._job
        printed = await pipe.call(
            "Page.printToPDF",
            {
                "transferMode": "ReturnAsStream",
                "pageRanges": f"1-{job.pages}",
                "printBackground": True,
            },
            self._main,
        )
        handle, data = printed["stream"], bytearray()
        while True:
            chunk = await pipe.call(
                "IO.read", {"handle": handle, "size": PDF_CHUNK}, self._main
            )
            data += (
                base64.b64decode(chunk["data"])
                if chunk.get("base64Encoded")
                else (str(chunk["data"]).encode("latin-1"))
            )
            if len(data) > job.output_bytes:
                raise BrowserError("render_limit", "output")
            if chunk.get("eof"):
                return bytes(data)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.pipe.close()
