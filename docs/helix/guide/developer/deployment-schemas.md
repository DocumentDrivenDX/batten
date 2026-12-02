<!-- helix:publish audience=developer page=deployment-schemas kind=how-to voice=onboarding budget=800 reviewed=2026-12-02/guide_review/- -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:0c5b93fde38d1554 -->
<!-- helix:source docs/helix/02-design/schemas/batten.application.package.json sha256:a4861fba5873f45e -->
<!-- helix:source docs/helix/02-design/schemas/batten.host.package.json sha256:de5e2d4f22311c55 -->
<!-- helix:source docs/helix/02-design/schemas/batten.environment.package.json sha256:2d4d839a529ed543 -->
<!-- helix:source docs/helix/02-design/schemas/timesheets.example.umf.json sha256:f2992818b986f540 -->
<!-- helix:source docs/helix/02-design/schemas/application.example.umf.json sha256:8b03468b9ed228e1 -->
<!-- helix:source docs/helix/02-design/schemas/host.example.umf.json sha256:771f4eb4166d6d2a -->
<!-- helix:source docs/helix/02-design/schemas/environments.examples.umf.json sha256:5a1a4ca26ff59c11 -->

# Use the deployment schemas

Batten's proposed deployment vocabularies connect a portable UMF application to a host and an environment. You can validate the example documents with UMF today. The proposal specifies future semantic admission and deployment behavior.

## 1. Keep the portable app separate

Start with the app exported by your authoring tool. UMF modules declare records, fields, keys and relationships. Versioned extensions can describe application rules, actions and screens. The fabricated example models a timesheet entry with a primary key. [Open the portable app example](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/timesheets.example.umf.json).

The deployment documents use the UMF envelope with an empty modules array. Each payload sits under its vocabulary ID in extensions. The Batten packages supply JSON Schemas for those payloads. Their properties remain extension data in the UMF document.

## 2. Describe what the app needs

Create a batten.application document. Choose an SDK series at deployment time and declare capability requirements. Pin the portable app in the artifact inventory with its document ID and SHA-256 of the original file bytes. Add any prepared execution or UI artifacts the release needs.

Studio can author the portable declaration using its UMF vocabulary versions. A Studio workflow that authors a procedural extension targets an exact Batten SDK and dependency closure. [Open the composition example](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/application.example.umf.json) · [Application package](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/batten.application.package.json).

## 3. Choose how the host provides it

Create a batten.host document. Select the host mode, installed modules, trusted identity binding and limits. Bind the required capabilities to providers, specifying placement, ownership and resource handles. Each binding identifies the consumer composition descriptor by ID and digest and names the requirement it satisfies. [Open the host example](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/host.example.umf.json) · [Host package](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/batten.host.package.json).

## 4. Bind a release to an environment

Create a batten.environment document. Pin the composition descriptor and host by document ID, version and digest. Copy the portable release reference from the composition's artifact inventory into the environment's release field.

After editing the portable app, hash its original file bytes again. Update and hash the composition descriptor, then update and hash the host profile. Update the environment last.

An environment binding overrides a host binding only when the consumer artifact and requirement ID both match. Define who can use, manage and publish the app and whether publication needs approval. Map principals to roles declared by the pinned app. The timesheet example uses an empty role mapping because its model declares no roles. Use opaque references for secrets and data resources. [Open the environment example](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/environments.examples.umf.json) · [Environment package](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/schemas/batten.environment.package.json).

## 5. Validate before handing off

In each deployment document's vocabularies map, pin the package version to 0.1.0. The descriptor revision and the Batten SDK series are separate fields. Load the three package JSON files into a registry for UMF core 0.10.0.

Call Registry.register for each package, then call validateDocument with each parsed document and the same registry. Register any additional vocabularies that your portable app uses.

A missing release pin should produce EXTENSION_STRUCTURE. A valid shape can still have unchecked semantics. Verify the digests against the files you will supply and check that each binding names a requirement in its exact consumer. The runtime would also need to assess provider compatibility and check authority before applying an approved plan. [Read the deployment contract](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md).
