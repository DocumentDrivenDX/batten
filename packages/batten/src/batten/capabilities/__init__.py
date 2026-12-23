"""Host wiring for every declared capability.

A host admits an application's declared settings against its bindings once (and against
the permission ledger, when one is bound), then hands each invocation a context whose
clients are bound to that invocation's live scope and write their audit through the host's
required capture. Every capability the SDK ships comes through `HostCapabilities`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from batten.agent import check_aliases
from batten.browser import Browser
from batten.contracts import Actor, ExecutionScope
from batten.governed import Catalog, GovernedError, parse_statements
from batten.governed import parse_settings as parse_governed
from batten.graph import Graph, GraphError, GraphSpec, parse_graph
from batten.jobs import (
    Jobs,
    JobsError,
    JobSpec,
    ScheduleSpec,
    parse_jobs,
    parse_schedules,
)
from batten.messaging import Messaging, MessagingError, Requirement
from batten.messaging import parse_requirements as parse_messaging
from batten.model import AliasSpec, ModelError, Models, parse_aliases
from batten.network.egress import Authority as EgressAuthority
from batten.network.egress import Egress, EgressError, parse_connections
from batten.notify import (
    ChannelSpec,
    Notifications,
    NotifyError,
    parse_channels,
)
from batten.ontology import (
    Ontology,
    OntologyError,
    OntologySpec,
    parse_ontology,
)
from batten.platform import Assets
from batten.realtime import ChannelSpec as RealtimeChannelSpec
from batten.realtime import Realtime, RealtimeError
from batten.realtime import parse_channels as parse_realtime
from batten.secrets import Secrets, create_secrets, parse_requirements
from batten.services import Services
from batten.vector import CollectionSpec, VectorError, Vectors, parse_collections

from . import _builders as builders
from ._assets import PlatformAssets, PlatformBindingConfig
from ._authority import (
    Capture,
    EgressAudit,
    NoSource,
    ScopeGate,
    SecretsAuthority,
)
from ._bindings import (
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PersonTokens,
    RealtimeBindingConfig,
    SecretsBinding,
    StorageBindingConfig,
    VectorBindingConfig,
)
from ._browser import BrowserBindingConfig, BrowserWiring
from ._declared import Declared, drafts_from, parse_declared, permission_drafts
from ._directory import DirectoryBindingConfig, DirectoryWiring
from ._executables import ExecutablesBindingConfig, ExecutablesWiring
from ._hooks import (
    Context,
    ContextFactory,
    Hook,
    HookedExecution,
    Proceed,
    with_hooks,
)
from ._invitations import (
    Caller,
    Entitled,
    Invitations,
    InvitationsBindingConfig,
    InvitationsWiring,
    InvitationView,
    Issued,
)
from ._people import PeopleBindingConfig, PeopleError, PeopleWiring, Person, Roster
from ._permissions import PermissionBindingConfig, PermissionRuntime
from ._services import ServicesBindingConfig, ServicesWiring
from ._storage import ScopedClients, StorageWiring
from ._tables import BatchTablesBindingConfig, BatchTablesWiring

SETTINGS_KEYS = frozenset({
    "secrets",
    "connections",
    "ontology",
    "jobs",
    "schedules",
    "channels",
    "graph_data",
    "realtime",
    "governed_data",
    "model",
    "vector_search",
    "messaging",
    "platform_assets",
    "browser",
    "executables",
    "service_binding",
    "storage",
    "people",
    "batch_tables",
    "directory",
    "invitations",
    "agents",  # served by batten.tether, which validates it at admission
})


class InvocationContext(ScopedClients["HostCapabilities"]):
    """Satisfies `SecretsContext`, `EgressContext` and every capability context for one live scope."""

    def __init__(self, owner: HostCapabilities, scope: ExecutionScope):
        super().__init__(owner, scope)

    def services(self) -> Services:
        return self._once("services", self._owner.service_binding.build)

    def assets(self) -> Assets:
        return self._once("assets", self._owner.platform.build)

    def messaging(self) -> Messaging:
        return self._once("messaging", self._owner.build_messaging)

    def browser(self) -> Browser:
        return self._once("browser", self._owner.browser.build)

    def vectors(self) -> Vectors:
        return self._once("vectors", self._owner.build_vectors)

    def models(self) -> Models:
        return self._once("models", self._owner.build_models)

    def catalog(self) -> Catalog:
        return self._once("catalog", self._owner.build_catalog)

    def realtime(self) -> Realtime:
        return self._once("realtime", self._owner.build_realtime)

    def graph(self) -> Graph:
        return self._once("graph", self._owner.build_graph)

    def notify(self) -> Notifications:
        return self._once("notify", self._owner.build_notify)

    def jobs(self) -> Jobs:
        return self._once("jobs", self._owner.build_jobs)

    def ontology(self) -> Ontology:
        return self._once("ontology", self._owner.build_ontology)

    def secrets(self) -> Secrets:
        return self._once("secrets", self._owner.build_secrets)

    def egress(self) -> Egress:
        return self._once(
            "egress", lambda scope: self._owner.build_egress(scope, self.secrets())
        )


class HostCapabilities:
    """Admit declared settings against bindings, then issue per-invocation contexts."""

    def __init__(
        self,
        gate: ScopeGate,
        capture: Capture,
        settings: Mapping[str, object],
        *,
        secrets: SecretsBinding | None = None,
        egress: EgressBinding | None = None,
        ontology: OntologyBindingConfig | None = None,
        jobs: JobsBindingConfig | None = None,
        notify: NotifyBindingConfig | None = None,
        graph: GraphBindingConfig | None = None,
        realtime: RealtimeBindingConfig | None = None,
        governed: GovernedBindingConfig | None = None,
        model: ModelBindingConfig | None = None,
        vector: VectorBindingConfig | None = None,
        messaging: MessagingBindingConfig | None = None,
        platform: PlatformBindingConfig | None = None,
        browser: BrowserBindingConfig | None = None,
        executables: ExecutablesBindingConfig | None = None,
        services: ServicesBindingConfig | None = None,
        storage: StorageBindingConfig | None = None,
        people: PeopleBindingConfig | None = None,
        batch_tables: BatchTablesBindingConfig | None = None,
        directory: DirectoryBindingConfig | None = None,
        invitations: InvitationsBindingConfig | None = None,
        permissions: PermissionBindingConfig | None = None,
    ) -> None:
        if not set(settings) <= SETTINGS_KEYS:
            raise ValueError("unknown capability setting")
        declared = parse_declared(settings) if permissions else Declared()
        asked = drafts_from(declared)
        self.permissions = PermissionRuntime(
            permissions, frozenset(d.key for d in asked), declared
        )
        self._required = {d.key: d.required for d in asked}
        gate, egress = (
            self.permissions.gate(gate),
            self.permissions.egress(egress, declared),
        )
        self._gate, self._capture = gate, capture
        self._requirements = parse_requirements(settings.get("secrets", ()))
        self._specs = parse_connections(settings.get("connections", ()))
        self._secrets_binding, self._egress_binding = secrets, egress
        self._jobs_binding, self._governed_binding = jobs, governed
        self._notify_binding, self._graph_binding = notify, graph
        self._messaging_binding, self._vector_binding = messaging, vector
        self.stores = StorageWiring(settings.get("storage"), storage, gate, capture)
        self.tables = BatchTablesWiring(settings, batch_tables, gate, capture)
        self.people, self.invitations = (
            PeopleWiring(settings, people, gate, capture),
            InvitationsWiring(settings, invitations, gate, capture),
        )
        self.directory = DirectoryWiring(settings, directory, gate, capture)
        self.service_binding = ServicesWiring(
            settings.get("service_binding"), services, gate, capture
        )
        self.platform = PlatformAssets(
            settings.get("platform_assets"), platform, gate, capture
        )
        self.browser, self.executables = (
            BrowserWiring(settings.get("browser"), browser, self._specs, gate, capture),
            ExecutablesWiring(settings, executables, gate, capture),
        )
        self._messages: tuple[Requirement, ...] = (
            parse_messaging(settings["messaging"]) if "messaging" in settings else ()
        )
        self._collections: tuple[CollectionSpec, ...] = (
            parse_collections(settings["vector_search"])
            if "vector_search" in settings
            else ()
        )
        self._model_binding, self._agents = model, settings.get("agents")
        self._aliases: tuple[AliasSpec, ...] = (
            parse_aliases(settings["model"]) if "model" in settings else ()
        )
        catalog = settings.get("governed_data")
        self._sources, self._statements = (
            parse_governed(catalog) if "governed_data" in settings else (),
            parse_statements(catalog),
        )
        self._ontology_binding, self._realtime_binding = ontology, realtime
        self._realtime_specs: tuple[RealtimeChannelSpec, ...] = ()
        if "realtime" in settings:
            declared = settings["realtime"]
            if not isinstance(declared, Mapping) or set(declared) != {"channels"}:
                raise RealtimeError("invalid_request", "realtime")
            self._realtime_specs = parse_realtime(declared["channels"])
        self._graph_spec: GraphSpec | None = (
            parse_graph(settings["graph_data"]) if "graph_data" in settings else None
        )
        self._channel_specs: tuple[ChannelSpec, ...] = (
            parse_channels(settings["channels"]) if "channels" in settings else ()
        )
        self._job_specs: tuple[JobSpec, ...] = parse_jobs(settings.get("jobs", ()))
        self._schedule_specs: tuple[ScheduleSpec, ...] = parse_schedules(
            settings.get("schedules", ())
        )
        self._ontology_spec: OntologySpec | None = (
            parse_ontology(settings["ontology"]) if "ontology" in settings else None
        )
        self._admit()

    def _admit(self) -> None:
        self.permissions.require(self._required)
        binding = self._secrets_binding
        probe = create_secrets(
            self._requirements,
            binding.bindings if binding else {},
            binding.source if binding else NoSource(),
        )
        bound = self._model_binding.aliases if self._model_binding else {}
        check_aliases(self._agents, {a.id for a in self._aliases})
        self.platform.admit()
        self.browser.admit()
        self.executables.admit()
        self.service_binding.admit()
        self.people.admit()
        self.invitations.admit()
        sound = self._messaging_binding
        if sound is not None and not all(
            r.features <= sound.features and set(r.profiles) <= set(sound.codecs)
            for r in self._messages
        ):
            sound = None
        needs: list[tuple[bool, object, Callable[[str], Exception]]] = [
            (bool(self._messages), sound, MessagingError),
            (self._ontology_spec is not None, self._ontology_binding, OntologyError),
            (
                bool(self._job_specs or self._schedule_specs),
                self._jobs_binding,
                JobsError,
            ),
            (bool(self._collections), self._vector_binding, VectorError),
            (bool(self._sources), self._governed_binding, GovernedError),
            (self._graph_spec is not None, self._graph_binding, GraphError),
            (
                bool(self._aliases),
                all(spec.id in bound for spec in self._aliases) or None,
                ModelError,
            ),
        ]
        for declared, binding_found, error in needs:
            if declared and binding_found is None:
                raise error("capability_unavailable")
        self._admit_channels()
        self.stores.admit()
        self.tables.admit()
        self.directory.admit()
        if self._realtime_specs:
            if self._realtime_binding is None:
                raise RealtimeError("capability_unavailable")
            self._realtime_binding.broker.admit(
                self._realtime_specs, self.permissions.operation_guard
            )
        if self._specs and self._egress_binding is None:
            raise EgressError("capability_unavailable", self._specs[0].id)
        if self._egress_binding is not None:
            self._connections(probe, None, lambda: True)

    def _admit_channels(self) -> None:
        if not self._channel_specs:
            return
        binding = self._notify_binding
        if binding is None:
            raise NotifyError("capability_unavailable")
        for spec in self._channel_specs:
            bound = binding.channels.get(spec.id)
            if bound is None or not set(spec.templates) <= set(bound.templates):
                raise NotifyError("capability_unavailable", spec.id)

    def build_messaging(self, scope: ExecutionScope) -> Messaging:
        return builders.messaging(
            self._messages, self._messaging_binding, scope, self._gate, self._capture
        )

    def build_vectors(self, scope: ExecutionScope) -> Vectors:
        return builders.vectors(
            self._collections, self._vector_binding, scope, self._gate, self._capture
        )

    def build_models(self, scope: ExecutionScope) -> Models:
        return builders.models(
            self._aliases, self._model_binding, scope, self._gate, self._capture
        )

    def build_catalog(self, scope: ExecutionScope) -> Catalog:
        return builders.catalog(
            self._sources,
            self._statements,
            self._governed_binding,
            scope,
            self._gate,
            self._capture,
        )

    def build_realtime(self, scope: ExecutionScope) -> Realtime:
        return builders.realtime(
            self._realtime_specs,
            self._realtime_binding,
            scope,
            self._gate,
            self._capture,
        )

    def build_graph(self, scope: ExecutionScope) -> Graph:
        return builders.graph(
            self._graph_spec, self._graph_binding, scope, self._gate, self._capture
        )

    def build_notify(self, scope: ExecutionScope) -> Notifications:
        return builders.notify(
            self._channel_specs, self._notify_binding, scope, self._gate, self._capture
        )

    def build_ontology(self, scope: ExecutionScope) -> Ontology:
        return builders.ontology(
            self._ontology_spec,
            self._ontology_binding,
            scope,
            self._gate,
            self._capture,
        )

    @property
    def job_specs(self) -> tuple[JobSpec, ...]:
        return self._job_specs

    @property
    def schedule_specs(self) -> tuple[ScheduleSpec, ...]:
        return self._schedule_specs

    def build_jobs(self, scope: ExecutionScope) -> Jobs:
        specs = (self._job_specs, self._schedule_specs)
        return builders.jobs(
            specs, self._jobs_binding, scope, self._gate, self._capture
        )

    def context(self, scope: ExecutionScope) -> InvocationContext:
        return InvocationContext(self, scope)

    def build_secrets(self, scope: ExecutionScope) -> Secrets:
        binding = self._secrets_binding
        return create_secrets(
            self._requirements,
            binding.bindings if binding else {},
            binding.source if binding else NoSource(),
            SecretsAuthority(self._gate, scope, self._capture),
        )

    def build_egress(self, scope: ExecutionScope, secrets: Secrets) -> Egress:
        return self._connections(
            secrets,
            EgressAudit(scope, self._capture),
            lambda: self._gate.scope_active(scope),
            scope.principal,
        )

    def _connections(
        self,
        secrets: Secrets | None,
        authority: EgressAuthority | None,
        gate: Callable[[], bool],
        actor: Actor | None = None,
    ) -> Egress:
        rules = self.permissions
        return builders.egress(
            self._specs, self._egress_binding, secrets, authority, gate, rules, actor
        )


__all__ = [
    "BatchTablesBindingConfig",
    "BrowserBindingConfig",
    "Caller",
    "Capture",
    "Context",
    "ContextFactory",
    "DirectoryBindingConfig",
    "ExecutablesBindingConfig",
    "Hook",
    "HookedExecution",
    "Proceed",
    "EgressBinding",
    "Entitled",
    "HostCapabilities",
    "InvocationContext",
    "Invitations",
    "InvitationsBindingConfig",
    "InvitationView",
    "Issued",
    "GovernedBindingConfig",
    "GraphBindingConfig",
    "JobsBindingConfig",
    "MessagingBindingConfig",
    "PeopleBindingConfig",
    "PeopleError",
    "PermissionBindingConfig",
    "Person",
    "PlatformBindingConfig",
    "Roster",
    "ServicesBindingConfig",
    "StorageBindingConfig",
    "ModelBindingConfig",
    "NotifyBindingConfig",
    "OntologyBindingConfig",
    "PersonTokens",
    "RealtimeBindingConfig",
    "ScopeGate",
    "SecretsBinding",
    "permission_drafts",
    "VectorBindingConfig",
    "with_hooks",
]
