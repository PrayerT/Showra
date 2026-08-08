"""Deterministic, in-memory Simulation Provider implementations.

These adapters perform no network or filesystem I/O.  Their mutable validation,
page, receipt, idempotency, and event-deduplication ledgers are process-local and
tenant/scenario scoped.  Customer-side effect count is therefore always zero.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from pydantic import Field, StrictInt, field_validator, model_validator

from .contracts import (
    AccountSearchQuery,
    AccountSearchResult,
    ChannelCapabilities,
    ChannelEndpoint,
    ChannelEvent,
    ChannelValidationResult,
    ChannelWebhookEnvelope,
    ClockAtRequest,
    ClockInstant,
    DataAuthorizationBasis,
    DeliveryCapability,
    DeliveryContent,
    DeliveryResult,
    DeliveryStatusCode,
    DeliveryStatusResult,
    DurationMapRequest,
    EndpointStatus,
    EndpointType,
    EventCapabilities,
    EventPage,
    EventPollRequest,
    EventReplayRequest,
    ExecutionMode,
    Identifier,
    JourneyDeliveryContext,
    MappedDuration,
    NonEmptyText,
    PageCapabilities,
    PageCreateRequest,
    PageEvent,
    PageStatus,
    PageValidationResult,
    PageVersionResult,
    PageWebhookEnvelope,
    PreparedDelivery,
    ProviderDescriptor,
    ProviderEvent,
    ProviderEventType,
    ProviderKind,
    PublishedPage,
    SearchCapabilities,
    SearchResultPage,
    SimulationClockConfig,
    SourceDocument,
    SourceRef,
    StrictProviderDTO,
    TargetAccount,
    canonical_sha256,
)

SIMULATION_SEARCH_PROVIDER_ID = "simulation-search-v1"
SIMULATION_PAGE_PROVIDER_ID = "simulation-showra-page-v1"
SIMULATION_CHANNEL_PROVIDER_ID = "simulation-channel-v1"
SIMULATION_EVENT_PROVIDER_ID = "simulation-event-v1"
SIMULATION_PROVIDER_VERSION = "provider-contract-v1"
DEFAULT_SIMULATION_SCENARIO_ID = "sintera-slice3-journey-v1"
DEFAULT_SIMULATION_SEED = 2026080603
UNSCOPED_SIMULATION_ORGANIZATION_ID = "simulation-unscoped-organization"


class SimulationProviderError(RuntimeError):
    """A deterministic provider operation failed closed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class SimulationProviderScope(StrictProviderDTO):
    """Immutable tenant fence for one in-process Simulation Provider bundle.

    Provider fixture identifiers are deliberately reused across organizations.
    Consequently, an endpoint ID, event ID, or caller idempotency key is never
    a sufficient process-local cache key by itself.  Runtime code creates one
    bundle per organization/scenario and every mutable ledger additionally
    prefixes its keys with this scope.
    """

    organization_id: Identifier
    scenario_id: Identifier
    runtime_scenario_id: Identifier

    @property
    def cache_key(self) -> tuple[str, str, str]:
        return (self.organization_id, self.runtime_scenario_id, self.scenario_id)


def simulation_provider_scope_for(
    fixture: SimulationFixtureBundle,
    *,
    organization_id: str | None = None,
    runtime_scenario_id: str | None = None,
) -> SimulationProviderScope:
    return SimulationProviderScope(
        organization_id=organization_id or UNSCOPED_SIMULATION_ORGANIZATION_ID,
        scenario_id=fixture.scenario_id,
        runtime_scenario_id=runtime_scenario_id or fixture.scenario_id,
    )


class SimulationAccountFixture(StrictProviderDTO):
    account: AccountSearchResult
    source_document: SourceDocument
    endpoint: ChannelEndpoint
    search_terms: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=16)
    stable_labels: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def coherent_account_fixture(self) -> SimulationAccountFixture:
        if not self.account.simulation or not self.source_document.simulation:
            raise ValueError("simulation account fixtures must be marked simulation")
        if self.endpoint.simulation is not True:
            raise ValueError("simulation endpoint must be marked simulation")
        if self.endpoint.account_key != self.account.account_key:
            raise ValueError("fixture endpoint must belong to the account")
        if self.source_document.source_ref not in {
            item.source_ref for item in self.account.source_refs
        }:
            raise ValueError("fixture source document must be referenced by the account")
        if len(self.search_terms) != len(set(self.search_terms)):
            raise ValueError("search_terms must be unique")
        if len(self.stable_labels) != len(set(self.stable_labels)):
            raise ValueError("stable_labels must be unique")
        return self


class SimulationFixtureBundle(StrictProviderDTO):
    scenario_id: Identifier
    seed: StrictInt = Field(ge=0)
    origin: datetime
    accounts: tuple[SimulationAccountFixture, ...] = Field(min_length=5, max_length=10)
    events: tuple[ProviderEvent, ...] = Field(min_length=1, max_length=100)

    @field_validator("origin")
    @classmethod
    def aware_origin(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("origin must be timezone-aware")
        return value

    @model_validator(mode="after")
    def coherent_fixture(self) -> SimulationFixtureBundle:
        account_keys = tuple(item.account.account_key for item in self.accounts)
        if len(account_keys) != len(set(account_keys)):
            raise ValueError("fixture account keys must be unique")
        result_refs = tuple(item.account.result_ref for item in self.accounts)
        if len(result_refs) != len(set(result_refs)):
            raise ValueError("fixture result refs must be unique")
        endpoint_ids = tuple(item.endpoint.endpoint_id for item in self.accounts)
        if len(endpoint_ids) != len(set(endpoint_ids)):
            raise ValueError("fixture endpoint IDs must be unique")
        event_ids = tuple(item.event_id for item in self.events)
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("fixture event IDs must be unique")
        sequences = tuple(item.sequence for item in self.events)
        if sequences != tuple(range(1, len(self.events) + 1)):
            raise ValueError("fixture event sequences must be contiguous and ordered")
        if any(item.scenario_id != self.scenario_id for item in self.events):
            raise ValueError("all fixture events must belong to the fixture scenario")
        if any(item.account_key not in set(account_keys) for item in self.events):
            raise ValueError("fixture events must reference a fixture account")
        return self


def _stable_hex(seed: int, *parts: object) -> str:
    text = ":".join((str(seed), *(str(part) for part in parts)))
    return hashlib.sha256(text.encode()).hexdigest()


def _descriptor(*, provider_id: str, provider_kind: ProviderKind) -> ProviderDescriptor:
    return ProviderDescriptor(
        provider_id=provider_id,
        provider_version=SIMULATION_PROVIDER_VERSION,
        provider_kind=provider_kind,
        supported_modes=(ExecutionMode.DRY_RUN,),
        simulation=True,
        network_access=False,
        customer_side_effects=False,
    )


def build_default_simulation_fixture(
    *,
    seed: int = DEFAULT_SIMULATION_SEED,
    scenario_id: str = DEFAULT_SIMULATION_SCENARIO_ID,
) -> SimulationFixtureBundle:
    """Build the frozen eight-account Slice 3 Journey fixture.

    Labels describe scenario evidence only.  Providers never interpret them as
    account Gate decisions; that remains the deterministic application layer's
    responsibility.
    """

    # This is the exact instant pinned by the frozen Slice 2 portfolio manifest
    # (`2026-08-06T00:00:00Z`), expressed in the scenario's local timezone.
    origin = datetime(2026, 8, 6, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    definitions = (
        ("001", "模拟华东工具制造一厂", "EXPECTED_GATE_PASS", "BRANCH_NO_EVENT_72H"),
        ("002", "模拟长三角动力设备二厂", "EXPECTED_GATE_PASS", "BRANCH_INQUIRY"),
        ("003", "模拟精密传动三厂", "EXPECTED_GATE_PASS", "BRANCH_DEEP_ENGAGEMENT"),
        ("004", "模拟电机组件四厂", "EXPECTED_GATE_PASS", "BRANCH_UNSUBSCRIBE"),
        ("005", "模拟机械系统五厂", "EXPECTED_GATE_PASS", "BRANCH_SHALLOW_PAGE_OPEN"),
        ("006", "模拟装配科技六厂", "EXPECTED_GATE_PASS", "BRANCH_SAMPLE_REQUEST"),
        ("007", "模拟技术不适配七厂", "TECHNICAL_GATE_FAIL", "EXPECTED_EXCLUDED"),
        ("008", "模拟关键参数未知八厂", "CRITICAL_GATE_UNKNOWN", "EXPECTED_REVIEW"),
    )
    accounts: list[SimulationAccountFixture] = []
    for ordinal, legal_name, gate_label, branch_label in definitions:
        account_type = "电动工具 OEM"
        industry = "电动工具"
        region = "CN-JS"
        account_key = f"sim-account-{ordinal}"
        result_ref = f"sim-result-{ordinal}"
        source_ref = f"sim-source-{ordinal}"
        endpoint_id = f"sim-endpoint-{ordinal}"
        source_text = (
            f"SIMULATION FIXTURE: {legal_name}; region={region}; "
            f"industry={industry}; account_type={account_type}; "
            f"stable_labels={gate_label},{branch_label}."
        )
        source_document = SourceDocument(
            source_ref=source_ref,
            media_type="text/plain",
            content=source_text,
            content_hash=canonical_sha256({"content": source_text}),
            authorization_basis=DataAuthorizationBasis.SIMULATION_FIXTURE,
            simulation=True,
        )
        source = SourceRef(
            source_ref=source_ref,
            source_uri=f"simulation://accounts/{account_key}",
            authorization_basis=DataAuthorizationBasis.SIMULATION_FIXTURE,
            captured_at=origin,
            content_hash=source_document.content_hash,
        )
        result = AccountSearchResult(
            result_ref=result_ref,
            account_key=account_key,
            legal_name=legal_name,
            geographic_region=region,
            downstream_industry=industry,
            account_type=account_type,
            website=f"https://{account_key}.example.invalid",
            source_refs=(source,),
            simulation=True,
        )
        endpoint_values = {
            "endpoint_id": endpoint_id,
            "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
            "account_key": account_key,
            "endpoint_type": EndpointType.CORPORATE_EMAIL,
            "normalized_endpoint": f"procurement+{ordinal}@example.invalid",
            "source_ref": source_ref,
            "authorization_basis": DataAuthorizationBasis.SIMULATION_FIXTURE,
            "status": EndpointStatus.DISCOVERED,
            "simulation": True,
        }
        endpoint = ChannelEndpoint(
            **endpoint_values,
            content_hash=canonical_sha256(endpoint_values),
        )
        accounts.append(
            SimulationAccountFixture(
                account=result,
                source_document=source_document,
                endpoint=endpoint,
                search_terms=(
                    "粉末冶金",
                    "齿轮",
                    industry,
                    account_type,
                    region,
                ),
                stable_labels=(gate_label, branch_label),
            )
        )

    event_definitions = (
        ("003-page-open", "003", ProviderEventType.PAGE_OPENED, 1_800, {"depth": "OPEN"}),
        ("005-page-open", "005", ProviderEventType.PAGE_OPENED, 2_400, {"depth": "SHALLOW"}),
        (
            "003-spec-view",
            "003",
            ProviderEventType.SPEC_VIEWED,
            3_600,
            {"section": "TOLERANCE"},
        ),
        (
            "002-inquiry",
            "002",
            ProviderEventType.INQUIRY_SUBMITTED,
            7_200,
            {"topic": "DRAWING_REVIEW"},
        ),
        (
            "004-unsubscribe",
            "004",
            ProviderEventType.UNSUBSCRIBE_RECEIVED,
            10_800,
            {"scope": "ACCOUNT"},
        ),
        (
            "006-sample-request",
            "006",
            ProviderEventType.SAMPLE_REQUESTED,
            14_400,
            {"sample": "GEAR"},
        ),
    )
    events: list[ProviderEvent] = []
    for sequence, (event_key, ordinal, event_type, offset_seconds, payload) in enumerate(
        event_definitions,
        start=1,
    ):
        values = {
            "event_id": f"sim-event-{event_key}",
            "sequence": sequence,
            "execution_mode": ExecutionMode.DRY_RUN,
            "scenario_id": scenario_id,
            "account_key": f"sim-account-{ordinal}",
            "journey_ref": f"sim-journey-{ordinal}",
            "event_type": event_type,
            "business_offset_seconds": offset_seconds,
            "occurred_at": origin + timedelta(seconds=offset_seconds),
            "payload": payload,
            "simulation": True,
        }
        events.append(ProviderEvent(**values, content_hash=canonical_sha256(values)))

    return SimulationFixtureBundle(
        scenario_id=scenario_id,
        seed=seed,
        origin=origin,
        accounts=tuple(accounts),
        events=tuple(events),
    )


class DeterministicSimulationClock:
    """Frozen scenario clock; it never sleeps and never schedules work."""

    def __init__(self, config: SimulationClockConfig) -> None:
        self._config = config

    def config(self) -> SimulationClockConfig:
        return self._config

    def now(self) -> ClockInstant:
        return self.at(ClockAtRequest(business_offset_seconds=0))

    def at(self, request: ClockAtRequest) -> ClockInstant:
        mapped = self.map_duration(
            DurationMapRequest(
                business_duration_seconds=request.business_offset_seconds,
            )
        )
        return ClockInstant(
            scenario_id=self._config.scenario_id,
            business_offset_seconds=request.business_offset_seconds,
            simulated_at=self._config.origin + timedelta(seconds=request.business_offset_seconds),
            wall_delay_microseconds=mapped.wall_duration_microseconds,
        )

    def map_duration(self, request: DurationMapRequest) -> MappedDuration:
        return MappedDuration(
            business_duration_seconds=request.business_duration_seconds,
            wall_duration_microseconds=(
                request.business_duration_seconds
                * self._config.wall_microseconds_per_business_second
            ),
        )


def simulation_clock_for(
    fixture: SimulationFixtureBundle,
    *,
    wall_microseconds_per_business_second: int = 1_000,
) -> DeterministicSimulationClock:
    return DeterministicSimulationClock(
        SimulationClockConfig(
            scenario_id=fixture.scenario_id,
            seed=fixture.seed,
            origin=fixture.origin,
            wall_microseconds_per_business_second=wall_microseconds_per_business_second,
        )
    )


class SimulationSearchProvider:
    def __init__(
        self,
        fixture: SimulationFixtureBundle,
        *,
        scope: SimulationProviderScope | None = None,
    ) -> None:
        self._fixture = fixture
        self._scope = scope or simulation_provider_scope_for(fixture)
        if self._scope.scenario_id != self._fixture.scenario_id:
            raise ValueError("simulation provider scope must match the fixture scenario")
        self._cursor_scope = _stable_hex(
            fixture.seed,
            SIMULATION_SEARCH_PROVIDER_ID,
            *self._scope.cache_key,
        )[:16]
        self._by_result_ref = {item.account.result_ref: item for item in self._fixture.accounts}

    def capabilities(self) -> SearchCapabilities:
        regions = tuple(sorted({item.account.geographic_region for item in self._fixture.accounts}))
        return SearchCapabilities(
            descriptor=_descriptor(
                provider_id=SIMULATION_SEARCH_PROVIDER_ID,
                provider_kind=ProviderKind.SEARCH,
            ),
            authorization_bases=(DataAuthorizationBasis.SIMULATION_FIXTURE,),
            regions=regions,
            languages=("zh-CN",),
            supports_fetch=True,
            max_page_size=10,
            retention_days=0,
        )

    def search(self, query: AccountSearchQuery) -> SearchResultPage:
        self._admit(query.execution_mode, query.scenario_id)
        capabilities = self.capabilities()
        if query.limit > capabilities.max_page_size:
            raise SimulationProviderError(
                "SEARCH_PAGE_LIMIT_EXCEEDED",
                "query limit exceeds provider capability",
            )
        keyword_set = {item.casefold() for item in query.keywords}
        matches = [
            item.account
            for item in self._fixture.accounts
            if item.account.geographic_region == query.geographic_region
            and item.account.account_type.casefold() == query.target_account_type.casefold()
            and item.account.downstream_industry.casefold() == query.downstream_industry.casefold()
            and keyword_set.intersection(term.casefold() for term in item.search_terms)
        ]
        business_signature = canonical_sha256(
            {
                "region": query.geographic_region,
                "account_type": query.target_account_type,
                "industry": query.downstream_industry,
                "keywords": sorted(keyword_set),
            }
        )
        matches.sort(
            key=lambda item: _stable_hex(
                self._fixture.seed,
                business_signature,
                item.account_key,
            )
        )
        offset = self._parse_cursor(query.cursor, len(matches))
        page_results = tuple(matches[offset : offset + query.limit])
        next_offset = offset + len(page_results)
        next_cursor = (
            f"search-cursor-{self._cursor_scope}-{next_offset}"
            if next_offset < len(matches)
            else None
        )
        values = {
            "query_id": query.query_id,
            "provider_id": SIMULATION_SEARCH_PROVIDER_ID,
            "execution_mode": query.execution_mode,
            "scenario_id": query.scenario_id,
            "results": page_results,
            "next_cursor": next_cursor,
        }
        return SearchResultPage(
            **values,
            result_set_hash=canonical_sha256(values),
        )

    def fetch(self, result: AccountSearchResult) -> SourceDocument:
        try:
            fixture = self._by_result_ref[result.result_ref]
        except KeyError as exc:
            raise SimulationProviderError(
                "SEARCH_RESULT_UNKNOWN",
                "search result is not part of the frozen fixture",
            ) from exc
        if result != fixture.account:
            raise SimulationProviderError(
                "SEARCH_RESULT_CONTENT_MISMATCH",
                "search result content does not match the frozen fixture",
            )
        return fixture.source_document

    def _admit(self, mode: ExecutionMode, scenario_id: str | None) -> None:
        if mode is not ExecutionMode.DRY_RUN:
            raise SimulationProviderError(
                "SIMULATION_MODE_MISMATCH",
                "simulation search is available only in DRY_RUN",
            )
        if scenario_id != self._fixture.scenario_id:
            raise SimulationProviderError(
                "SIMULATION_SCENARIO_MISMATCH",
                "query scenario does not match the frozen fixture",
            )

    def _parse_cursor(self, cursor: str | None, result_count: int) -> int:
        if cursor is None:
            return 0
        prefix = f"search-cursor-{self._cursor_scope}-"
        if not cursor.startswith(prefix):
            raise SimulationProviderError("SEARCH_CURSOR_INVALID", "invalid search cursor")
        try:
            offset = int(cursor.removeprefix(prefix))
        except ValueError as exc:
            raise SimulationProviderError(
                "SEARCH_CURSOR_INVALID",
                "invalid search cursor",
            ) from exc
        if offset < 0 or offset >= result_count:
            raise SimulationProviderError(
                "SEARCH_CURSOR_INVALID",
                "search cursor is outside the result set",
            )
        return offset


class SimulationShowraPageProvider:
    def __init__(
        self,
        fixture: SimulationFixtureBundle,
        clock: DeterministicSimulationClock,
        *,
        business_offset_seconds: int = 0,
        scope: SimulationProviderScope | None = None,
    ) -> None:
        if (
            not isinstance(business_offset_seconds, int)
            or isinstance(business_offset_seconds, bool)
            or business_offset_seconds < 0
        ):
            raise ValueError("business_offset_seconds must be a non-negative integer")
        self._fixture = fixture
        self._clock = clock
        self._scope = scope or simulation_provider_scope_for(fixture)
        if self._scope.scenario_id != self._fixture.scenario_id:
            raise ValueError("simulation provider scope must match the fixture scenario")
        self._business_offset_seconds = business_offset_seconds
        self._created: dict[tuple[str, str, str, str], PageVersionResult] = {}
        self._pages: dict[tuple[str, str, str, str], PageVersionResult] = {}
        self._published: dict[tuple[str, str, str, str], PublishedPage] = {}
        self._idempotency: dict[tuple[str, str, str, str], tuple[str, str]] = {}
        self._webhook_events: dict[tuple[str, str, str, str], tuple[str, PageEvent]] = {}
        self.external_side_effect_count = 0

    def capabilities(self) -> PageCapabilities:
        return PageCapabilities(
            descriptor=_descriptor(
                provider_id=SIMULATION_PAGE_PROVIDER_ID,
                provider_kind=ProviderKind.SHOWRA_PAGE,
            ),
            supports_create=True,
            supports_validate=True,
            supports_disable=True,
            supports_webhook=True,
            supports_public_publish=False,
            supports_controlled_preview=True,
            templates=("sintera-pm-dfm-v1",),
        )

    def create(self, request: PageCreateRequest) -> PageVersionResult:
        self._admit(
            request.execution_mode,
            request.scenario_id,
            organization_id=request.organization_id,
        )
        if request.template_version not in self.capabilities().templates:
            raise SimulationProviderError(
                "PAGE_TEMPLATE_UNSUPPORTED",
                "page template is not supported by this provider",
            )
        request_hash = canonical_sha256(request)
        idempotency_scope = self._key(request.idempotency_key)
        existing = self._idempotency.get(idempotency_scope)
        if existing is not None:
            existing_hash, page_version_id = existing
            if existing_hash != request_hash:
                raise SimulationProviderError(
                    "PAGE_IDEMPOTENCY_CONFLICT",
                    "idempotency key was already used for different page content",
                )
            return self._created[self._key(page_version_id)]
        suffix = _stable_hex(
            self._fixture.seed,
            request.logical_operation_id,
            request.action_version,
            request_hash,
        )[:24]
        page_version_id = f"sim-page-{suffix}"
        values = {
            "page_version_id": page_version_id,
            "provider_id": SIMULATION_PAGE_PROVIDER_ID,
            "journey_id": request.journey_id,
            "status": PageStatus.GENERATED,
            "template_version": request.template_version,
            "content_hash": request_hash,
            "public_access": False,
            "controlled_preview_ref": f"simulation://pages/{page_version_id}",
            "simulation": True,
            "created_at": self._business_at(),
        }
        page = PageVersionResult(**values)
        self._created[self._key(page_version_id)] = page
        self._pages[self._key(page_version_id)] = page
        self._idempotency[idempotency_scope] = (request_hash, page_version_id)
        return page

    def publish(self, page_version_id: str) -> PublishedPage:
        page = self._page(page_version_id)
        if page.status is PageStatus.DISABLED:
            raise SimulationProviderError("PAGE_DISABLED", "disabled pages cannot be published")
        scoped_page_id = self._key(page_version_id)
        existing = self._published.get(scoped_page_id)
        if existing is not None:
            return existing
        published_values = {
            "page_version_id": page.page_version_id,
            "provider_id": page.provider_id,
            "status": PageStatus.VALIDATING,
            "controlled_preview_ref": page.controlled_preview_ref,
            "public_access": False,
            "published_at": self._business_at(),
            "simulation": True,
        }
        published = PublishedPage(
            **published_values,
            content_hash=canonical_sha256(published_values),
        )
        self._published[scoped_page_id] = published
        self._pages[scoped_page_id] = page.model_copy(update={"status": PageStatus.VALIDATING})
        return published

    def validate(self, page_version_id: str) -> PageValidationResult:
        page = self._page(page_version_id)
        if page.status is PageStatus.DISABLED:
            status = PageStatus.DISABLED
            reachable = False
            reason_codes = ("PAGE_DISABLED",)
        elif self._key(page_version_id) not in self._published:
            status = PageStatus.BLOCKED
            reachable = False
            reason_codes = ("PAGE_NOT_PUBLISHED",)
        else:
            status = PageStatus.READY
            reachable = True
            reason_codes = ("SIMULATION_PREVIEW_READY",)
            self._pages[self._key(page_version_id)] = page.model_copy(update={"status": status})
        values = {
            "page_version_id": page_version_id,
            "provider_id": SIMULATION_PAGE_PROVIDER_ID,
            "status": status,
            "reachable": reachable,
            "public_access": False,
            "reason_codes": reason_codes,
            "validated_at": self._business_at(),
        }
        return PageValidationResult(**values, content_hash=canonical_sha256(values))

    def disable(self, page_version_id: str, reason: str) -> None:
        if not reason.strip():
            raise SimulationProviderError(
                "PAGE_DISABLE_REASON_REQUIRED",
                "a non-empty disable reason is required",
            )
        page = self._page(page_version_id)
        self._pages[self._key(page_version_id)] = page.model_copy(
            update={"status": PageStatus.DISABLED}
        )

    def handle_webhook(self, payload: PageWebhookEnvelope) -> PageEvent:
        if payload.provider_id != SIMULATION_PAGE_PROVIDER_ID:
            raise SimulationProviderError(
                "PAGE_WEBHOOK_PROVIDER_MISMATCH",
                "page webhook provider does not match this adapter",
            )
        self._page(payload.page_version_id)
        if canonical_sha256(payload.payload) != payload.payload_hash:
            raise SimulationProviderError(
                "PAGE_WEBHOOK_HASH_MISMATCH",
                "page webhook payload hash is invalid",
            )
        envelope_hash = canonical_sha256(payload)
        webhook_scope = self._key(payload.event_id)
        existing = self._webhook_events.get(webhook_scope)
        if existing is not None:
            existing_hash, event = existing
            if existing_hash != envelope_hash:
                raise SimulationProviderError(
                    "PAGE_WEBHOOK_REPLAY_CONFLICT",
                    "event ID was replayed with different content",
                )
            return event
        values = {
            "event_id": payload.event_id,
            "provider_id": payload.provider_id,
            "page_version_id": payload.page_version_id,
            "event_type": payload.event_type,
            "occurred_at": payload.occurred_at,
            "payload": payload.payload,
            "simulation": True,
        }
        event = PageEvent(**values, content_hash=canonical_sha256(values))
        self._webhook_events[webhook_scope] = (envelope_hash, event)
        return event

    def page_snapshot(self, page_version_id: str) -> PageVersionResult:
        return self._page(page_version_id)

    def _page(self, page_version_id: str) -> PageVersionResult:
        try:
            return self._pages[self._key(page_version_id)]
        except KeyError as exc:
            raise SimulationProviderError("PAGE_NOT_FOUND", "page version does not exist") from exc

    def _key(self, value: str) -> tuple[str, str, str, str]:
        return (*self._scope.cache_key, value)

    def _business_at(self) -> datetime:
        return self._clock.at(
            ClockAtRequest(business_offset_seconds=self._business_offset_seconds)
        ).simulated_at

    def _admit(
        self,
        mode: ExecutionMode,
        scenario_id: str | None,
        *,
        organization_id: str | None = None,
    ) -> None:
        if mode is not ExecutionMode.DRY_RUN or scenario_id != self._fixture.scenario_id:
            raise SimulationProviderError(
                "SIMULATION_PAGE_SCOPE_MISMATCH",
                "page request is outside this DRY_RUN scenario",
            )
        if (
            organization_id is not None
            and self._scope.organization_id != UNSCOPED_SIMULATION_ORGANIZATION_ID
            and organization_id != self._scope.organization_id
        ):
            raise SimulationProviderError(
                "SIMULATION_ORGANIZATION_SCOPE_MISMATCH",
                "page request belongs to another organization",
            )


class SimulationChannelProvider:
    def __init__(
        self,
        fixture: SimulationFixtureBundle,
        clock: DeterministicSimulationClock,
        *,
        validation_business_offset_seconds: int = 0,
        scope: SimulationProviderScope | None = None,
    ) -> None:
        if (
            not isinstance(validation_business_offset_seconds, int)
            or isinstance(validation_business_offset_seconds, bool)
            or validation_business_offset_seconds < 0
        ):
            raise ValueError("validation_business_offset_seconds must be a non-negative integer")
        self._fixture = fixture
        self._clock = clock
        self._scope = scope or simulation_provider_scope_for(fixture)
        if self._scope.scenario_id != self._fixture.scenario_id:
            raise ValueError("simulation provider scope must match the fixture scenario")
        self._validation_business_offset_seconds = validation_business_offset_seconds
        self._endpoints = {item.endpoint.endpoint_id: item.endpoint for item in fixture.accounts}
        self._by_account = {item.account.account_key: item.endpoint for item in fixture.accounts}
        self._validated_endpoint_ids: set[tuple[str, str, str, str]] = set()
        self._prepared: dict[tuple[str, str, str, str], PreparedDelivery] = {}
        self._prepare_idempotency: dict[tuple[str, str, str, str], tuple[str, str]] = {}
        self._deliveries: dict[tuple[str, str, str, str], DeliveryResult] = {}
        self._send_idempotency: dict[tuple[str, str, str, str], tuple[str, str]] = {}
        self._webhook_events: dict[tuple[str, str, str, str], tuple[str, ChannelEvent]] = {}
        self.external_side_effect_count = 0

    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            descriptor=_descriptor(
                provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
                provider_kind=ProviderKind.CHANNEL,
            ),
            delivery_capability=DeliveryCapability.SIMULATION_LEDGER,
            official_or_authorized_interface=True,
            requires_human_login=False,
            requires_captcha=False,
            supports_delivery_status=True,
            supports_reply=True,
            supports_unsubscribe=True,
            daily_limit=10,
            regions=("CN-JS",),
            fee_micros_per_send=0,
        )

    def discover(self, account: TargetAccount) -> tuple[ChannelEndpoint, ...]:
        self._admit(account.execution_mode, account.scenario_id)
        endpoint = self._by_account.get(account.account_key)
        if endpoint is None:
            return ()
        fixture_account = next(
            item.account
            for item in self._fixture.accounts
            if item.account.account_key == account.account_key
        )
        if account.legal_name != fixture_account.legal_name:
            raise SimulationProviderError(
                "ACCOUNT_FIXTURE_MISMATCH",
                "target account name does not match the frozen fixture",
            )
        return (endpoint,)

    def validate(self, endpoint: ChannelEndpoint) -> ChannelValidationResult:
        known = self._known_endpoint(endpoint)
        self._validated_endpoint_ids.add(self._key(endpoint.endpoint_id))
        validated_at = self._clock.at(
            ClockAtRequest(
                business_offset_seconds=self._validation_business_offset_seconds,
            )
        ).simulated_at
        values = {
            "endpoint_id": known.endpoint_id,
            "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
            "status": EndpointStatus.VALID,
            "reason_codes": ("SIMULATION_CORPORATE_CHANNEL_VALID",),
            "validated_at": validated_at,
            "valid_until": self._clock.at(
                ClockAtRequest(
                    business_offset_seconds=(
                        self._validation_business_offset_seconds + 30 * 24 * 60 * 60
                    )
                )
            ).simulated_at,
        }
        return ChannelValidationResult(**values, content_hash=canonical_sha256(values))

    def prepare(
        self,
        journey: JourneyDeliveryContext,
        content: DeliveryContent,
    ) -> PreparedDelivery:
        self._admit(
            journey.execution_mode,
            journey.scenario_id,
            organization_id=journey.organization_id,
        )
        endpoint = self._endpoints.get(journey.channel_endpoint_id)
        if endpoint is None:
            raise SimulationProviderError(
                "CHANNEL_ENDPOINT_NOT_FOUND",
                "selected endpoint is not part of the fixture",
            )
        if self._key(endpoint.endpoint_id) not in self._validated_endpoint_ids:
            raise SimulationProviderError(
                "CHANNEL_ENDPOINT_NOT_VALIDATED",
                "endpoint must be validated before delivery preparation",
            )
        request_hash = canonical_sha256(
            {
                "journey": journey.model_dump(mode="json"),
                "content": content.model_dump(mode="json"),
                "endpoint_hash": endpoint.content_hash,
            }
        )
        idempotency_scope = self._key(journey.idempotency_key)
        existing = self._prepare_idempotency.get(idempotency_scope)
        if existing is not None:
            existing_hash, prepared_id = existing
            if existing_hash != request_hash:
                raise SimulationProviderError(
                    "DELIVERY_PREPARE_IDEMPOTENCY_CONFLICT",
                    "idempotency key was reused with different delivery input",
                )
            return self._prepared[self._key(prepared_id)]
        prepared_id = f"sim-prepared-{_stable_hex(self._fixture.seed, request_hash)[:24]}"
        values = {
            "prepared_delivery_id": prepared_id,
            "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
            "execution_mode": journey.execution_mode,
            "scenario_id": journey.scenario_id,
            "organization_id": journey.organization_id,
            "journey_id": journey.journey_id,
            "endpoint_id": endpoint.endpoint_id,
            "logical_operation_id": journey.logical_operation_id,
            "action_version": journey.action_version,
            "idempotency_key": journey.idempotency_key,
            "business_offset_seconds": journey.business_offset_seconds,
            "authorization_fence": canonical_sha256(
                {
                    "runtime_binding_id": journey.runtime_binding_id,
                    "activation_epoch": journey.activation_epoch,
                    "binding_generation": journey.binding_generation,
                    "endpoint_hash": endpoint.content_hash,
                }
            ),
            "content_hash": request_hash,
            "simulation": True,
        }
        prepared = PreparedDelivery(**values)
        self._prepared[self._key(prepared_id)] = prepared
        self._prepare_idempotency[idempotency_scope] = (request_hash, prepared_id)
        return prepared

    def send(self, prepared: PreparedDelivery) -> DeliveryResult:
        self._assert_organization_scope(prepared.organization_id)
        known = self._prepared.get(self._key(prepared.prepared_delivery_id))
        if known is None or known != prepared:
            raise SimulationProviderError(
                "PREPARED_DELIVERY_UNKNOWN",
                "prepared delivery is missing or does not match the ledger",
            )
        if prepared.execution_mode is not ExecutionMode.DRY_RUN or not prepared.simulation:
            raise SimulationProviderError(
                "SIMULATION_SEND_SCOPE_MISMATCH",
                "simulation send accepts only DRY_RUN prepared deliveries",
            )
        prepared_hash = canonical_sha256(prepared)
        idempotency_scope = self._key(prepared.idempotency_key)
        existing = self._send_idempotency.get(idempotency_scope)
        if existing is not None:
            existing_hash, delivery_id = existing
            if existing_hash != prepared_hash:
                raise SimulationProviderError(
                    "DELIVERY_SEND_IDEMPOTENCY_CONFLICT",
                    "idempotency key was reused for a different prepared delivery",
                )
            return self._deliveries[self._key(delivery_id)]
        suffix = _stable_hex(self._fixture.seed, "delivery", prepared_hash)[:24]
        delivery_id = f"sim-delivery-{suffix}"
        values = {
            "delivery_id": delivery_id,
            "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
            "prepared_delivery_id": prepared.prepared_delivery_id,
            "provider_receipt_ref": f"sim-receipt-{suffix}",
            "status": DeliveryStatusCode.DELIVERED,
            "accepted_at": self._clock.at(
                ClockAtRequest(
                    business_offset_seconds=prepared.business_offset_seconds,
                )
            ).simulated_at,
            "simulation": True,
            "customer_side_effect_count": 0,
        }
        result = DeliveryResult(**values, content_hash=canonical_sha256(values))
        self._deliveries[self._key(delivery_id)] = result
        self._send_idempotency[idempotency_scope] = (prepared_hash, delivery_id)
        return result

    def poll(self, delivery_id: str) -> DeliveryStatusResult:
        try:
            delivery = self._deliveries[self._key(delivery_id)]
        except KeyError as exc:
            raise SimulationProviderError(
                "DELIVERY_NOT_FOUND",
                "delivery receipt does not exist",
            ) from exc
        values = {
            "delivery_id": delivery.delivery_id,
            "provider_id": delivery.provider_id,
            "status": delivery.status,
            "checked_at": delivery.accepted_at,
            "simulation": True,
        }
        return DeliveryStatusResult(**values, content_hash=canonical_sha256(values))

    def handle_webhook(self, payload: ChannelWebhookEnvelope) -> ChannelEvent:
        if payload.provider_id != SIMULATION_CHANNEL_PROVIDER_ID:
            raise SimulationProviderError(
                "CHANNEL_WEBHOOK_PROVIDER_MISMATCH",
                "channel webhook provider does not match this adapter",
            )
        if self._key(payload.delivery_id) not in self._deliveries:
            raise SimulationProviderError(
                "CHANNEL_WEBHOOK_DELIVERY_UNKNOWN",
                "channel webhook references an unknown delivery",
            )
        if canonical_sha256(payload.payload) != payload.payload_hash:
            raise SimulationProviderError(
                "CHANNEL_WEBHOOK_HASH_MISMATCH",
                "channel webhook payload hash is invalid",
            )
        envelope_hash = canonical_sha256(payload)
        webhook_scope = self._key(payload.event_id)
        existing = self._webhook_events.get(webhook_scope)
        if existing is not None:
            existing_hash, event = existing
            if existing_hash != envelope_hash:
                raise SimulationProviderError(
                    "CHANNEL_WEBHOOK_REPLAY_CONFLICT",
                    "event ID was replayed with different content",
                )
            return event
        values = {
            "event_id": payload.event_id,
            "provider_id": payload.provider_id,
            "delivery_id": payload.delivery_id,
            "event_type": payload.event_type,
            "occurred_at": payload.occurred_at,
            "payload": payload.payload,
            "simulation": True,
        }
        event = ChannelEvent(**values, content_hash=canonical_sha256(values))
        self._webhook_events[webhook_scope] = (envelope_hash, event)
        return event

    def delivery_ledger(self) -> tuple[DeliveryResult, ...]:
        return tuple(self._deliveries[key] for key in sorted(self._deliveries))

    def _key(self, value: str) -> tuple[str, str, str, str]:
        return (*self._scope.cache_key, value)

    def _known_endpoint(self, endpoint: ChannelEndpoint) -> ChannelEndpoint:
        known = self._endpoints.get(endpoint.endpoint_id)
        if known is None or known != endpoint:
            raise SimulationProviderError(
                "CHANNEL_ENDPOINT_MISMATCH",
                "endpoint is missing or differs from the frozen fixture",
            )
        return known

    def _assert_organization_scope(self, organization_id: str) -> None:
        if (
            self._scope.organization_id != UNSCOPED_SIMULATION_ORGANIZATION_ID
            and organization_id != self._scope.organization_id
        ):
            raise SimulationProviderError(
                "SIMULATION_ORGANIZATION_SCOPE_MISMATCH",
                "channel request belongs to another organization",
            )

    def _admit(
        self,
        mode: ExecutionMode,
        scenario_id: str | None,
        *,
        organization_id: str | None = None,
    ) -> None:
        if mode is not ExecutionMode.DRY_RUN or scenario_id != self._fixture.scenario_id:
            raise SimulationProviderError(
                "SIMULATION_CHANNEL_SCOPE_MISMATCH",
                "channel request is outside this DRY_RUN scenario",
            )
        if organization_id is not None:
            self._assert_organization_scope(organization_id)


class SimulationEventProvider:
    def __init__(
        self,
        fixture: SimulationFixtureBundle,
        *,
        scope: SimulationProviderScope | None = None,
    ) -> None:
        self._fixture = fixture
        self._scope = scope or simulation_provider_scope_for(fixture)
        if self._scope.scenario_id != self._fixture.scenario_id:
            raise ValueError("simulation provider scope must match the fixture scenario")
        self._cursor_scope = _stable_hex(
            fixture.seed,
            SIMULATION_EVENT_PROVIDER_ID,
            *self._scope.cache_key,
        )[:16]
        self._by_event_id = {item.event_id: item for item in fixture.events}

    def capabilities(self) -> EventCapabilities:
        return EventCapabilities(
            descriptor=_descriptor(
                provider_id=SIMULATION_EVENT_PROVIDER_ID,
                provider_kind=ProviderKind.EVENT,
            ),
            event_types=tuple(dict.fromkeys(item.event_type for item in self._fixture.events)),
            supports_cursor_poll=True,
            supports_replay=True,
            deterministic=True,
            max_page_size=100,
        )

    def poll(self, request: EventPollRequest) -> EventPage:
        self._admit(request.execution_mode, request.scenario_id)
        if request.limit > self.capabilities().max_page_size:
            raise SimulationProviderError(
                "EVENT_PAGE_LIMIT_EXCEEDED",
                "event page limit exceeds provider capability",
            )
        after_sequence = self._parse_cursor(request.cursor)
        available = tuple(
            event
            for event in self._fixture.events
            if event.sequence > after_sequence
            and event.business_offset_seconds <= request.through_business_offset_seconds
        )[: request.limit]
        next_cursor = (
            f"event-cursor-{self._cursor_scope}-{available[-1].sequence}"
            if available
            else request.cursor
        )
        return self._page(events=available, next_cursor=next_cursor)

    def replay(self, request: EventReplayRequest) -> EventPage:
        self._admit(request.execution_mode, request.scenario_id)
        missing = tuple(
            event_id for event_id in request.event_ids if event_id not in self._by_event_id
        )
        if missing:
            raise SimulationProviderError(
                "EVENT_REPLAY_NOT_FOUND",
                f"event replay requested unknown IDs: {', '.join(missing)}",
            )
        events = tuple(
            sorted(
                (self._by_event_id[event_id] for event_id in request.event_ids),
                key=lambda item: item.sequence,
            )
        )
        next_cursor = f"event-cursor-{self._cursor_scope}-{events[-1].sequence}" if events else None
        return self._page(events=events, next_cursor=next_cursor)

    def _page(
        self,
        *,
        events: tuple[ProviderEvent, ...],
        next_cursor: str | None,
    ) -> EventPage:
        values = {
            "provider_id": SIMULATION_EVENT_PROVIDER_ID,
            "execution_mode": ExecutionMode.DRY_RUN,
            "scenario_id": self._fixture.scenario_id,
            "events": events,
            "next_cursor": next_cursor,
        }
        return EventPage(**values, page_hash=canonical_sha256(values))

    def _parse_cursor(self, cursor: str | None) -> int:
        if cursor is None:
            return 0
        prefix = f"event-cursor-{self._cursor_scope}-"
        if not cursor.startswith(prefix):
            raise SimulationProviderError("EVENT_CURSOR_INVALID", "invalid event cursor")
        try:
            value = int(cursor.removeprefix(prefix))
        except ValueError as exc:
            raise SimulationProviderError("EVENT_CURSOR_INVALID", "invalid event cursor") from exc
        if value < 0:
            raise SimulationProviderError("EVENT_CURSOR_INVALID", "invalid event cursor")
        return value

    def _admit(self, mode: ExecutionMode, scenario_id: str) -> None:
        if mode is not ExecutionMode.DRY_RUN or scenario_id != self._fixture.scenario_id:
            raise SimulationProviderError(
                "SIMULATION_EVENT_SCOPE_MISMATCH",
                "event request is outside this DRY_RUN scenario",
            )
