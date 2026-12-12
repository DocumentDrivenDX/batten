"""Fabricated native inventory so Lintel can pin operations without a query compiler.

The approval model is a table deployment, not generated-read-algebra/8, so this
inventory is not executable SQL. Resolvers still dispatch through the host.
"""

from __future__ import annotations

import hashlib
import json

from umf_access_generated_executor import (
    GeneratedFiles,
    GeneratedManifest,
    TargetBinding,
    TrustedArtifactRef,
    prepare_generated,
)


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def query_program(module: str, operation: str, source: str) -> dict[str, object]:
    program: dict[str, object] = {
        "status": "compiled",
        "version": "weft.table-operation/0.1",
        "module": module,
        "operation": operation,
        "binding": {"modelSha256": source},
        "modelSha256": source,
        "transport": {},
        "dbapiSql": "SELECT 1",
        "nativeDescriptionSql": "SELECT 1",
        "dbapiParameterOrder": [],
        "parameterSources": [],
        "outputs": [],
        "result": {"kind": "many"},
        "obligations": {},
    }
    return {
        "version": "weft.generated-query-program/1",
        "readiness": "export-only",
        "programDigest": digest(program),
        "program": program,
        "source": {"modelSha256": source, "module": module, "operation": operation},
        "target": {"id": "postgresql18", "modelSha256": source},
        "parameterOrder": [],
        "parameters": [],
        "parameterSources": [],
        "outputs": [],
        "obligations": {},
        "template": {},
    }


def native_source(
    module: str, source: str, operations: tuple[tuple[str, str], ...]
) -> dict[str, object]:
    configuration: dict[str, object] = {
        "schema": module,
        "module": module,
        "ownerRole": module + "_owner",
        "personRole": module + "_person",
        "batchRole": module + "_batch",
        "groupRoles": {},
    }
    return {
        "version": "umf.native-table-source/1",
        "bundleDigest": "c" * 64,
        "sourceDigest": source,
        "configurationDigest": digest(configuration),
        "configuration": configuration,
        "expectedCatalog": {"tables": [], "checks": []},
        "operations": [
            {"id": operation, "kind": kind} for operation, kind in operations
        ],
    }


def _files(
    module: str, source: str, operations: tuple[tuple[str, str], ...]
) -> tuple[GeneratedFiles, dict[str, dict[str, str]]]:
    documents = {
        "native/native-table-source.json": canonical(
            native_source(module, source, operations)
        )
    }
    programs: dict[str, dict[str, str]] = {}
    for operation, kind in operations:
        if kind != "query":
            continue
        path = f"programs/{operation}.json"
        documents[path] = canonical(query_program(module, operation, source))
        programs[operation] = {"kind": "query", "programPath": path}
    return GeneratedFiles.from_mapping(documents), programs


def _manifest(
    module: str,
    source: str,
    files: GeneratedFiles,
    programs: dict[str, dict[str, str]],
) -> tuple[GeneratedManifest, TrustedArtifactRef, TargetBinding]:
    target = TargetBinding("postgresql18", "pg18/1", "18", "d" * 64)
    payload: dict[str, object] = {
        "version": "weft.generated-execution/1",
        "artifactId": module,
        "source": {
            "documentId": module,
            "coreVersion": "0.10.0",
            "sha256": source,
            "moduleIds": [module],
            "bundleInputDigest": "e" * 64,
        },
        "generator": {
            "umfDistribution": "umf-core",
            "umfVersion": "0.10.0",
            "umfSourceDigest": "1" * 64,
            "weftDistribution": "weft-sql",
            "weftVersion": "0.4.54",
            "weftSourceDigest": "2" * 64,
            "abi": "weft.generated-execution/1",
        },
        "executor": {
            "abiMajor": 1,
            "minMinor": 0,
            "maxMinor": 0,
            "packageId": "umf-access-generated-executor",
        },
        "target": {
            "id": target.id,
            "profile": target.profile,
            "version": target.version,
            "bindingDigest": target.binding_digest,
        },
        "algebra": {},
        "programs": programs,
        "inventory": dict(files.inventory),
    }
    payload_digest = digest(payload)
    manifest = {
        **payload,
        "provenance": {
            "receiptDigest": "3" * 64,
            "issuer": "fabricated-build",
            "buildId": "fixture",
        },
    }
    artifact_digest = digest(manifest)
    manifest["artifactDigest"] = artifact_digest
    trusted = TrustedArtifactRef(
        module,
        artifact_digest,
        "3" * 64,
        payload_digest,
        source,
        target.binding_digest,
        files.inventory,
        "fabricated-build",
        "fixture",
    )
    return GeneratedManifest.from_json(canonical(manifest)), trusted, target


def native_table(module: str, source: str, operations: tuple[tuple[str, str], ...]):
    """Admit a native inventory whose operation ids and kinds match `operations`."""
    files, programs = _files(module, source, operations)
    manifest, trusted, target = _manifest(module, source, files, programs)
    executor = prepare_generated(manifest, files, trusted, target)
    return executor.native_table
