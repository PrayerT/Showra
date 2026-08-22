"""Deterministic LIVE research-only ProductMarketHypothesis selection.

The operation consumes one already-materialized standard LIVE/STRICT_V2 product
truth lineage.  It performs no provider call and grants no outbound authority.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, transaction
from django.utils.dateparse import parse_datetime
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
)
from pydantic import (
    ValidationError as PydanticValidationError,
)

from audit.models import ActorType, AuditEvent
from common.idempotency import IDEMPOTENCY_KEY_PATTERN
from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1,
    assert_controlled_private_page_mandate_limits_v1,
    resolve_controlled_private_page_authority_v1,
)
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from teams.live_shadow_services import is_live_shadow_research_only_scope
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .contracts import canonical_sha256, recompute_product_snapshot_content_hash
from .hypothesis_services import direct_account_type_allowlist_for_product
from .models import (
    STRICT_V2_FULL_GATE_CODES,
    CatalogLinkStatus,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateOutcome,
    ProductPromotionGateResult,
    ProductPromotionGateStage,
    ProductPromotionStatus,
    ProductSnapshot,
)

NO_OUTBOUND_CHANNEL = "NO_OUTBOUND_CHANNEL"
LIVE_RESEARCH_HYPOTHESIS_SCHEMA = "live-research-hypothesis-selection-v1"
LIVE_RESEARCH_HYPOTHESIS_OPERATION = "SELECT_LIVE_RESEARCH_HYPOTHESIS"
LIVE_RESEARCH_HYPOTHESIS_OPERATION_VERSION = "portfolio.select_live_research_hypothesis.v1"
LIVE_RESEARCH_HYPOTHESIS_SCORE_EFFECT = "RESEARCH_PRIORITY_ONLY"

LIVE_RESEARCH_GATE_CODES = (
    "STRICT_V2_PRODUCT_READINESS",
    "DIRECT_ACCOUNT_TYPE",
    "MANDATE_ACCOUNT_TYPE",
    "MANDATE_REGION",
    "REGION_NOT_BLOCKED",
    "INDUSTRY_NOT_BLOCKED",
    "RESEARCH_SOURCE_FEASIBILITY",
    "OUTBOUND_CHANNEL_DISABLED",
)

_ALLOWED_BINDING_STATES = frozenset(
    {
        RuntimeObservedState.PROVISIONED,
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
        # A bounded child failure leaves the Supervisor DEGRADED while the
        # binding is still RUNNING-desired and its product truth is valid.
        # Post-hoc canonical materialization replays completed research and
        # must accept that state instead of refusing the hypothesis selection.
        RuntimeObservedState.DEGRADED,
    }
)
_ALLOWED_ROLES = frozenset({OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR})
_HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"
_CanonicalText = Annotated[StrictStr, Field(min_length=1, max_length=2048)]
_CanonicalHash = Annotated[StrictStr, Field(pattern=_HASH_PATTERN)]


class LiveHypothesisSelectionError(ValueError):
    """Fail-closed error carrying a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class LiveResearchHypothesisSelectionV1(BaseModel):
    """Explicit immutable input; outbound channel is intentionally not an input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"]
    team_id: StrictStr
    mandate_id: StrictStr
    mandate_version: StrictInt = Field(ge=1)
    runtime_binding_id: StrictStr
    runtime_activation_epoch: StrictInt = Field(ge=1)
    runtime_generation: StrictInt = Field(ge=1)
    team_run_id: StrictStr
    portfolio_snapshot_id: StrictStr
    portfolio_snapshot_content_hash: _CanonicalHash
    product_snapshot_id: StrictStr
    product_snapshot_content_hash: _CanonicalHash
    product_promotion_assessment_id: StrictStr
    product_promotion_assessment_content_hash: _CanonicalHash
    assessment_gate_content_hashes: tuple[_CanonicalHash, ...]

    application_scenario: _CanonicalText
    downstream_industry: _CanonicalText
    target_account_type: _CanonicalText
    geographic_region: _CanonicalText
    value_proposition: _CanonicalText
    conversion_action: _CanonicalText
    supporting_evidence: tuple[_CanonicalText, ...]
    assumptions: tuple[_CanonicalText, ...] = ()
    unknowns: tuple[_CanonicalText, ...] = ()
    risks: tuple[_CanonicalText, ...] = ()
    research_source_feasibility: Literal["PASS"]
    product_market_score: StrictInt = Field(ge=0, le=100)
    score_version: _CanonicalText
    confidence: StrictFloat = Field(ge=0, le=1)

    @field_validator(
        "team_id",
        "mandate_id",
        "runtime_binding_id",
        "team_run_id",
        "portfolio_snapshot_id",
        "product_snapshot_id",
        "product_promotion_assessment_id",
    )
    @classmethod
    def canonical_uuid_text(cls, value: str) -> str:
        try:
            canonical = str(UUID(value))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("must be a UUID string") from exc
        if value != canonical:
            raise ValueError("must use canonical lowercase UUID text")
        return value

    @field_validator(
        "application_scenario",
        "downstream_industry",
        "target_account_type",
        "geographic_region",
        "value_proposition",
        "conversion_action",
        "score_version",
    )
    @classmethod
    def canonical_text(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("must not contain leading or trailing whitespace")
        return value

    @field_validator(
        "supporting_evidence",
        "assumptions",
        "unknowns",
        "risks",
    )
    @classmethod
    def canonical_unique_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(value != value.strip() for value in values) or len(values) != len(set(values)):
            raise ValueError("must contain canonical unique strings")
        return values

    @field_validator("assessment_gate_content_hashes")
    @classmethod
    def exact_unique_gate_hashes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(STRICT_V2_FULL_GATE_CODES) or len(values) != len(set(values)):
            raise ValueError("must contain the exact ordered 11 unique STRICT_V2 gate hashes")
        return values


@dataclass(frozen=True, slots=True)
class LiveResearchHypothesisSelectionResult:
    hypothesis: ProductMarketHypothesis
    created: bool
    customer_side_effects: bool = False
    source_fetch_count: int = 0
    page_publish_count: int = 0
    delivery_count: int = 0


def _fail(reason_code: str, message: str) -> None:
    raise LiveHypothesisSelectionError(reason_code, message)


def _database_now() -> datetime:
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT clock_timestamp()")
        elif connection.vendor == "sqlite":
            cursor.execute("SELECT STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'now')")
        else:  # pragma: no cover - defensive portability
            cursor.execute("SELECT CURRENT_TIMESTAMP")
        value = cursor.fetchone()[0]
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = parse_datetime(str(value))
    if parsed is None:
        _fail("LIVE_HYPOTHESIS_CLOCK_INVALID", "database clock returned an invalid timestamp")
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _canonical_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or value != value.strip() or not value:
        _fail("LIVE_HYPOTHESIS_IDEMPOTENCY_KEY_INVALID", "idempotency key is not canonical")
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        _fail("LIVE_HYPOTHESIS_IDEMPOTENCY_KEY_INVALID", "idempotency key is not canonical")
    return value


def _selection_input(
    value: LiveResearchHypothesisSelectionV1 | Mapping[str, Any],
) -> LiveResearchHypothesisSelectionV1:
    try:
        return LiveResearchHypothesisSelectionV1.model_validate(value)
    except (PydanticValidationError, TypeError, ValueError) as exc:
        raise LiveHypothesisSelectionError(
            "LIVE_HYPOTHESIS_INPUT_INVALID",
            "selection input failed the strict DTO contract",
        ) from exc


def _strict_sorted_strings(
    value: object,
    *,
    field: str,
    allow_empty: bool,
) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or (not allow_empty and not value)
        or any(not isinstance(item, str) or not item or item != item.strip() for item in value)
    ):
        _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not canonical")
    values = tuple(value)
    if values != tuple(sorted(values)) or len(values) != len(set(values)):
        _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not sorted and unique")
    return values


def _strict_sorted_uuids(value: object, *, field: str, allow_empty: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or (not allow_empty and not value):
        _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not a UUID list")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not canonical")
        try:
            canonical = str(UUID(item))
        except (AttributeError, TypeError, ValueError):
            _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} contains an invalid UUID")
        if item != canonical:
            _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not canonical")
        normalized.append(canonical)
    result = tuple(normalized)
    if result != tuple(sorted(result)) or len(result) != len(set(result)):
        _fail("LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID", f"{field} is not sorted and unique")
    return result


def _normalized_account_type(value: str) -> str:
    return "".join(value.split()).casefold()


def _require_research_only_mandate(
    *,
    mandate: GrowthMandate,
    team: CompanyGrowthTeam,
    checked_at: datetime,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    products = _strict_sorted_uuids(
        mandate.allowed_product_ids,
        field="allowed_product_ids",
        allow_empty=False,
    )
    excluded = _strict_sorted_uuids(
        mandate.excluded_product_ids,
        field="excluded_product_ids",
        allow_empty=True,
    )
    regions = _strict_sorted_strings(
        mandate.allowed_regions,
        field="allowed_regions",
        allow_empty=False,
    )
    account_types = _strict_sorted_strings(
        mandate.allowed_account_types,
        field="allowed_account_types",
        allow_empty=False,
    )
    blocked_regions = _strict_sorted_strings(
        mandate.blocked_regions,
        field="blocked_regions",
        allow_empty=True,
    )
    blocked_industries = _strict_sorted_strings(
        mandate.blocked_industries,
        field="blocked_industries",
        allow_empty=True,
    )
    private_page_authority = None
    if isinstance(mandate.portfolio_scope, Mapping) and (
        CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in mandate.portfolio_scope
    ):
        try:
            private_page_authority = resolve_controlled_private_page_authority_v1(
                mandate.portfolio_scope
            )
        except ValueError:
            _fail(
                "LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID",
                "controlled private-page authority is invalid",
            )
    if (
        mandate.organization_id != team.organization_id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.status != MandateStatus.ACTIVE
        or mandate.activated_at is None
        or mandate.effective_from > checked_at
        or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
        or not is_live_shadow_research_only_scope(mandate.portfolio_scope)
        or mandate.allowed_channels != []
        or mandate.max_followups != 0
        or mandate.program_budget_cap != 0
        or mandate.max_active_programs != 0
        or mandate.allow_auto_promote
        or set(products) & set(excluded)
    ):
        _fail(
            "LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID",
            "mandate is not an active zero-side-effect research-only LIVE mandate",
        )
    if private_page_authority is None:
        if (
            mandate.daily_delivery_limit != 0
            or mandate.experiment_budget_cap != 0
            or mandate.max_active_experiments != 0
            or mandate.allow_auto_create_experiment
        ):
            _fail(
                "LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID",
                "mandate is not an active zero-side-effect research-only LIVE mandate",
            )
    else:
        try:
            assert_controlled_private_page_mandate_limits_v1(
                private_page_authority,
                allowed_regions=mandate.allowed_regions,
                allowed_account_types=mandate.allowed_account_types,
                allowed_channels=mandate.allowed_channels,
                daily_delivery_limit=mandate.daily_delivery_limit,
                total_budget=mandate.total_budget,
                max_followups=mandate.max_followups,
                allowed_claim_policy=mandate.allowed_claim_policy,
                allow_auto_create_experiment=mandate.allow_auto_create_experiment,
                allow_auto_promote=mandate.allow_auto_promote,
                max_active_experiments=mandate.max_active_experiments,
                max_active_programs=mandate.max_active_programs,
                experiment_budget_cap=mandate.experiment_budget_cap,
                program_budget_cap=mandate.program_budget_cap,
            )
        except ValueError:
            _fail(
                "LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID",
                "Mandate private-page quota drifted from its zero-send authority",
            )
    return products, regions, account_types, blocked_regions, blocked_industries


def _require_operator(*, organization: Organization, actor) -> None:
    if actor is None or getattr(actor, "id", None) is None:
        _fail("LIVE_HYPOTHESIS_OPERATOR_REQUIRED", "an authenticated operator is required")
    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization=organization,
            user=actor,
            is_active=True,
            role__in=_ALLOWED_ROLES,
        )
        .first()
    )
    if membership is None:
        _fail("LIVE_HYPOTHESIS_OPERATOR_REQUIRED", "an active Admin or Operator is required")


def _assert_binding(
    *,
    binding: TeamRuntimeBinding,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    selection: LiveResearchHypothesisSelectionV1,
) -> None:
    if (
        binding.organization_id != team.organization_id
        or binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.simulation
        or binding.scenario_id is not None
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state not in _ALLOWED_BINDING_STATES
        or binding.activation_epoch != selection.runtime_activation_epoch
        or binding.generation != selection.runtime_generation
        or team.active_runtime_binding_id != binding.id
    ):
        _fail("LIVE_HYPOTHESIS_RUNTIME_FENCE_INVALID", "LIVE_SHADOW binding fence drifted")


def _assert_team_run(
    *,
    team_run: TeamRun,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    selection: LiveResearchHypothesisSelectionV1,
) -> None:
    usage = team_run.usage
    request = usage.get("request") if isinstance(usage, dict) else None
    if (
        team_run.organization_id != team.organization_id
        or team_run.team_id != team.id
        or team_run.mandate_id != mandate.id
        or team_run.mandate_version != mandate.version
        or team_run.runtime_binding_id != binding.id
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
        or team_run.correlation_id != binding.correlation_id
        or team_run.status != TeamRunStatus.COMPLETED
        or team_run.outcome != TeamRunOutcome.PROGRESSED
        or str(team_run.portfolio_snapshot_id) != selection.portfolio_snapshot_id
        or not isinstance(usage, dict)
        or usage.get("schema") != "live-operational-materialization-v1"
        or not isinstance(request, dict)
        or canonical_sha256(request) != usage.get("request_hash")
        or request.get("mandate_id") != str(mandate.id)
        or request.get("runtime_binding_id") != str(binding.id)
        or request.get("customer_side_effects") is not False
        or any(
            usage.get(field) != 0
            for field in (
                "provider_calls",
                "customer_side_effects",
                "source_fetches",
                "page_publishes",
                "deliveries",
            )
        )
    ):
        _fail(
            "LIVE_HYPOTHESIS_TEAM_RUN_INVALID",
            "TeamRun is not the completed zero-side-effect LIVE product-truth run",
        )


def _recomputed_portfolio_hash(
    *,
    portfolio: PortfolioSnapshot,
    team_run: TeamRun,
) -> str:
    source_versions = portfolio.source_versions
    usage = team_run.usage
    portfolio_document = usage.get("portfolio_document") if isinstance(usage, dict) else None
    if (
        not isinstance(source_versions, dict)
        or not isinstance(portfolio_document, dict)
        or source_versions.get("catalog_contract") != "1.0"
        or source_versions.get("readiness_rule_bundle") != "STRICT_V2"
        or source_versions.get("materialization_schema") != "live-operational-materialization-v1"
        or source_versions.get("catalog_fence_hash") != usage.get("catalog_fence_hash")
        or source_versions.get("evaluated_at") != usage.get("evaluated_at")
        or portfolio_document.get("request_hash") != usage.get("request_hash")
        or portfolio_document.get("catalog_organization_id")
        != str(portfolio.catalog_organization_link.catalog_organization_id)
        or portfolio_document.get("catalog_cursor") != portfolio.catalog_cursor
        or portfolio_document.get("fence_hash") != source_versions.get("catalog_fence_hash")
        or portfolio_document.get("evaluated_at") != source_versions.get("evaluated_at")
        or portfolio_document.get("rule_bundle") != "STRICT_V2"
        or portfolio_document.get("product_index") != portfolio.product_index
    ):
        _fail("LIVE_HYPOTHESIS_PORTFOLIO_HASH_STALE", "portfolio source versions drifted")
    return canonical_sha256(portfolio_document)


def _assert_frozen_product_truth(
    *,
    team_run: TeamRun,
    portfolio: PortfolioSnapshot,
    product: ProductSnapshot,
    assessment: ProductPromotionAssessment,
    gates: Sequence[ProductPromotionGateResult],
    selection: LiveResearchHypothesisSelectionV1,
) -> None:
    try:
        portfolio.full_clean()
        product.full_clean()
        for gate in gates:
            gate.full_clean()
        assessment.full_clean()
    except DjangoValidationError as exc:
        raise LiveHypothesisSelectionError(
            "LIVE_HYPOTHESIS_LINEAGE_INVALID",
            "persisted product truth failed model validation",
        ) from exc

    portfolio_hash = _recomputed_portfolio_hash(
        portfolio=portfolio,
        team_run=team_run,
    )
    if (
        portfolio.content_hash != selection.portfolio_snapshot_content_hash
        or portfolio.content_hash != portfolio_hash
    ):
        _fail("LIVE_HYPOTHESIS_PORTFOLIO_HASH_STALE", "PortfolioSnapshot hash drifted")
    product_hash = recompute_product_snapshot_content_hash(product.catalog_source_document)
    if (
        product.content_hash != selection.product_snapshot_content_hash
        or product.content_hash != product.catalog_content_hash
        or product.content_hash != product_hash
    ):
        _fail("LIVE_HYPOTHESIS_PRODUCT_HASH_STALE", "ProductSnapshot hash drifted")

    evaluated_at = portfolio.source_versions["evaluated_at"]
    expected_gate_hashes: list[str] = []
    for gate in gates:
        document = {
            "schema": "live-operational-promotion-gate-v1",
            "team_run_id": str(team_run.id),
            "mandate_id": str(team_run.mandate_id),
            "mandate_version": team_run.mandate_version,
            "portfolio_snapshot_id": str(portfolio.id),
            "catalog_product_id": str(gate.catalog_product_id),
            "catalog_snapshot_id": str(gate.catalog_snapshot_id),
            "catalog_snapshot_version": gate.catalog_snapshot_version,
            "index_content_hash": gate.index_content_hash,
            "product_snapshot_id": str(product.id),
            "assessment_version": assessment.assessment_version,
            "ordinal": gate.ordinal,
            "stage": gate.stage,
            "gate_code": gate.gate_code,
            "outcome": gate.outcome,
            "reason_codes": gate.reason_codes,
            "rule_bundle": gate.rule_bundle_version,
            "evaluated_at": evaluated_at,
        }
        recomputed = canonical_sha256(document)
        if gate.content_hash != recomputed:
            _fail("LIVE_HYPOTHESIS_GATE_HASH_STALE", f"gate {gate.ordinal} hash drifted")
        expected_gate_hashes.append(recomputed)
    if tuple(expected_gate_hashes) != selection.assessment_gate_content_hashes:
        _fail("LIVE_HYPOTHESIS_GATE_HASH_STALE", "DTO gate hashes do not match current gates")

    assessment_document = {
        "schema": "live-operational-promotion-assessment-v1",
        "team_run_id": str(team_run.id),
        "mandate_id": str(team_run.mandate_id),
        "mandate_version": team_run.mandate_version,
        "portfolio_snapshot_id": str(portfolio.id),
        "catalog_product_id": str(assessment.catalog_product_id),
        "catalog_snapshot_id": str(assessment.catalog_snapshot_id),
        "catalog_snapshot_version": assessment.catalog_snapshot_version,
        "index_content_hash": assessment.index_content_hash,
        "product_snapshot_id": str(product.id),
        "assessment_version": assessment.assessment_version,
        "gate_hashes": expected_gate_hashes,
        "status": assessment.status,
        "reason_codes": assessment.reason_codes,
        "rule_bundle": assessment.rule_bundle_version,
        "evaluated_at": evaluated_at,
    }
    assessment_hash = canonical_sha256(assessment_document)
    if (
        assessment.content_hash != selection.product_promotion_assessment_content_hash
        or assessment.content_hash != assessment_hash
    ):
        _fail("LIVE_HYPOTHESIS_ASSESSMENT_HASH_STALE", "assessment hash drifted")


def _assert_current_catalog_projection(
    *,
    portfolio: PortfolioSnapshot,
    product: ProductSnapshot,
) -> None:
    """Fence a new selection to current truth without contaminating replay."""

    link = portfolio.catalog_organization_link
    state = (
        CatalogPortfolioSyncState.objects.select_for_update()
        .filter(
            organization_id=portfolio.organization_id,
            catalog_organization_link=link,
        )
        .first()
    )
    read_model = (
        PortfolioReadModel.objects.select_for_update()
        .filter(
            organization_id=portfolio.organization_id,
            catalog_organization_link=link,
            catalog_product_id=product.catalog_product_id,
        )
        .first()
    )
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.contract_version != "1.0"
        or state is None
        or state.status != CatalogSyncStatus.IDLE
        or state.last_error_code
        or not state.portfolio_cursor
        or state.last_event_cursor != state.observed_high_water_cursor
        or read_model is None
        or read_model.reconcile_required
        or read_model.catalog_snapshot_id != product.catalog_snapshot_id
        or read_model.catalog_snapshot_version != product.catalog_snapshot_version
        or read_model.sequence != product.sequence
        or read_model.content_hash != product.catalog_content_hash
    ):
        _fail("LIVE_HYPOTHESIS_PRODUCT_HASH_STALE", "Catalog projection no longer matches product")


def _assert_exact_lineage(
    *,
    team_run: TeamRun,
    portfolio: PortfolioSnapshot,
    product: ProductSnapshot,
    assessment: ProductPromotionAssessment,
    gates: Sequence[ProductPromotionGateResult],
    mandate: GrowthMandate,
) -> None:
    expected_gate_ids = tuple(str(value) for value in assessment.gate_result_ids)
    if (
        portfolio.team_run_id != team_run.id
        or team_run.portfolio_snapshot_id != portfolio.id
        or product.portfolio_snapshot_id != portfolio.id
        or product.portfolio_snapshot_item.portfolio_snapshot_id != portfolio.id
        or assessment.team_run_id != team_run.id
        or assessment.portfolio_snapshot_id != portfolio.id
        or assessment.product_snapshot_id != product.id
        or assessment.mandate_id != mandate.id
        or assessment.mandate_version != mandate.version
        or assessment.catalog_product_id != product.catalog_product_id
        or assessment.catalog_snapshot_id != product.catalog_snapshot_id
        or assessment.catalog_snapshot_version != product.catalog_snapshot_version
        or assessment.index_content_hash != product.catalog_content_hash
        or assessment.status != ProductPromotionStatus.READY
        or assessment.rule_bundle_version != "STRICT_V2"
        or assessment.reason_codes != []
        or len(gates) != len(STRICT_V2_FULL_GATE_CODES)
        or tuple(str(gate.id) for gate in gates) != expected_gate_ids
        or tuple(gate.ordinal for gate in gates) != tuple(range(1, 12))
        or tuple(gate.gate_code for gate in gates) != STRICT_V2_FULL_GATE_CODES
        or any(
            gate.team_run_id != team_run.id
            or gate.portfolio_snapshot_id != portfolio.id
            or gate.product_snapshot_id != product.id
            or gate.mandate_id != mandate.id
            or gate.mandate_version != mandate.version
            or gate.assessment_version != assessment.assessment_version
            or gate.stage != ProductPromotionGateStage.FULL_SNAPSHOT
            or gate.outcome != ProductPromotionGateOutcome.PASS
            or gate.reason_codes != []
            or gate.rule_bundle_version != "STRICT_V2"
            for gate in gates
        )
    ):
        _fail(
            "LIVE_HYPOTHESIS_LINEAGE_INVALID",
            "assessment is not the exact 11-PASS STRICT_V2 LIVE lineage",
        )


def _assert_market_scope(
    *,
    selection: LiveResearchHypothesisSelectionV1,
    product: ProductSnapshot,
    products: tuple[str, ...],
    regions: tuple[str, ...],
    account_types: tuple[str, ...],
    blocked_regions: tuple[str, ...],
    blocked_industries: tuple[str, ...],
) -> None:
    if str(product.catalog_product_id) not in products:
        _fail("LIVE_HYPOTHESIS_PRODUCT_OUTSIDE_MANDATE", "product is outside mandate")
    allowed_direct = direct_account_type_allowlist_for_product(product)
    target = _normalized_account_type(selection.target_account_type)
    if allowed_direct != frozenset({"__UNRESOLVED_DIRECT_BUYER__"}) and target not in {
        _normalized_account_type(value) for value in allowed_direct
    }:
        _fail("LIVE_HYPOTHESIS_NOT_DIRECT_ACCOUNT", "target account is not a direct buyer")
    if target not in {_normalized_account_type(value) for value in account_types}:
        _fail("LIVE_HYPOTHESIS_ACCOUNT_OUTSIDE_MANDATE", "target account is outside mandate")
    if selection.geographic_region not in regions:
        _fail("LIVE_HYPOTHESIS_REGION_OUTSIDE_MANDATE", "region is outside mandate")
    if selection.geographic_region in blocked_regions:
        _fail("LIVE_HYPOTHESIS_REGION_BLOCKED", "region is blocked by mandate")
    if selection.downstream_industry in blocked_industries:
        _fail("LIVE_HYPOTHESIS_INDUSTRY_BLOCKED", "industry is blocked by mandate")


def _product_market_gates(*, direct_account_unresolved: bool = False) -> list[dict[str, Any]]:
    gates = [
        {"gate_code": code, "outcome": "PASS", "reason_codes": []}
        for code in LIVE_RESEARCH_GATE_CODES
    ]
    if direct_account_unresolved:
        direct_gate = next(gate for gate in gates if gate["gate_code"] == "DIRECT_ACCOUNT_TYPE")
        direct_gate.update(
            outcome="REVIEW",
            reason_codes=["DIRECT_ACCOUNT_RELATION_REQUIRES_INDEPENDENT_RESEARCH"],
        )
    return gates


def _selection_rationale(
    *,
    selection: LiveResearchHypothesisSelectionV1,
    gates: Sequence[Mapping[str, Any]],
    content_hash: str,
) -> dict[str, Any]:
    return {
        "decision_authority": "DETERMINISTIC_LIVE_RESEARCH_SELECTION_SERVICE",
        "schema": LIVE_RESEARCH_HYPOTHESIS_SCHEMA,
        "reason_codes": ["STRICT_V2_READY_RESEARCH_HYPOTHESIS_SELECTED"],
        "research_only": True,
        "customer_side_effects": False,
        "delivery_authorization": "NONE",
        "score_effect": LIVE_RESEARCH_HYPOTHESIS_SCORE_EFFECT,
        "preferred_channel": NO_OUTBOUND_CHANNEL,
        "research_source_feasibility": selection.research_source_feasibility,
        "all_product_market_gates_pass": all(gate["outcome"] == "PASS" for gate in gates),
        "content_hash": content_hash,
    }


def _content_document(
    *,
    selection: LiveResearchHypothesisSelectionV1,
    product: ProductSnapshot,
    gates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "schema": LIVE_RESEARCH_HYPOTHESIS_SCHEMA,
        "selection_input": selection.model_dump(mode="json"),
        "catalog_product_id": str(product.catalog_product_id),
        "preferred_channel": NO_OUTBOUND_CHANNEL,
        "product_market_gates": list(gates),
        "status": ProductMarketHypothesisStatus.SELECTED,
        "research_only": True,
        "customer_side_effects": False,
        "delivery_authorization": "NONE",
        "score_effect": LIVE_RESEARCH_HYPOTHESIS_SCORE_EFFECT,
    }


def _hypothesis_values(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    team_run: TeamRun,
    portfolio: PortfolioSnapshot,
    product: ProductSnapshot,
    assessment: ProductPromotionAssessment,
    selection: LiveResearchHypothesisSelectionV1,
) -> dict[str, Any]:
    gates = _product_market_gates(
        direct_account_unresolved=(
            direct_account_type_allowlist_for_product(product)
            == frozenset({"__UNRESOLVED_DIRECT_BUYER__"})
        )
    )
    content_hash = canonical_sha256(
        _content_document(selection=selection, product=product, gates=gates)
    )
    return {
        "organization": organization,
        "execution_mode": ExecutionMode.LIVE,
        "correlation_id": team_run.correlation_id,
        "simulation": False,
        "scenario": None,
        "team": team,
        "mandate": mandate,
        "mandate_version": mandate.version,
        "portfolio_snapshot": portfolio,
        "product_snapshot": product,
        "product_promotion_assessment": assessment,
        "application_scenario": selection.application_scenario,
        "downstream_industry": selection.downstream_industry,
        "target_account_type": selection.target_account_type,
        "geographic_region": selection.geographic_region,
        "preferred_channel": NO_OUTBOUND_CHANNEL,
        "value_proposition": selection.value_proposition,
        "conversion_action": selection.conversion_action,
        "supporting_evidence": list(selection.supporting_evidence),
        "assumptions": list(selection.assumptions),
        "unknowns": list(selection.unknowns),
        "risks": list(selection.risks),
        "product_market_gates": gates,
        "product_market_score": Decimal(selection.product_market_score),
        "score_version": selection.score_version,
        "selection_rationale": _selection_rationale(
            selection=selection,
            gates=gates,
            content_hash=content_hash,
        ),
        "confidence": Decimal(str(selection.confidence)),
        "status": ProductMarketHypothesisStatus.SELECTED,
        "version": 1,
        "supersedes": None,
        "stale_reason_codes": [],
        "source_artifact_ids": [],
        "content_hash": content_hash,
    }


def _assert_existing_hypothesis(
    *,
    hypothesis: ProductMarketHypothesis,
    expected: Mapping[str, Any],
) -> None:
    for field, wanted in expected.items():
        actual = (
            getattr(hypothesis, f"{field}_id", None)
            if hasattr(wanted, "pk")
            else getattr(hypothesis, field)
        )
        comparison = wanted.pk if hasattr(wanted, "pk") else wanted
        if actual != comparison:
            _fail(
                "LIVE_HYPOTHESIS_IDEMPOTENCY_RESULT_INVALID",
                f"persisted hypothesis field {field} drifted",
            )
    try:
        hypothesis.full_clean()
    except DjangoValidationError as exc:
        raise LiveHypothesisSelectionError(
            "LIVE_HYPOTHESIS_IDEMPOTENCY_RESULT_INVALID",
            "persisted hypothesis failed validation",
        ) from exc


def _find_replay(
    *,
    organization: Organization,
    idempotency_key: str,
    request_hash: str,
    expected: Mapping[str, Any],
) -> LiveResearchHypothesisSelectionResult | None:
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(organization=organization, idempotency_key=idempotency_key)
        .first()
    )
    if record is None:
        return None
    if (
        record.operation_type != LIVE_RESEARCH_HYPOTHESIS_OPERATION
        or record.request_hash != request_hash
        or record.target_entity_type != "ProductMarketHypothesis"
        or record.target_entity_id is None
        or record.status != IdempotencyStatus.SUCCEEDED
        or record.execution_mode != ExecutionMode.LIVE
        or record.simulation
        or record.scenario_id is not None
    ):
        _fail(
            "LIVE_HYPOTHESIS_IDEMPOTENCY_CONFLICT",
            "idempotency key is bound to another request",
        )
    hypothesis = (
        ProductMarketHypothesis.objects.select_for_update()
        .filter(
            id=record.target_entity_id,
            organization=organization,
        )
        .first()
    )
    if hypothesis is None:
        _fail(
            "LIVE_HYPOTHESIS_IDEMPOTENCY_RESULT_INVALID",
            "persisted idempotency target is missing",
        )
    _assert_existing_hypothesis(hypothesis=hypothesis, expected=expected)
    return LiveResearchHypothesisSelectionResult(hypothesis=hypothesis, created=False)


@transaction.atomic
def select_live_research_hypothesis(
    *,
    organization: Organization,
    actor,
    selection: LiveResearchHypothesisSelectionV1 | Mapping[str, Any],
    idempotency_key: str,
    request_id: str = "",
) -> LiveResearchHypothesisSelectionResult:
    """Select exactly one research-only hypothesis from current LIVE product truth."""

    dto = _selection_input(selection)
    key = _canonical_idempotency_key(idempotency_key)
    locked_organization = (
        Organization.objects.select_for_update().filter(id=organization.id).first()
    )
    if (
        locked_organization is None
        or locked_organization.status != OrganizationStatus.ACTIVE
        or locked_organization.type != OrganizationType.SUPPLIER
    ):
        _fail(
            "LIVE_HYPOTHESIS_ORGANIZATION_INVALID",
            "an active supplier organization is required",
        )
    _require_operator(organization=locked_organization, actor=actor)
    checked_at = _database_now()

    team = (
        CompanyGrowthTeam.objects.select_for_update()
        .filter(
            id=UUID(dto.team_id),
            organization=locked_organization,
        )
        .first()
    )
    # Post-hoc canonical materialization replays a COMPLETED research run and
    # must still be able to select its already-frozen hypothesis while the live
    # Supervisor is DEGRADED (a bounded child failure does not invalidate the
    # team's product truth).  ACTIVE and DEGRADED both carry a valid mandate
    # and portfolio lineage.
    if team is None or team.status not in {TeamStatus.ACTIVE, TeamStatus.DEGRADED}:
        _fail("LIVE_HYPOTHESIS_TEAM_INVALID", "active company Growth team was not found")
    mandate = (
        GrowthMandate.objects.select_for_update()
        .filter(
            id=UUID(dto.mandate_id),
            organization=locked_organization,
            company_growth_team=team,
        )
        .first()
    )
    if mandate is None or mandate.version != dto.mandate_version:
        _fail("LIVE_HYPOTHESIS_MANDATE_LINEAGE_INVALID", "mandate version was not found")
    products, regions, account_types, blocked_regions, blocked_industries = (
        _require_research_only_mandate(
            mandate=mandate,
            team=team,
            checked_at=checked_at,
        )
    )
    binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            id=UUID(dto.runtime_binding_id),
            organization=locked_organization,
            team=team,
        )
        .first()
    )
    if binding is None:
        _fail("LIVE_HYPOTHESIS_RUNTIME_FENCE_INVALID", "LIVE_SHADOW binding was not found")
    _assert_binding(binding=binding, team=team, mandate=mandate, selection=dto)
    team_run = (
        TeamRun.objects.select_for_update()
        .select_related("runtime_binding", "mandate")
        .filter(
            id=UUID(dto.team_run_id),
            organization=locked_organization,
            team=team,
        )
        .first()
    )
    if team_run is None:
        _fail("LIVE_HYPOTHESIS_TEAM_RUN_INVALID", "TeamRun was not found")
    _assert_team_run(
        team_run=team_run,
        team=team,
        mandate=mandate,
        binding=binding,
        selection=dto,
    )
    portfolio = (
        PortfolioSnapshot.objects.select_for_update()
        .select_related("catalog_organization_link")
        .filter(
            id=UUID(dto.portfolio_snapshot_id),
            organization=locked_organization,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario=None,
        )
        .first()
    )
    product = (
        ProductSnapshot.objects.select_for_update()
        .select_related("portfolio_snapshot_item")
        .filter(
            id=UUID(dto.product_snapshot_id),
            organization=locked_organization,
            portfolio_snapshot=portfolio,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario=None,
        )
        .first()
        if portfolio is not None
        else None
    )
    assessment = (
        ProductPromotionAssessment.objects.select_for_update()
        .filter(
            id=UUID(dto.product_promotion_assessment_id),
            organization=locked_organization,
            portfolio_snapshot=portfolio,
            product_snapshot=product,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario=None,
        )
        .first()
        if portfolio is not None and product is not None
        else None
    )
    if portfolio is None or product is None or assessment is None:
        _fail("LIVE_HYPOTHESIS_LINEAGE_INVALID", "portfolio/product/assessment lineage is missing")
    try:
        gate_ids = tuple(UUID(str(value)) for value in assessment.gate_result_ids)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveHypothesisSelectionError(
            "LIVE_HYPOTHESIS_LINEAGE_INVALID",
            "assessment gate IDs are invalid",
        ) from exc
    gate_rows = list(ProductPromotionGateResult.objects.select_for_update().filter(id__in=gate_ids))
    by_id = {gate.id: gate for gate in gate_rows}
    try:
        gates = tuple(by_id[gate_id] for gate_id in gate_ids)
    except KeyError as exc:
        raise LiveHypothesisSelectionError(
            "LIVE_HYPOTHESIS_LINEAGE_INVALID",
            "one or more assessment gates are missing",
        ) from exc
    _assert_exact_lineage(
        team_run=team_run,
        portfolio=portfolio,
        product=product,
        assessment=assessment,
        gates=gates,
        mandate=mandate,
    )
    _assert_frozen_product_truth(
        team_run=team_run,
        portfolio=portfolio,
        product=product,
        assessment=assessment,
        gates=gates,
        selection=dto,
    )
    _assert_market_scope(
        selection=dto,
        product=product,
        products=products,
        regions=regions,
        account_types=account_types,
        blocked_regions=blocked_regions,
        blocked_industries=blocked_industries,
    )
    expected_evidence = (
        f"catalog-product:{product.catalog_product_id}",
        f"growth-product-snapshot:{product.id}",
        f"product-promotion-assessment:{assessment.id}",
        f"growth-mandate:{mandate.id}:v{mandate.version}",
    )
    if dto.supporting_evidence != expected_evidence:
        _fail(
            "LIVE_HYPOTHESIS_EVIDENCE_LINEAGE_INVALID",
            "supporting evidence must be the exact frozen lineage refs",
        )

    expected = _hypothesis_values(
        organization=locked_organization,
        team=team,
        mandate=mandate,
        team_run=team_run,
        portfolio=portfolio,
        product=product,
        assessment=assessment,
        selection=dto,
    )
    request_hash = canonical_sha256(
        {
            "operation": LIVE_RESEARCH_HYPOTHESIS_OPERATION_VERSION,
            "selection": dto.model_dump(mode="json"),
        }
    )
    replay = _find_replay(
        organization=locked_organization,
        idempotency_key=key,
        request_hash=request_hash,
        expected=expected,
    )
    if replay is not None:
        return replay

    # Current projection is an admission fence for a new selection. Exact
    # idempotent replay above intentionally depends only on immutable frozen
    # lineage so later Catalog projection changes cannot rewrite history.
    _assert_current_catalog_projection(portfolio=portfolio, product=product)

    existing_selection = (
        ProductMarketHypothesis.objects.select_for_update()
        .filter(
            team=team,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            status__in=[
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
            ],
        )
        .first()
    )
    if existing_selection is not None:
        _fail(
            "LIVE_HYPOTHESIS_SELECTION_CONFLICT",
            "another LIVE hypothesis already owns the unique selection",
        )
    if (
        ProductMarketHypothesis.objects.select_for_update()
        .filter(
            team=team,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            content_hash=expected["content_hash"],
        )
        .exists()
    ):
        _fail(
            "LIVE_HYPOTHESIS_SELECTION_CONFLICT",
            "hypothesis content already exists outside this idempotent operation",
        )

    hypothesis = ProductMarketHypothesis(**expected)
    hypothesis.full_clean()
    hypothesis.save()
    now = _database_now()
    IdempotencyRecord.objects.create(
        organization=locked_organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=team_run.correlation_id,
        simulation=False,
        scenario_id=None,
        logical_operation_id=f"live-research-hypothesis:{hypothesis.id}",
        action_version=hypothesis.version,
        idempotency_key=key,
        operation_type=LIVE_RESEARCH_HYPOTHESIS_OPERATION,
        target_entity_type="ProductMarketHypothesis",
        target_entity_id=hypothesis.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"product-market-hypothesis:{hypothesis.id}",
        completed_at=now,
    )
    AuditEvent.objects.create(
        organization=locked_organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor.id),
        action="portfolio.live_research_hypothesis_selected",
        entity_type="ProductMarketHypothesis",
        entity_id=hypothesis.id,
        before=None,
        after={
            "schema": LIVE_RESEARCH_HYPOTHESIS_SCHEMA,
            "status": ProductMarketHypothesisStatus.SELECTED,
            "content_hash": hypothesis.content_hash,
            "preferred_channel": NO_OUTBOUND_CHANNEL,
            "research_only": True,
            "customer_side_effects": False,
            "delivery_authorization": "NONE",
            "source_fetches": 0,
            "page_publishes": 0,
            "deliveries": 0,
        },
        request_id=request_id,
    )
    return LiveResearchHypothesisSelectionResult(hypothesis=hypothesis, created=True)


__all__ = [
    "LIVE_RESEARCH_GATE_CODES",
    "LiveHypothesisSelectionError",
    "LiveResearchHypothesisSelectionResult",
    "LiveResearchHypothesisSelectionV1",
    "NO_OUTBOUND_CHANNEL",
    "select_live_research_hypothesis",
]
