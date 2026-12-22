---
ddx:
  id: CONTRACT-037
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-036
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
---

# CONTRACT-037: Person presence

**Contract ID**: CONTRACT-037
**Type**: host capability, built in portable `batten` (`batten.presence`, extra `presence`),
enforced by the host
**Version**: 0.2.0
**Related**: [SD-036](../solution-designs/SD-036-person-only-operations-and-passkeys.md) (threat
model and slices), [CONTRACT-001](CONTRACT-001-public-host-api.md) (the gate),
[CONTRACT-032](CONTRACT-032-operations-as-model-tools.md) and
[CONTRACT-033](CONTRACT-033-agent-sessions.md) (tools)
**Status**: Rules 1 to 12 are built in portable `batten` and tested with software authenticators,
on the portable host and on an ASGI app built with `batten.asgi.create_app`. **No shipped host
wires them**: the local bundle host and the Databricks host do not read `person_only` from a
declaration and do not mount the routes. An application builds its own `Host` with
`HostServices.presence` and passes `presence_routes(...)` as `additional_routes`. The PostgreSQL
store, an IdP step-up provider and the Databricks host's part are not built (SD-036 slices 3 to 5).

## Purpose

Some operations are a person's own decision. This contract lets an application declare them, and
makes the gate admit them only with a passkey assertion made for that one call, by an
authenticator the person enrolled after a fresh step-up sign-in. A bearer credential, whoever
holds it, is not enough.

## Normative Surface

### Declaration

| Name | Meaning |
| --- | --- |
| `Operation.person_only: bool = False` | The operation needs presence (rule 2); it takes no selection |
| `OperationCall.presence: Mapping[str, object] \| None` | The browser's `PublicKeyCredential` (an assertion) as JSON; never logged |
| `HostServices.presence: PresenceVerifier \| None` | The verifier the gate asks; required when any operation is person-only |
| `PresenceVerifier.verify(call) -> str \| None` | `None` to admit, or a refusal code |

### Rules

1. **Construction.** `Host` refuses a configuration with a person-only operation and no
   `HostServices.presence`. `Presence` needs an `Observations` and a `notice`: an enrollment
   cannot be silent.
2. **The gate.** For a person-only operation, in **every phase** (`observe` included), after
   `Identity.check` and before any entitlement read or dispatch, `Host.invoke` refuses:
   - an actor that is not `kind="person"`, or that carries a delegation: `denied: person_only`;
   - a call with a `cursor` or a `confirmation`, which the challenge does not name:
     `denied: presence_unbound`;
   - a call with no `presence`: `denied: presence_required`;
   - a call the verifier does not admit: `denied: <code>` (`presence_invalid`, `person_only`,
     `cross_origin`); a store failure: `unavailable: presence_unavailable`.
   Every refusal is captured like any other. The idempotency `key` and `issued_at` are outside the
   digest: a retry with the same key needs a **new** assertion, since the first is spent before
   the key is looked at; the host then returns the recorded outcome.
3. **Challenge.** For application `A`, subject `S`, operation `O` and inputs `I`:

   ```text
   digest    = hex(sha256(canonical({"operation": O, "inputs": I})))
   binding   = sha256(UTF-8("batten.presence/1\n" + A + "\n" + S + "\n" + O + "\n" + digest))
   challenge = nonce || binding        nonce: 32 random bytes; 64 bytes in all
   ```

   `canonical` is JSON with keys sorted by code point, no whitespace, UTF-8, no NaN or infinity.
   `batten.presence.inputs_digest` and `batten.presence.challenge_binding` compute them. The host
   keeps the pending challenge with `A`, `S`, `O`, the digest and a hash of the session that asked.
4. **Verification.** The verifier admits an assertion only when all hold:
   - the actor is an undelegated person with a session;
   - the client data is from a top-level page: `crossOrigin` absent or false, no `topOrigin`;
   - the client data's challenge is 64 bytes, and its nonce names a pending challenge, which is
     taken (single-use) whether or not the rest holds;
   - that challenge is unexpired (120 seconds), was asked for by the **same session**, and was
     issued for the same `A`, `S`, `O` and digest, recomputed from the call;
   - the binding half equals the recomputed binding;
   - the credential belongs to `S`, and is neither removed nor suspect;
   - the WebAuthn checks pass with user verification required: type `webauthn.get`, the one
     origin, RP id hash, user present and verified flags, signature over the stored public key;
   - the signature counter grew, unless both it and the stored one are zero. A counter that went
     back, on a valid signature, marks the credential suspect (rule 10);
   - the store records the use by compare-and-set on the counter it read.
5. **Enrollment.** A credential is added only by these steps, all with an undelegated person
   with a session:
   1. a step-up: `StepUp.start` then `StepUp.finish` succeed for the actor and its session, and the
      host issues an **enrollment grant**: 32 random bytes, single-use, 5 minutes, bound to the
      subject and a hash of the session reference;
   2. registration options for the grant (user verification required, the subject's credentials
      excluded, at most 10 credentials a person); the grant is not spent;
   3. registration: the grant is taken, the attestation response is verified against the pending
      registration challenge issued for that grant and subject (origin, RP id, user verification,
      top-level page), and a credential id not already known is stored for the subject.
   **The step-up is the only barrier against a token holder.** Enrollment is not an operation, so
   no tool reaches it, but a host that cannot tell a browser from a bearer request (the Databricks
   Apps proxy forwards both alike) relies on the step-up alone. The routes' refusal of an
   `Authorization` header is a courtesy: an agent leaves the header out and sends the cookie.
   Adding a second passkey needs a step-up, not an existing passkey, so that a lost authenticator
   can be replaced; the notice to the person and an owner is then the detection of a phished
   step-up.
6. **Never a tool.** Tether admission refuses an agent declaration with a tool entry naming a
   person-only operation: `invalid_declaration`, detail `person_only`. Any other tool surface
   (MCP) must refuse it the same way.
7. **Bounds.** At most 8 pending challenges of one kind per subject and session, and 4 pending
   grants; a new one drops the oldest of that session, and expired ones are dropped. `LocalStepUp`
   keeps 4 tickets per session, refuses a sixteenth for one subject (`step_up_busy`), and allows
   5 attempts per ticket.
8. **Store.** `CredentialStore` keeps credentials and pending challenges and grants
   (`batten.presence.CredentialStore`). `take` is atomic: two takers of one key get it once.
   `used` is a compare-and-set on the counter; a shared store does it in one statement.
9. **Browser routes** (`batten.presence.presence_routes`), each a `POST` of JSON, under `/api/presence/`:

   | Route | Body | Answer |
   | --- | --- | --- |
   | `step-up` | `{}` | `{"ticket"}` |
   | `step-up/finish` | `{"ticket", "proof"}` | `{"grant"}` |
   | `registration-options` | `{"grant"}` | WebAuthn creation options |
   | `register` | `{"grant", "credential"}` | `{"credential_id"}` |
   | `challenge` | `{"operation", "inputs"}` | WebAuthn request options, for a person-only operation only |

   Any refusal, a failed attestation included, is `403 {"code": "denied"}` and says no more; a
   malformed body is `400`. The operation route takes `presence`, an object, next to `inputs`.
10. **Evidence.** Each is captured through `Observations`, with the code in the audit facts:

    | Event | Frame | Facts |
    | --- | --- | --- |
    | Admitted person-only call | the operation's own frame | `presence: true`, `presence_credential`, `presence_challenge` (first 32 hex of its SHA-256), `presence_digest` |
    | Step-up finished or refused | `presence:step_up` | the refusal code |
    | Enrollment, or its refusal | `presence:enroll` | `presence_credential`, or the refusal code |
    | Counter went back | `presence:suspect`, `denied` | `counter_rollback`, `presence_credential`; notice `suspect` |
    | Operator removal (`Presence.remove`) | `presence:remove` | `presence_credential`; notice `removed` |
    | A notice that raised | `presence:notice`, `denied` | `notice_failed`; the step it reports stands |

    `presence_credential` is `credential_ref(id)`, the first 32 hex of the SHA-256 of the id. The
    assertion itself is not kept.
11. **Hosting.** The relying party has one exact origin, of the top-level page, and its RP id is
    that origin's host (`RelyingParty` refuses anything else). HTTPS is required off loopback. A
    browser refuses WebAuthn on an IP-address origin, so a loopback host uses `localhost`. The
    page must not be framed (`frame-ancestors 'none'`, which the local ASGI guard sends); a framed
    assertion is refused. Behind a single-sign-on proxy such as a Databricks App, the proxy's
    sign-in is not the step-up (rule 5). A custom domain is a different RP id: credentials
    enrolled under one host do not work under another, so a host that changes domain must enroll
    again.
12. **Attestation.** Attestation is `none`: any authenticator can enroll after a step-up, a
    software one included, and the user-verified flag is the authenticator's own claim. Backup
    and synchronisation flags are not stored. A deployment that must restrict authenticator models
    needs attestation verification, which this version does not do.

### Step-up providers

| Provider | `start` | `finish` | For |
| --- | --- | --- | --- |
| `LocalStepUp` | Hands a one-time code to the sink the host was given | Compares it, constant time, for the same subject and session, once, within 5 minutes | Tests and local applications; not a production control |
| IdP (not built) | OIDC authorization-code request with `prompt=login`, `max_age=0`, second factor asked | ID token signature, audience, nonce, `auth_time`, `amr` | The Databricks host (SD-036 question 1) |

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Person-only operation, no verifier | `Host(...)` | `ValueError` |
| Person-only operation with a selection kind | `Operation(...)` | `ValueError` |
| Not a person, delegated, or no session | gate | `denied: person_only` |
| Cursor or confirmation on the call | gate | `denied: presence_unbound` |
| No assertion | gate | `denied: presence_required` |
| Assertion refused | gate | `denied: presence_invalid` or `denied: cross_origin` |
| Store failed | gate | `unavailable: presence_unavailable` |
| Tool names a person-only operation | Tether admission | `invalid_declaration: person_only` |
| Enrollment step refused | route | `403 denied`; the code is in the audit facts |

## Conformance

1. A person-only operation without an assertion is refused and does not run, in every phase
   (`tests/presence/test_gate.py`, `tests/presence/test_proving_experiment.py`).
2. A service, batch, delegated or sessionless actor is refused, at the gate and by the verifier
   itself; a cursor or confirmation is refused.
3. An assertion is admitted once; a replay, another operation, other inputs, another subject's
   credential, another session, an expired or dropped challenge, a framed page, a removed or
   suspect credential, a missing user-verified flag and a lost counter race are each refused
   (`tests/presence/test_presence.py`, `tests/presence/test_presence_guards.py`).
4. A counter that goes back on a valid signature marks the credential suspect, captured and
   announced; an unsigned one does not.
5. Enrollment without a grant, with a guessed, spent, expired or another person's or session's
   grant, with another grant's challenge, a framed page, a known credential id, or past ten
   credentials is refused with its code captured, and stores nothing.
6. `LocalStepUp` codes are single-use, for one subject and session, and expire; another session
   cannot push out the person's ticket (`tests/presence/test_local_step_up.py`).
7. Tether admission refuses a person-only tool, and a tool built past admission is refused at
   the gate (`tests/presence/test_proving_experiment.py`).
8. The proving experiment of SD-036 section 6 (`tests/presence/test_proving_experiment.py`).
