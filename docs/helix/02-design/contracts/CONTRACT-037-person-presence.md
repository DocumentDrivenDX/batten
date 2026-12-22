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
**Version**: 0.1.0
**Related**: [SD-036](../solution-designs/SD-036-person-only-operations-and-passkeys.md) (threat
model and slices), [CONTRACT-001](CONTRACT-001-public-host-api.md) (the gate),
[CONTRACT-032](CONTRACT-032-operations-as-model-tools.md) and
[CONTRACT-033](CONTRACT-033-agent-sessions.md) (tools)
**Status**: Rules 1 to 9 are built and tested with software authenticators, on the portable host
and the local ASGI app. The PostgreSQL store and an IdP step-up provider are not built (SD-036
slices 3 and 4); the Databricks host does not serve presence yet.

## Purpose

Some operations are a person's own decision. This contract lets an application declare them, and
makes the gate admit them only with a passkey assertion made for that one call, by an
authenticator the person enrolled after a fresh step-up sign-in. A bearer credential, whoever
holds it, is not enough.

## Normative Surface

### Declaration

| Name | Meaning |
| --- | --- |
| `Operation.person_only: bool = False` | The operation needs presence (rule 2) |
| `OperationCall.presence: Mapping[str, object] \| None` | The browser's `PublicKeyCredential` (an assertion) as JSON; never logged |
| `HostServices.presence: PresenceVerifier \| None` | The verifier the gate asks; required when any operation is person-only |
| `PresenceVerifier.verify(call) -> str \| None` | `None` to admit, or a refusal code |

### Rules

1. **Construction.** `Host` refuses a configuration with a person-only operation and no
   `HostServices.presence`.
2. **The gate.** For a person-only operation in `phase: invoke`, after `Identity.check` and before
   any entitlement read or dispatch, `Host.invoke` refuses:
   - an actor that is not `kind="person"`, or that carries a delegation: `denied: person_only`;
   - a call with no `presence`: `denied: presence_required`;
   - a call the verifier does not admit: `denied: <code>` (`presence_invalid`).
   `phase: observe` needs no assertion. Every refusal is captured like any other.
3. **Challenge.** For application `A`, subject `S`, operation `O` and inputs `I`:

   ```text
   digest    = hex(sha256(canonical({"operation": O, "inputs": I})))
   binding   = sha256(UTF-8("batten.presence/1\n" + A + "\n" + S + "\n" + O + "\n" + digest))
   challenge = nonce || binding        nonce: 32 random bytes; 64 bytes in all
   ```

   `canonical` is JSON with keys sorted by code point, no whitespace, UTF-8, no NaN or infinity.
   `batten.presence.inputs_digest` and `batten.presence.challenge_binding` compute them.
4. **Verification.** The verifier admits an assertion only when all hold:
   - the client data's challenge is 64 bytes, and its nonce names a pending challenge, which is
     taken (single-use) whether or not the rest holds;
   - that challenge is unexpired (120 seconds), and was issued for the same `A`, `S`, `O` and
     digest, recomputed from the call;
   - the binding half equals the recomputed binding;
   - the credential belongs to `S`, and is neither removed nor suspect;
   - the WebAuthn checks pass with user verification required: type `webauthn.get`, origin, RP id
     hash, user present and verified flags, signature over the stored public key;
   - the signature counter grew, unless both it and the stored one are zero. A counter that went
     back marks the credential suspect.
5. **Enrollment.** A credential is added only by these steps, all with a signed-in person (no
   delegation, `kind="person"`) in the browser ingress:
   1. a step-up: `StepUp.start` then `StepUp.finish` succeed for the actor and its session, and the
      host issues an **enrollment grant**: 32 random bytes, single-use, 5 minutes, bound to the
      subject and a hash of the session reference;
   2. registration options for the grant (user verification required, the subject's credentials
      excluded); the grant is not spent;
   3. registration: the grant is taken, the attestation response is verified against the pending
      registration challenge (origin, RP id, user verification), and the credential is stored for
      the subject.
   Enrollment is not an operation. It is captured as `presence:enroll`, succeeded or denied, and a
   success calls the application's enrollment notice with the subject and credential id.
6. **Never a tool.** Tether admission refuses an agent declaration with a tool entry naming a
   person-only operation: `invalid_declaration`, detail `person_only`. Any other tool surface
   (MCP) must refuse it the same way.
7. **Bounds.** At most 8 pending challenges and 4 pending step-ups per subject; a new one drops the
   oldest. A local step-up allows 5 attempts.
8. **Store.** `CredentialStore` keeps credentials and pending challenges and grants
   (`batten.presence.CredentialStore`). `take` is atomic: two takers of one key get it once.
9. **Browser routes** (`batten.presence.presence_routes`), each a `POST` of JSON, under `/api/presence/`:

   | Route | Body | Answer |
   | --- | --- | --- |
   | `step-up` | `{}` | `{"ticket"}` |
   | `step-up/finish` | `{"ticket", "proof"}` | `{"grant"}` |
   | `registration-options` | `{"grant"}` | WebAuthn creation options |
   | `register` | `{"grant", "credential"}` | `{"credential_id"}` |
   | `challenge` | `{"operation", "inputs"}` | WebAuthn request options, for a person-only operation only |

   A refusal is `403 {"code": "denied"}` and says no more. The operation route takes `presence`
   next to `inputs`.

### Step-up providers

| Provider | `start` | `finish` | For |
| --- | --- | --- | --- |
| `LocalStepUp` | Hands a one-time code to the sink the host was given | Compares it, constant time | The local host and tests; not a production control |
| IdP (not built) | OIDC authorization-code request with `prompt=login`, `max_age=0`, second factor asked | ID token signature, audience, nonce, `auth_time`, `amr` | The Databricks host (SD-036 question 1) |

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Person-only operation, no verifier | `Host(...)` | `ValueError` |
| Not a person, or delegated | gate | `denied: person_only` |
| No assertion | gate | `denied: presence_required` |
| Assertion refused | gate | `denied: presence_invalid` |
| Tool names a person-only operation | Tether admission | `invalid_declaration: person_only` |
| Enrollment step refused | route | `403 denied` |

## Conformance

1. A person-only operation without an assertion is refused and does not run
   (`tests/presence/test_gate.py`).
2. A service, batch or delegated actor is refused before the verifier is asked.
3. An assertion is admitted once; a replay, another operation, other inputs, another subject's
   credential, an expired challenge, a removed or suspect credential, and a missing user-verified
   flag are each refused (`tests/presence/test_presence.py`).
4. A counter that goes back marks the credential suspect.
5. Enrollment without a grant, with a guessed, spent, expired or another person's grant is refused,
   and stores nothing.
6. Tether admission refuses a person-only tool, and a tool built past admission is refused at
   the gate (`tests/presence/test_proving_experiment.py`).
7. The proving experiment of SD-036 section 6 (`tests/presence/test_proving_experiment.py`).
