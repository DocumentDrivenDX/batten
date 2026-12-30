<!-- helix:publish audience=developer page=example-approval-desk kind=tutorial voice=onboarding budget=650 -->
<!-- helix:source README.md sha256:230a5039816ebdd2 -->
<!-- helix:source examples/approval-desk/README.md sha256:05b486a10ffcc570 -->
<!-- helix:source examples/approval-desk/web/index.html sha256:7cf947fe25ad94c0 -->
<!-- helix:source examples/approval-desk/web/app.ts sha256:2c436b48617e1ce3 -->

# Run the approval desk

The approval desk is the example application in this release. You install it, create a fabricated local database, and walk one request through submission, revision and independent approval. It uses loopback development identities and PostgreSQL 18. Production authentication and fleet qualification are separate work.

## Install and start

You need Python 3.11 to 3.13 on Linux or macOS arm64. These are the commands CI runs against the built wheels before every release:

```sh
python -m venv .venv
. .venv/bin/activate
pip install --pre novirhyza-batten-approval-desk
batten-approval init
batten-approval call --actor alex --operation list
batten-approval serve
```

`init` creates a fabricated local PostgreSQL 18 cluster in `.local/approval`. `call` runs one operation as Alex. `serve` starts the app. Open `http://127.0.0.1:8820/` and choose **Approval desk**.

## 1. Open the local registry

The root page lists the apps the host serves. Choose Approval desk.

## 2. Submit as Alex

Choose Alex in Local identity. Enter a fabricated summary in Request summary and select Submit for review. Select the pending request to inspect its current revision.

## 3. Revise before deciding

As Alex, change the pending summary and select Save changes. The requester can edit but cannot approve their own request.

## 4. Review as Blake

Switch to Blake, the independent reviewer. Refresh and inspect the current request, then select Approve request or Reject request. A decision based on an older revision must refuse.

## 5. Inspect the original outcome

Confirm the final state and decision identity. If a response is lost, use Check original outcome with the retained attempt rather than submitting a fresh command. The Batten brand returns to the registry.

## Check authority and recovery

Repeat inspection as an anonymous, foreign or revoked actor. No private result or unauthorized mutation should appear. If an operation may have taken effect, inspect its original identity and keep the uncertainty until the result is known.

## Where to go next

The approval desk binds the tables provider, [batten.umf_postgres](provider-umf-postgres.md), and local identities from [batten.asgi](provider-asgi.md). To add secrets, jobs, notifications, messaging or the other capabilities, pick a provider on the [Providers](providers.html) page. Each provider page shows its configuration and a local stand-in for tests.

Read the [example app README](https://github.com/DocumentDrivenDX/batten/blob/main/examples/approval-desk/README.md), [compose an application](composition.md), or [choose a host](hosting.md).
