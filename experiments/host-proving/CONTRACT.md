# Image contract

One image, `batten-host-proving`, linux/amd64, Debian 12, CPython 3.11.
Layout and entry point: `image/` (written by the local-proof owner; do not edit it).

## Process model

`image/entrypoint.sh <command>`:

- `serve` (default): starts the Batten host on `127.0.0.1:8081`, then the identity shim
  (`image/shim.py`) on `0.0.0.0:${PORT:-8080}`. The container exits if either dies.
- `provision`: runs the host's provisioning command once as the provisioning identity
  (installs tables, creates the runtime login's grants), prints one JSON line, exits.
- `probe`: prints one JSON line: python version, machine, glibc, wheel imports, `unshare` probe.

## Environment

| Variable | Used by | Meaning |
|---|---|---|
| `PORT` | serve | shim listen port, default 8080 |
| `BATTEN_DATABASE_URL` | serve | runtime login DSN, `sslmode=verify-full&sslrootcert=...` |
| `BATTEN_PROVISION_DATABASE_URL` | provision | provisioning login DSN, same TLS settings |
| `BATTEN_RUNTIME_ROLE` | provision | runtime login name (default `batten_app_login`) |
| `BATTEN_APP_ORIGIN` | serve | exact public origin, `https://host`, no path, no port |
| `BATTEN_HOST_MATERIAL` | serve | host key material, generated at run time (`python -m batten.umf_postgres.signing`-style base64; the run script generates 64 random bytes, base64url) |
| `PROOF_INVITES` | serve | JSON object, verified email -> fabricated person email, e.g. `{"guest@mail.example":"ana@example.org"}`. Fabricated people are `ana`, `ben`, `cam` at `example.org`; `ben` is the reviewer |
| `PROOF_JWT_HEADERS` | serve | comma list of headers the shim reads a JWT from, default `cf-access-jwt-assertion,x-goog-iap-jwt-assertion` |

CA file for `verify-full`: the DSN carries `sslrootcert=<path>`; the run script mounts or
embeds the CA. Cloud SQL and Neon DSNs must use the real server host name.
Everything else (`BATTEN_ENVIRONMENT_SHA256`, `BATTEN_POSTGRES_RESOURCE`,
`BATTEN_IDENTITY_VERIFICATION=headers`, `BATTEN_AUDIT_DIRECTORY`, `DATABRICKS_HOST`,
`DATABRICKS_APP_PORT`) is set inside the image.

## HTTP surface (all through the shim)

- `GET /_proof/healthz` -> `ok`, no identity needed (use for platform health checks).
- `GET /_proof/whoami` -> JSON `{email, person}` after the shim mapped the JWT; 403 if the
  email is not in `PROOF_INVITES`.
- `GET /_proof/sse?seconds=N` -> SSE, one `tick` event per 5 s, a `done` event at N seconds.
- `GET /_proof/probe` -> same JSON as the `probe` command.
- Everything else is proxied to the host with `x-forwarded-email`, `x-forwarded-user`,
  `x-forwarded-host` set from the mapped person. Host routes of interest:
  `GET /api/session`, `POST /api/operations/list_requests`, `POST /api/operations/submit_request`,
  `GET /api/realtime/{channel}`. The host answers its own `/healthz`-free API only to signed-in people.
- The shim does NOT verify the JWT signature. It decodes the payload. This is a stub, safe
  only because the platform (IAP or Access) is the only way in. Say so in the README.

## Client tool

`tools/proof_client.py` (written by the local-proof owner), standard library only:

```
proof_client.py sse    --url URL [--seconds 330] [--header K=V ...]   -> JSON {ok, seconds_open, ticks, error}
proof_client.py whoami --url URL [--header K=V ...]                   -> JSON
proof_client.py rls    --url URL --as-ana K=V ... --as-ben K=V ...    -> JSON {ok, ...}   (header sets per person)
proof_client.py firstbyte --url URL [--header K=V ...]                -> JSON {seconds}
proof_client.py probe  --url URL [--header K=V ...]                   -> JSON
```

Each prints exactly one JSON object on stdout and exits 0 on pass, 1 on fail.

## Result file

Each platform's `run.sh` writes `results/<platform>-<UTC timestamp>.json`, one object:
`{"platform", "started", "finished", "criteria": [{"id", "pass": true|false|null, "measured", "note"}], "cost_note"}`.
`null` means not measured. Criteria ids are the ones in the README.
