"""What a manifest's settings declare, parsed once, and the permissions that implies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from batten.agent import AgentDeclaration, parse_agents
from batten.browser import Declaration as BrowserDeclaration
from batten.browser import parse_declaration as parse_browser
from batten.directory import parse_directory
from batten.executables import Declaration as ExecutablesDeclaration
from batten.executables import parse_declaration as parse_executables
from batten.governed import SourceSpec, StatementSpec, parse_statements
from batten.governed import parse_settings as parse_governed
from batten.graph import GraphSpec, parse_graph
from batten.invitations import Declaration as InvitationsDeclaration
from batten.invitations import parse_declaration as parse_invitations
from batten.jobs import JobSpec, ScheduleSpec, parse_jobs, parse_schedules
from batten.messaging import Requirement as MessagingRequirement
from batten.messaging import parse_requirements as parse_messaging
from batten.model import AliasSpec, parse_aliases
from batten.network.egress import ConnectionSpec, parse_connections
from batten.notify import ChannelSpec as NotifySpec
from batten.notify import parse_channels
from batten.ontology import OntologySpec, parse_ontology
from batten.permissions import Draft
from batten.platform import Manifest, parse_manifest
from batten.realtime import ChannelSpec as RealtimeSpec
from batten.realtime import RealtimeError
from batten.realtime import parse_channels as parse_realtime
from batten.secrets import SecretRequirement, parse_requirements
from batten.storage import Requirement as StorageRequirement
from batten.storage import parse_requirements as parse_storage
from batten.tables.batch import BatchDeclaration, parse_batch_tables
from batten.vector import CollectionSpec, parse_collections

from ._people import parse_people


@dataclass(frozen=True)
class Declared:
    connections: tuple[ConnectionSpec, ...] = ()
    secrets: tuple[SecretRequirement, ...] = ()
    aliases: tuple[AliasSpec, ...] = ()
    channels: tuple[NotifySpec, ...] = ()
    realtime: tuple[RealtimeSpec, ...] = ()
    jobs: tuple[JobSpec, ...] = ()
    schedules: tuple[ScheduleSpec, ...] = ()
    sources: tuple[SourceSpec, ...] = ()
    statements: tuple[StatementSpec, ...] = ()
    messages: tuple[MessagingRequirement, ...] = ()
    collections: tuple[CollectionSpec, ...] = ()
    graph: GraphSpec | None = None
    platform: Manifest | None = None
    browser: BrowserDeclaration | None = None
    ontology: OntologySpec | None = None
    consumer: str = ""
    storage: tuple[StorageRequirement, ...] = ()
    agents: tuple[AgentDeclaration, ...] = ()
    people: bool = False
    batch: BatchDeclaration | None = None
    directory: frozenset[str] = frozenset()
    invitations: InvitationsDeclaration | None = None
    executables: ExecutablesDeclaration | None = None


def _consumer(settings: Mapping[str, object]) -> str:
    """The declared service consumer; the wiring validates the declaration strictly."""
    declared = settings.get("service_binding")
    name = declared.get("consumer") if isinstance(declared, Mapping) else None
    return name if isinstance(name, str) else ""


def _realtime(settings: Mapping[str, object]) -> tuple[RealtimeSpec, ...]:
    if "realtime" not in settings:
        return ()
    declared = settings["realtime"]
    if not isinstance(declared, Mapping) or set(declared) != {"channels"}:
        raise RealtimeError("invalid_request", "realtime")
    return parse_realtime(declared["channels"])


def parse_declared(settings: Mapping[str, object]) -> Declared:
    """Parse the settings the way `HostCapabilities` does, and keep only the specs."""

    return Declared(
        parse_connections(settings.get("connections", ())),
        parse_requirements(settings.get("secrets", ())),
        parse_aliases(settings["model"]) if "model" in settings else (),
        parse_channels(settings["channels"]) if "channels" in settings else (),
        _realtime(settings),
        parse_jobs(settings.get("jobs", ())),
        parse_schedules(settings.get("schedules", ())),
        parse_governed(settings["governed_data"])
        if "governed_data" in settings
        else (),
        parse_statements(settings.get("governed_data")),
        parse_messaging(settings["messaging"]) if "messaging" in settings else (),
        parse_collections(settings["vector_search"])
        if "vector_search" in settings
        else (),
        parse_graph(settings["graph_data"]) if "graph_data" in settings else None,
        parse_manifest(settings["platform_assets"])
        if "platform_assets" in settings
        else None,
        parse_browser(settings["browser"]) if "browser" in settings else None,
        parse_ontology(settings["ontology"]) if "ontology" in settings else None,
        _consumer(settings),
        parse_storage(settings["storage"]) if "storage" in settings else (),
        parse_agents(settings["agents"]) if "agents" in settings else (),
        "people" in settings and parse_people(settings["people"]),
        parse_batch_tables(settings["batch_tables"])
        if "batch_tables" in settings
        else None,
        parse_directory(settings["directory"])
        if "directory" in settings
        else frozenset(),
        parse_invitations(settings["invitations"])
        if "invitations" in settings
        else None,
        parse_executables(settings["executables"])
        if "executables" in settings
        else None,
    )


def _egress(declared: Declared) -> list[Draft]:
    """One request for each host, and one for each credential that goes to it, however many
    connections name them. The approver sees every method and the widest limits asked for."""
    found: dict[str, Draft] = {}
    by_host: dict[str, list[ConnectionSpec]] = {}
    for spec in declared.connections:
        if spec.host is None:
            key = f"egress/public/{spec.id}"
            found[key] = Draft(key, _public_params(spec), True, "external")
        else:
            by_host.setdefault(spec.host, []).append(spec)
    for host, specs in by_host.items():
        params: dict[str, object] = {
            "methods": sorted(frozenset[str]().union(*(s.methods for s in specs)))
        }
        for name in ("timeout_ms", "response_bytes"):
            asked = [getattr(s, name) for s in specs]
            if None not in asked:
                params[name] = max(asked)
        key = f"egress/host/{host}"
        found[key] = Draft(key, params, True, "external")
        for spec in specs:
            for key, name, value in (
                ("secrets/send", "purpose", spec.secret_purpose),
                ("egress/person", "audience", spec.person_audience),
            ):
                if value is not None:
                    pair = f"{key}/{value}@{host}"
                    drawn: dict[str, object] = {name: value, "host": host}
                    found[pair] = Draft(pair, drawn, True, "credential")
    return list(found.values())


def _public_params(spec: ConnectionSpec) -> dict[str, object]:
    """What the approver of the public-fetch connection sees: any public host on port 443,
    GET only, what leaves with each fetch, the rate asked for and any lower limits."""
    params: dict[str, object] = {
        "hosts": "any public host",
        "port": 443,
        "methods": ["GET"],
        "sends": "URL path and query, and values of the allowed headers up to 256 characters each, chosen by the application; any secret it may read can leave this way",
        "per_minute": spec.public_per_minute,
    }
    for name in ("timeout_ms", "response_bytes"):
        value = getattr(spec, name)
        if value is not None:
            params[name] = value
    return params


def _jobs(declared: Declared) -> list[Draft]:
    by_function: dict[str, dict[str, list[object]]] = {}
    for job in declared.jobs:
        entry = by_function.setdefault(job.function, {"jobs": [], "schedules": []})
        entry["jobs"].append(job.id)
    for item in declared.schedules:
        entry = by_function.setdefault(item.function, {"jobs": [], "schedules": []})
        entry["schedules"].append({
            "id": item.id,
            "when": item.when,
            "timezone": item.timezone,
        })
    return [
        Draft(f"jobs/run-as/{name}", dict(entry), True, "standing")
        for name, entry in sorted(by_function.items())
    ]


def _statements(declared: Declared) -> list[Draft]:
    """The approver sees the exact text and the tables behind its names; changing either is
    a new request."""
    tables = {s.id: s.table for s in declared.sources}
    return [
        Draft(
            f"governed/statement/{s.id}",
            {
                "text": s.text,
                "tables": {id: tables[id] for id in s.sources},
                "parameters": dict(s.parameters),
                "limit": str(s.limit),  # text, so a condition cannot claim to lower it
            },
            True,
            "data",
        )
        for s in declared.statements
    ]


def _storage(requirement: StorageRequirement) -> Draft:
    # Reading is routine; a requirement that can change or remove objects is data access.
    risk = "data" if requirement.operations & {"write", "delete"} else "routine"
    return Draft(
        f"storage/resource/{requirement.resource}",
        {
            "operations": sorted(requirement.operations),
            "features": sorted(requirement.features),
            "concurrency_domain": requirement.concurrency_domain,
        },
        True,
        risk,
    )


def _batch(declared: Declared) -> list[Draft]:
    """One request for each table command that runs as the application, not as the caller."""
    batch = declared.batch
    if batch is None:
        return []
    return [
        Draft(
            f"tables/batch/{name}",
            {"access": "write" if name in batch.writes else "read"},
            True,
            "data",
        )
        for name in sorted(batch.operations)
    ]


def _agents(declared: Declared) -> list[Draft]:
    """Each agent is asked for with its alias and step limit, and each of its tools apart
    (CONTRACT-033): a reviewer can approve the assistant and still refuse one operation."""
    found: list[Draft] = []
    for agent in declared.agents:
        params: dict[str, object] = {"alias": agent.alias, "max_steps": agent.max_steps}
        found.append(Draft(f"agent/session/{agent.id}", params, True, "data"))
        found += [
            Draft(
                f"agent/tool/{agent.id}/{entry.operation}",
                {"name": entry.name, "always_ask": entry.always_ask},
                True,
                "data",
            )
            for entry in agent.tools
        ]
    return found


def _invitations(declared: InvitationsDeclaration) -> Draft:
    """One permission for the whole declaration: what it lets the application's operations
    admit, so the approver sees every role an outsider could be given."""
    roles = {
        role: {
            "inviters": sorted(rule.inviters),
            "scopes": sorted(rule.scope_kinds),
            "sharedLink": rule.shareable,
            "joinFields": list(rule.fields),
        }
        for role, rule in sorted(declared.roles.items())
    }
    params = {"roles": roles, "joined": declared.joined}
    return Draft("invitations/admit/people", params, True, "external")


def drafts_from(
    declared: Declared,
    browser_hosts: Mapping[str, Sequence[str]] | None = None,
) -> tuple[Draft, ...]:
    """The permissions a manifest asks for, by capability. Deterministic and pure.
    `browser_hosts` names, per source id, the hosts of the operator's binding, so the
    browser draft shows what a render can reach; without it the list is empty."""
    found = _egress(declared) + _jobs(declared) + _agents(declared)
    found += [
        Draft(f"secrets/use/{s.purpose}", {}, s.required, "credential")
        for s in declared.secrets
    ]
    found += [
        Draft(
            f"model/alias/{a.id}",
            {
                "structured": a.structured,
                **(
                    {"max_output_tokens": a.max_output_tokens}
                    if a.max_output_tokens
                    else {}
                ),
            },
            True,
            "data",
        )
        for a in declared.aliases
    ]
    found += [
        Draft(
            f"notify/channel/{c.id}",
            {"kind": c.kind, "templates": list(c.templates)},
            True,
            "external",
        )
        for c in declared.channels
    ]
    found += [
        Draft(f"realtime/channel/{c.id}", {"scope": c.scope}, True, "routine")
        for c in declared.realtime
    ]
    found += [
        Draft(
            f"governed/table/{s.id}",
            {"table": s.table, "access": s.access, "columns": list(s.columns)},
            True,
            "data",
        )
        for s in declared.sources
    ]
    found += _statements(declared)
    found += [
        Draft(
            f"messaging/resource/{m.resource}",
            {
                "mode": m.mode,
                "operations": sorted(m.operations),
                "subscriptions": list(m.subscriptions),
            },
            True,
            "routine",
        )
        for m in declared.messages
    ]
    found += [
        Draft(
            f"messaging/stage/{m.resource}",
            {"mode": m.mode, "subscriptions": list(m.subscriptions)},
            True,
            "routine",
        )
        for m in declared.messages
        if "stage" in m.operations
    ]
    found += [
        Draft(
            f"vector/resource/{c.id}",
            {"dimensions": c.dimensions, "metric": c.metric}
            | ({"text": True} if c.text else {}),
            True,
            "routine",
        )
        for c in declared.collections
    ]
    found += [_storage(r) for r in declared.storage] + _batch(declared)
    if declared.people:
        found.append(Draft("people/read/roster", {}, True, "data"))
    found += [
        Draft(f"directory/read/{kind}", {}, True, "data")
        for kind in sorted(declared.directory)
    ]
    if declared.invitations is not None:
        found.append(_invitations(declared.invitations))
    if declared.graph is not None:
        graph = declared.graph
        params: dict[str, object] = {
            "node_types": sorted(graph.node_types),
            "edge_types": sorted(graph.edge_types),
            "history": graph.history,
        }
        found.append(Draft(f"graph/resource/{graph.graph}", params, True, "routine"))
        # Writes are a separate, riskier request than reading.
        found.append(Draft(f"graph/write/{graph.graph}", params, True, "data"))
    if declared.ontology is not None:
        found += [
            Draft(f"ontology/read/{m}", {}, True, "data")
            for m in sorted(declared.ontology.modules)
        ]
        found += [
            Draft(f"ontology/invoke/{a}", {}, True, "data")
            for a in sorted(declared.ontology.actions)
        ]
    if declared.consumer:
        found.append(
            Draft(
                f"services/consumer/{declared.consumer}",
                {"consumer": declared.consumer},
                True,
                "data",
            )
        )
    if declared.browser is not None:
        browser = declared.browser
        bound = browser_hosts or {}
        found += [
            Draft(
                f"browser/source/{s.id}",
                {
                    "connection": s.connection,
                    "formats": sorted(browser.formats),
                    "max_pages": browser.max_pages,
                    "hosts": sorted(bound.get(s.id, ())),
                },
                True,
                "external",
            )
            for s in browser.sources
        ]
    if declared.executables is not None:
        found += [
            Draft(
                f"executables/tool/{t.id}",
                {"args": list(t.args), "timeout_ms": t.timeout_ms, "network": "none"},
                True,
                "external",
            )
            for t in declared.executables.tools
        ]
    if declared.platform is not None:
        found += [
            Draft(
                f"platform/requirement/{r.id}",
                {
                    "access": list(r.access),
                    "interface": [r.interface.id, r.interface.version],
                },
                r.required,
                "data",
            )
            for r in declared.platform.requirements
        ]
    return tuple(found)


def permission_drafts(
    settings: Mapping[str, object],
    browser_hosts: Mapping[str, Sequence[str]] | None = None,
) -> tuple[Draft, ...]:
    """The permissions a manifest's capability settings ask for; submit them to the ledger.
    An external host caller that holds the operator's browser binding passes `browser_hosts`;
    a caller without one submits browser requests that name no hosts."""
    return drafts_from(parse_declared(settings), browser_hosts)


def guard_names(declared: Declared) -> dict[str, str]:
    """The one declared name behind a graph's and a consumer's operations."""
    names: dict[str, str] = {}
    if declared.graph is not None:
        names["graph"] = declared.graph.graph
    if declared.consumer:
        names["services"] = declared.consumer
    return names
