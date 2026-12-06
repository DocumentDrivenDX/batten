"""The browser's command line. The list is a constant; its digest is part of the attested identity."""

from __future__ import annotations

import hashlib

PROFILE = "renderer-v1"
PROXY_KIND = "inproc-connect-v1"
NOSANDBOX = "+nosandbox"

FIXED = (
    "--headless",
    "--remote-debugging-pipe",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-gpu",
    "--hide-scrollbars",
    "--mute-audio",
    "--no-pings",
    "--metrics-recording-only",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-features=DnsOverHttps,WebRtcHideLocalIpsWithMdns,Translate",
    "--deny-permission-prompts",
    "--disable-notifications",
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
)
FLAGS_DIGEST = hashlib.sha256("\n".join(FIXED).encode()).hexdigest()


def command(
    binary: str,
    profile: str,
    proxy_port: int,
    nosandbox: bool,
    spki: str | None = None,
) -> list[str]:
    """Binary plus flags for one job. `spki` is only ever set by the qualification runner."""
    flags = [
        *FIXED,
        f"--user-data-dir={profile}",
        f"--proxy-server=http://127.0.0.1:{proxy_port}",
    ]
    if nosandbox:
        flags.append("--no-sandbox")
    if spki is not None:
        flags.append(f"--ignore-certificate-errors-spki-list={spki}")
    return [binary, *flags, "about:blank"]
