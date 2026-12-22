---
ddx:
  id: SD-036
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
---

# SD-036: Person-only operations and passkeys

**Status**: Proposed. Slices 1 and 2 are built in portable `batten` and on the local host, with
software authenticators in tests. Slices 3 and 4 are not built. The normative surface is
[CONTRACT-037](../contracts/CONTRACT-037-person-presence.md).

## 1. The question

An application that lets agents act for a person must keep some acts for the person alone: approving
a candidate, attesting a document, changing a roster. Today the gate asks only "who is the actor, and
may they call this operation". An agent working with a person's credential (a session cookie, a
forwarded access token, a CLI token behind an MCP bridge) is that person as far as the gate can tell,
so it can make every decision the person can.

What is asked:

1. An operation can be declared **person-only**. The gate admits it only with a fresh passkey
   assertion (WebAuthn with user verification) over a challenge that names the operation and a digest
   of its inputs.
2. A person-only operation is never offered as a tool: not through Tether, not through MCP.
3. A passkey is enrolled only in an interactive browser session, right after a fresh sign-in with
   step-up, never through MCP or any token-authenticated call. Each enrollment is audited and the
   person and an owner are told.
4. A proving experiment: an agent holding the person's own credential is refused on every person-only
   call and on enrollment, over every surface it can reach. The same person on the page with a passkey
   succeeds.

## 2. What exists today

- **The gate.** `Host.invoke` asks `Identity.check(actor, operation)`, then any resource entitlement
  (CONTRACT-035), then dispatches. Every surface (the browser ingress, Tether tools, jobs) calls it.
- **Actors.** `Actor` has a subject, a session reference, a kind (`person`, `service`, `batch`) and an
  unused delegation field. Nothing in it says whether a human is present.
- **Credentials.** The local host signs a person in with a cookie. The Databricks host trusts the Apps
  proxy's forwarded headers and holds the forwarded access token for one request. A browser request
  and a bearer-token request through the proxy carry the same headers; the host cannot tell them
  apart.
- **Tools.** Tether tools are declared per agent (CONTRACT-033) and call `Host.invoke_scoped`
  (CONTRACT-032). MCP is not built (a separate record).
- **No WebAuthn, no step-up.** Batten has no credential store, no challenge and no notion of a fresh
  sign-in.

## 3. Threat model

### 3.1 Assets

- **A person's decision**: the effect of a person-only operation (an approval, an attestation, a
  roster change), and the record that the person made it.
- **The enrolled credential set**: whoever can add a credential to a person can make every decision
  that person can make, from then on.

### 3.2 Actors and what they hold

| Actor | Holds | Trusted for |
| --- | --- | --- |
| The person | Their browser, an authenticator with user verification, their IdP sign-in and second factor | Their own decisions |
| An agent acting for the person | Any bearer credential the person handed over or that leaks: a session cookie, a forwarded or CLI token, an MCP bridge token. It can script HTTP, run a headless browser and run a software authenticator | Drafting only |
| A compromised application page or dependency | Script in the application's origin | Nothing; out of scope (3.5) |
| The host operator | The database, the host's configuration | Running the host; not the person's decisions (3.5) |

### 3.3 Trust boundaries

1. The gate (`Host.invoke`): every surface reaches an operation through it.
2. The authenticator: the private key never leaves it, and it signs only after user verification.
3. The step-up sign-in: an interactive IdP sign-in with a second factor, which a bearer credential
   cannot complete.

### 3.4 Threats and responses

| Id | Threat | Response | Where |
| --- | --- | --- | --- |
| T1 | The agent calls a person-only operation directly over HTTP with the person's credential | The gate refuses any call without a valid assertion: `denied: presence_required` | Gate, CONTRACT-037 rule 2 |
| T2 | The agent calls it as a Tether or MCP tool | Admission refuses a tool entry that names a person-only operation; if one were built anyway, the gate still refuses it for want of an assertion | Tether admission and the gate |
| T3 | The agent replays an assertion the person made earlier | Each challenge is single-use and expires in 120 seconds; the host consumes it on the first verification, valid or not | Challenge store |
| T4 | The agent gets the person to approve one thing and spends the assertion on another (other inputs, other operation) | The challenge binds the application, subject, operation and the SHA-256 digest of the canonical inputs; the gate recomputes all of them from the call | CONTRACT-037 challenge |
| T5 | The agent enrolls its own software authenticator with the person's credential | Enrollment needs an enrollment grant, given only after a fresh step-up sign-in that the bearer credential cannot complete. Enrollment is not an operation, so no tool or token surface reaches it | Enrollment routes and the step-up port |
| T6 | The agent asks for the step-up and waits for the person to finish it | The grant is bound to the subject and to the browser session that asked for it, is single-use and lasts 5 minutes. A person who finishes a step-up they did not start has been phished; the audit record and the notice to the person and an owner are the detection (3.5) | Step-up port |
| T7 | A cloned authenticator | The signature counter must grow when it is not zero; a counter that goes back refuses the assertion and the credential is marked suspect | Verifier |
| T8 | A credential registered to one person used for another | A credential belongs to one subject; the gate refuses an assertion whose credential is not the actor's | Verifier |
| T9 | A service, batch or delegated actor (a job, an application's own server) calls a person-only operation | Refused: `denied: person_only`, before any assertion is read | Gate |
| T10 | Another origin or relying party (a phishing page) asks the authenticator for an assertion | The verifier checks the origin and the RP id hash; an authenticator does not release a credential to another RP id | Verifier, WebAuthn |
| T11 | Enumeration: the agent learns which credentials a person has | Challenge options list the person's own credential ids only to that person's session; ids are random and carry no other data | Routes |
| T12 | Denial of service: the agent requests challenges or step-ups in a loop | Pending challenges and step-ups are bounded per subject; the oldest is dropped | Challenge store, step-up port |

### 3.5 Out of scope, stated

- **Script in the application's own origin.** A page that runs hostile script can show the person one
  thing and ask the authenticator to sign the challenge for another. The challenge binds what is
  signed, not what is shown. The application's page must render the operation and inputs it asks
  the person to confirm from the same data it submits; CSP (`script-src 'self'`) is the host's part.
- **A phished step-up.** If the person completes a step-up that the agent started, the agent can
  enroll. The record and the notices make that visible; preventing it is the IdP's job.
- **The operator.** The operator can change the database. Audit and the notices are the control.
- **The local host's step-up.** The local host is a loopback developer host. Its step-up provider
  hands a one-time code to an out-of-band sink (the operator's terminal, a test). It shows the shape;
  it is not a production control.

## 4. The design

### 4.1 Person-only operations

`Operation.person_only` declares one. The host refuses at construction a person-only operation when
it has no presence verifier. In `Host.invoke` the check comes after `Identity.check` and before any
entitlement read:

1. the actor is a `person` with no delegation, else `denied: person_only`;
2. the call carries an assertion, else `denied: presence_required`;
3. the verifier accepts it for this application, subject, operation and inputs, else
   `denied: presence_invalid`.

Only `phase: invoke` needs an assertion. `phase: observe` reads an outcome and has no effect.

The assertion rides on `OperationCall.presence`, a JSON object (the browser's
`PublicKeyCredential` as JSON). It is never stored with the call and never logged.

### 4.2 Challenges

```text
digest  = sha256(canonical JSON of {"operation": <id>, "inputs": <inputs>})
binding = sha256("batten.presence/1\n" + application + "\n" + subject + "\n" + operation + "\n" + digest)
challenge = nonce (32 random bytes) || binding (32 bytes)
```

The challenge itself names the operation and the digest, so an assertion is evidence on its own: a
reviewer holding the signed client data, the public key and the call can check it without the
host's memory. The host also keeps the pending challenge by nonce, single-use, for 120 seconds.

### 4.3 Enrollment

Enrollment is three browser requests, none of them an operation:

1. **Step-up.** The page asks for a step-up. The step-up provider starts a fresh sign-in with a second
   factor and, when it is finished, the host issues an **enrollment grant** bound to the subject and
   that browser session: random, single-use, 5 minutes.
2. **Options.** With the grant, the page asks for registration options: user verification required,
   a discoverable credential preferred, the person's existing credentials excluded.
3. **Register.** With the grant and the authenticator's response, the host verifies the attestation
   (origin, RP id, challenge, user verification) and stores the credential. The grant is spent. The
   host records `presence:enroll` in the audit log and calls the enrollment notice with the subject
   and the credential id, for the application to tell the person and an owner.

In this slice only the operator removes a credential, through the store; it is then refused at once.
Removal by the person is question 3.

### 4.4 Step-up providers

`StepUp` is a port with `start(actor, session) -> ticket` and `finish(actor, session, ticket,
proof) -> bool`.

- **Local** (`LocalStepUp`): `start` hands a one-time code to a sink the host was given (the
  operator's terminal); `finish` compares it. Five attempts, five minutes.
- **IdP** (slice 4, not built): an OpenID Connect authorization-code flow with `prompt=login` and
  `max_age=0`, asking for a second factor; `finish` verifies the ID token's signature, audience,
  nonce, `auth_time` and that `amr` names a second factor. On the Databricks host this needs an
  application registration in the IdP, its secret through `batten.secrets`, and egress to the IdP
  (question 1).

### 4.5 Never a tool

Tether admission refuses an agent declaration whose tool names a person-only operation
(`invalid_declaration: person_only`). An MCP catalog (a separate record) must do the same; the gate
refuses such a call anyway, since no tool can carry an assertion made for it.

### 4.6 Credential store

`CredentialStore` keeps credentials (id, subject, public key, signature counter, transports,
created, last used, suspect, removed) and pending challenges and grants. `MemoryCredentialStore`
ships now. A PostgreSQL store is slice 3: the host's identity schema, so every instance of an
application shares credentials and single-use challenges.

## 5. Slices

| Slice | Content | State |
| --- | --- | --- |
| 1 | `Operation.person_only`, `OperationCall.presence`, the gate check, Tether admission, challenge derivation, verification with `webauthn` | Built |
| 2 | Enrollment with the step-up port, `LocalStepUp`, memory store, browser routes on the local host, the proving experiment | Built |
| 3 | PostgreSQL credential store in the host's identity schema; multi-instance single-use challenges | Not built |
| 4 | IdP step-up on the Databricks host; routes behind the Databricks gate; a browser page that asks for a passkey | Not built |

## 6. The proving experiment

`tests/presence/test_proving_experiment.py`, against the local host's real ASGI app and the real gate:

- An agent holding the person's signed-in session calls each person-only operation over HTTP with no
  assertion, with an assertion made for other inputs, with one made for another operation, with one
  already spent, and with one made by an authenticator enrolled to another person. Every call is
  refused and recorded; no effect runs.
- The same agent calls them as Tether tools: admission refuses the declaration. A tool built past
  admission is refused at the gate.
- The agent tries to enroll a software authenticator with the session alone: without a grant, with a
  guessed grant, with a grant from another person's step-up, and with a spent grant. Every attempt is
  refused and no credential is stored.
- The person steps up, enrolls an authenticator, asks for a challenge for the exact inputs, signs it
  and calls the operation: it succeeds, once.

What it does not prove: MCP (not built, so not reachable), the Databricks host (no step-up provider
there yet), and a real platform authenticator (tests use a software authenticator that implements
the same signatures). A browser also refuses WebAuthn on an IP-address origin, and the local host's
origin is `http://127.0.0.1:<port>`, so a real passkey cannot be used on it as it stands (question 4).

## 7. Questions

1. **IdP step-up on Databricks.** The Apps proxy does not tell the host how recently or how strongly
   the person signed in. Recommendation: batten runs its own OIDC authorization-code flow against the
   workspace's IdP for step-up only, with an application registration the workspace operator makes,
   asking for a second factor and `max_age=0`. Needs the operator's registration, a secret, and an
   egress approval for the IdP host.
2. **Who is told of an enrollment.** The host calls a notice hook with the subject and credential id.
   Recommendation: the application decides the owner; batten's notifications (CONTRACT-022) carry it.
3. **Removal by the person without a step-up.** Recommendation: removing a credential also needs a
   grant, so an agent cannot strip a person's passkeys to force a re-enrollment it then phishes.
4. **A local origin a browser accepts.** Recommendation: let the local host also serve
   `http://localhost:<port>` as its origin when presence is on, with `localhost` as the RP id; the
   loopback guard stays as it is.
