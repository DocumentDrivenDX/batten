<!-- helix:publish audience=developer page=example-approval-desk kind=tutorial voice=onboarding budget=650 reviewed=2026-12-30/evaluator-guides/4d25fa9cf6ceff60 -->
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

Choose Alex in Local identity. Enter a fabricated summary in Request summary and select "Submit for review". Select the pending request to inspect its current revision.

## 3. Revise before deciding

As Alex, change the pending summary and select Save changes. The requester can edit but cannot approve their own request.

## 4. Review as Blake

Switch to Blake, the independent reviewer. Refresh and inspect the current request, then select Approve request or Reject request. A decision based on an older revision is refused; step 6 shows it.

## 5. Inspect the final state

Confirm the final state and the identity that decided. Select the Batten brand in the top bar to return to the registry.

## 6. Check who may decide

Submit another request as Alex. Switch to Casey, a requester who is not in the `reviewers` group: the desk offers no Approve request or Reject request button.

To see the stale-decision refusal, open the desk in a second browser profile as Blake and inspect that pending request. In the first profile, as Alex, change its summary. Then, as Blake, select Approve request: the decision names the older revision and is refused. Refresh, inspect the new revision and decide again.

If a response is lost, the page offers Check original outcome. It queries the original attempt rather than submitting a new command.

## Where to go next

The approval desk binds the tables provider, [batten.umf_postgres](provider-umf-postgres.md), and local identities from [batten.asgi](provider-asgi.md). To add secrets, jobs, notifications, messaging or the other capabilities, pick a provider on the [Providers](providers.md) page. Each provider page shows its configuration and a local stand-in for tests.

Read the [example app README](https://github.com/DocumentDrivenDX/batten/blob/main/examples/approval-desk/README.md), [compose an application](composition.md), or [choose a host](hosting.md).
