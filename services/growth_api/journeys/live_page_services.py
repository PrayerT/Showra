"""Fail-closed LIVE Catalog page materialization without channel or send state.

This module is an internal application service.  It accepts identifiers and a
typed Catalog Provider, but it does not accept browser/model-authored page
copy.  The only supported page module is built deterministically from the
frozen Journey, verified account evidence, and selected Catalog OUTBOUND
claims.

Provider I/O is deliberately performed without database locks.  Every step is
surrounded by a persisted idempotency claim and a fresh lineage fence.  A
known upstream page is disabled on any later failure; unknown outcomes retain
enough ledger state to be replayed or reconciled.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from growth_runtime.live_page_content_contracts import (
    ContentResearchInputV1,
    LandingSemanticProposalV1,
    PageEmphasisV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_page_content_runtime_contracts import LivePageContentRunInputV1
from growth_runtime.portfolio_django_port import mandate_content_hash
from portfolio.contracts import (
    recompute_product_snapshot_content_hash,
    validate_catalog_product_snapshot,
)
from portfolio.models import (
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
)
from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_PROVIDER_ID,
    CATALOG_GROWTH_PAGE_PROVIDER_VERSION,
    CATALOG_GROWTH_PAGE_TEMPLATE,
)
from providers.contracts import (
    DataAuthorizationBasis,
    PageCapabilities,
    PageCreateRequest,
    PageCtaIntent,
    PageModule,
    ShowraPageProvider,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import PageStatus as ProviderPageStatus
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItemStatus,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

from .canonical_mandate_evidence import is_exact_current_mandate_scope_evidence_v1
from .contracts import JourneyAccountInputV1
from .models import (
    AutomationStopLatch,
    DeliveryReadiness,
    EpistemicType,
    EvidenceObject,
    GateOutcome,
    GateResult,
    JourneyStatus,
    PageStatus,
    PersonalizedPageVersion,
    ProspectJourney,
)
from .preparation_services import _audit_content

LIVE_PAGE_OPERATION = "LIVE_CATALOG_PAGE_ONLY_V1"
LIVE_PAGE_LEASE = timedelta(minutes=10)
LIVE_PAGE_MIN_VALIDITY = timedelta(hours=1)
LIVE_PAGE_MAX_VALIDITY = timedelta(days=30)
LIVE_PAGE_CLOCK_SKEW = timedelta(minutes=5)
LIVE_PAGE_MODULE_KEYS = ("application-fit",)
LIVE_PAGE_CONTENT_LEDGER_SCHEMA = "showra.growth.live-page-content-ledger.v1"
LIVE_PAGE_CONTENT_INPUT_USAGE_KEY = "live_page_content_research_input_v1"
LIVE_PAGE_CONTENT_ARTIFACT_TYPE = "LANDING_SEMANTIC_PROPOSAL"
LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA = "showra.growth.landing-semantic-proposal.v1"
LIVE_PAGE_CONTENT_APPLICATION_TYPE = "LANDING_SEMANTIC_PROPOSAL_RECORDED"
LIVE_PAGE_CONTENT_APPLICATION_SERVICE = "live-page-content-application-service-v1"
LIVE_PAGE_CONTENT_APPLICATION_POLICY = "live-page-content-application-policy-v1"

_PROVIDER_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CONTROLLED_PREVIEW_REF = re.compile(r"^/s/[A-Za-z0-9_-]{20,200}$")
_PAGE_PROVIDER_ATTEMPT_CODE = re.compile(
    r"^PAGE_IO_(?P<count>[1-4])(?:_(?:CREATE|PUBLISH|VALIDATE|DISABLE)|:)"
)
_PUBLIC_OR_AUTHORIZED = frozenset(
    {
        DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL.value,
    }
)
_STANDARD_ACCOUNT_GATES = frozenset(
    {
        "ENTITY_IDENTITY",
        "DIRECT_PROCUREMENT_CHAIN",
        "APPLICATION_TECHNICAL_FIT",
        "REGION",
        "ACCOUNT_TYPE",
        "EXCLUSION",
    }
)
_IDENTITY_AND_DIRECT_GATES = frozenset(
    {
        "ENTITY_IDENTITY",
        "DIRECT_PROCUREMENT_CHAIN",
    }
)
_MANDATE_SCOPE_GATES = frozenset({"REGION", "ACCOUNT_TYPE", "EXCLUSION"})
_LIVE_EXECUTION_PROFILES = frozenset(
    {
        ExecutionProfile.LIVE_SHADOW,
        ExecutionProfile.LIVE_CANARY,
        ExecutionProfile.LIVE_ACTIVE,
    }
)
_DISABLE_REASON_CODES = frozenset(
    {
        "CAMPAIGN_PAUSED",
        "JOURNEY_STOPPED",
        "MANDATE_REVOKED",
        "PAGE_EXPIRED",
        "RUNTIME_STOPPED",
        "PAGE_RECONCILIATION",
        "OPERATOR_DISABLED",
    }
)
_UPSTREAM_REF_PREFIX = "catalog-page-version:"
_DISABLED_UPSTREAM_REF_PREFIX = "catalog-page-version-disabled:"


class LivePageMaterializationError(ValueError):
    """Fail-closed service error with a stable reason code."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        provider_call_count: int = 0,
        external_write_count: int = 0,
    ) -> None:
        self.reason_code = reason_code
        self.provider_call_count = provider_call_count
        self.external_write_count = external_write_count
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class LivePageMaterializationResult:
    journey_id: UUID
    journey_status: str
    delivery_readiness: str
    page_version_id: UUID
    provider_page_version_ref: str
    content_ref: str
    content_hash: str
    expires_at: datetime
    created: bool


@dataclass(frozen=True, slots=True)
class LivePageDisableResult:
    journey_id: UUID
    page_version_id: UUID
    page_status: str
    disabled: bool


@dataclass(frozen=True, slots=True)
class LivePageReconcileResult:
    journey_id: UUID
    disabled_orphans: int
    unresolved_operations: int


@dataclass(frozen=True, slots=True)
class LivePageContentPlanBinding:
    """Accepted ContentSpecialist proposal bound to its durable application.

    This envelope is produced by the Journey-bound runtime port.  The page
    service still rechecks its selected Claims and includes the complete
    proposal plus Artifact/Application lineage in the durable request hash.
    """

    artifact_ref: str
    artifact_content_hash: str
    application_ref: str
    application_content_hash: str
    proposal: LandingSemanticProposalV1


@dataclass(frozen=True, slots=True)
class _AccountTruth:
    legal_name: str
    region: str
    account_label: str
    website: str
    gate_evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _LockedScope:
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    team_run: TeamRun
    portfolio_snapshot: PortfolioSnapshot
    assessment: ProductPromotionAssessment
    hypothesis: ProductMarketHypothesis
    parent: MarketExperiment | GrowthProgram
    campaign: AutopilotCampaign
    product_snapshot: ProductSnapshot
    journey: ProspectJourney
    evidence: tuple[EvidenceObject, ...]
    gates: tuple[GateResult, ...]


@dataclass(frozen=True, slots=True)
class _ClaimedPageOperation:
    request: PageCreateRequest
    request_hash: str
    claim_started_at: datetime
    provider_binding_version: str
    controlled_preview_origin: str
    local_page_version: int
    replay: LivePageMaterializationResult | None


def _fail(reason_code: str, message: str) -> None:
    raise LivePageMaterializationError(reason_code, message)


def _canonical_identifier(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or _PROVIDER_IDENTIFIER.fullmatch(value) is None:
        _fail("LIVE_PAGE_INPUT_INVALID", f"{field_name} must be a canonical identifier")
    return value


def _canonical_claim_refs(values: Sequence[str]) -> tuple[str, ...]:
    refs = tuple(values)
    if (
        not 1 <= len(refs) <= 4
        or any(
            not isinstance(value, str) or _PROVIDER_IDENTIFIER.fullmatch(value) is None
            for value in refs
        )
        or len(refs) != len(set(refs))
    ):
        _fail(
            "LIVE_PAGE_INPUT_INVALID",
            "approved_claim_refs must contain 1-4 unique canonical values",
        )
    return tuple(sorted(refs))


def _normalize_preview_origin(value: object) -> str:
    if not isinstance(value, str) or value != value.strip():
        _fail("LIVE_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be canonical HTTPS")
    try:
        parsed = urlparse(value)
        hostname_value = parsed.hostname
        port_value = parsed.port
    except ValueError:
        _fail("LIVE_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be an HTTPS origin")
    if (
        parsed.scheme != "https"
        or not hostname_value
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.params
        or parsed.path not in {"", "/"}
    ):
        _fail("LIVE_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be an HTTPS origin")
    hostname = hostname_value.rstrip(".").lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
        (".localhost", ".invalid", ".test")
    ):
        _fail("LIVE_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin is not routable")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            _fail("LIVE_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin is not public")
    port = "" if port_value in {None, 443} else f":{port_value}"
    return f"https://{hostname}{port}"


def _canonical_preview_origin(value: str) -> str:
    normalized = _normalize_preview_origin(value)
    configured = _normalize_preview_origin(getattr(settings, "GROWTH_SHOWROOM_PUBLIC_ORIGIN", ""))
    if normalized != configured:
        _fail(
            "LIVE_PAGE_PREVIEW_ORIGIN_MISMATCH",
            "preview origin differs from this deployment's Showroom authority",
        )
    return normalized


def _canonical_expiry(value: datetime, *, now: datetime) -> datetime:
    if not isinstance(value, datetime) or timezone.is_naive(value):
        _fail("LIVE_PAGE_EXPIRY_INVALID", "expires_at must be timezone-aware")
    if value < now + LIVE_PAGE_MIN_VALIDITY or value > now + LIVE_PAGE_MAX_VALIDITY:
        _fail("LIVE_PAGE_EXPIRY_INVALID", "expires_at must be between 1 hour and 30 days")
    return value


def _safe_public_url(value: object) -> bool:
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        _port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or hostname.lower().endswith((".invalid", ".test", ".localhost"))
        or hostname.lower() in {"localhost", "localhost.localdomain"}
    ):
        return False
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return True
    return address.is_global


def _provider_admission(
    provider: ShowraPageProvider,
    *,
    template_version: str,
) -> tuple[PageCapabilities, str]:
    if not isinstance(provider, ShowraPageProvider):
        _fail("LIVE_PAGE_PROVIDER_INVALID", "provider does not implement ShowraPageProvider")
    try:
        capabilities = provider.capabilities()
    except Exception as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_PROVIDER_INVALID",
            "page Provider capabilities are unavailable",
        ) from exc
    descriptor = capabilities.descriptor
    if (
        template_version != CATALOG_GROWTH_PAGE_TEMPLATE
        or descriptor.provider_id != CATALOG_GROWTH_PAGE_PROVIDER_ID
        or descriptor.provider_version != CATALOG_GROWTH_PAGE_PROVIDER_VERSION
        or descriptor.supported_modes != (ProviderExecutionMode.LIVE,)
        or descriptor.simulation
        or descriptor.customer_side_effects
        or not descriptor.network_access
        or not capabilities.supports_create
        or not capabilities.supports_validate
        or not capabilities.supports_disable
        or capabilities.supports_public_publish
        or not capabilities.supports_controlled_preview
        or template_version not in capabilities.templates
    ):
        _fail(
            "LIVE_PAGE_PROVIDER_INVALID",
            "Provider is not the admitted private LIVE Catalog page binding",
        )
    return capabilities, f"{descriptor.provider_id}@{descriptor.provider_version}"


def _lock_scope(*, organization_id: UUID, journey_id: UUID) -> _LockedScope:
    base = (
        ProspectJourney.objects.filter(id=journey_id, organization_id=organization_id)
        .values(
            "runtime_binding_id",
            "mandate_id",
            "hypothesis_id",
            "product_snapshot_id",
            "campaign_id",
        )
        .first()
    )
    if base is None:
        _fail("LIVE_PAGE_SCOPE_NOT_FOUND", "Journey is unavailable in this organization")
    try:
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=base["runtime_binding_id"],
            organization_id=organization_id,
        )
        team = CompanyGrowthTeam.objects.select_for_update().get(
            id=binding.team_id,
            organization_id=organization_id,
        )
        mandate = GrowthMandate.objects.select_for_update().get(
            id=base["mandate_id"],
            organization_id=organization_id,
            company_growth_team_id=team.id,
        )
        campaign = AutopilotCampaign.objects.select_for_update().get(
            id=base["campaign_id"],
            organization_id=organization_id,
            team_id=team.id,
        )
        hypothesis = ProductMarketHypothesis.objects.select_for_update().get(
            id=base["hypothesis_id"],
            organization_id=organization_id,
            team_id=team.id,
        )
        product = ProductSnapshot.objects.select_for_update().get(
            id=base["product_snapshot_id"],
            organization_id=organization_id,
        )
        portfolio = PortfolioSnapshot.objects.select_for_update().get(
            id=product.portfolio_snapshot_id,
            organization_id=organization_id,
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=portfolio.team_run_id,
            organization_id=organization_id,
        )
        assessment = ProductPromotionAssessment.objects.select_for_update().get(
            id=hypothesis.product_promotion_assessment_id,
            organization_id=organization_id,
        )
        if campaign.experiment_id is not None:
            parent: MarketExperiment | GrowthProgram = MarketExperiment.objects.select_for_update(
                of=("self",)
            ).get(id=campaign.experiment_id, organization_id=organization_id)
        else:
            parent = GrowthProgram.objects.select_for_update(of=("self",)).get(
                id=campaign.growth_program_id,
                organization_id=organization_id,
            )
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
            campaign_id=campaign.id,
        )
    except (
        TeamRuntimeBinding.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        ProductSnapshot.DoesNotExist,
        PortfolioSnapshot.DoesNotExist,
        TeamRun.DoesNotExist,
        ProductPromotionAssessment.DoesNotExist,
        MarketExperiment.DoesNotExist,
        GrowthProgram.DoesNotExist,
        ProspectJourney.DoesNotExist,
    ) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_SCOPE_NOT_FOUND",
            "Journey lineage is incomplete in this organization",
        ) from exc
    evidence = tuple(
        EvidenceObject.objects.select_for_update()
        .filter(journey=journey, organization_id=organization_id)
        .order_by("evidence_ref", "id")
    )
    gates = tuple(
        GateResult.objects.select_for_update()
        .filter(journey=journey, organization_id=organization_id)
        .order_by("gate_code", "id")
    )
    return _LockedScope(
        team=team,
        binding=binding,
        mandate=mandate,
        team_run=team_run,
        portfolio_snapshot=portfolio,
        assessment=assessment,
        hypothesis=hypothesis,
        parent=parent,
        campaign=campaign,
        product_snapshot=product,
        journey=journey,
        evidence=evidence,
        gates=gates,
    )


def _assert_live_scope(scope: _LockedScope) -> None:
    journey = scope.journey
    mode_bound = (
        scope.binding,
        scope.team_run,
        scope.portfolio_snapshot,
        scope.assessment,
        scope.hypothesis,
        scope.parent,
        scope.campaign,
        scope.product_snapshot,
        journey,
        *scope.evidence,
        *scope.gates,
    )
    if journey.execution_mode != ExecutionMode.LIVE or journey.simulation:
        _fail("LIVE_PAGE_MODE_FENCE_INVALID", "Journey must be LIVE and non-simulated")
    for row in mode_bound:
        if (
            row.organization_id != journey.organization_id
            or row.execution_mode != ExecutionMode.LIVE
            or row.simulation
            or row.scenario_id is not None
            or row.correlation_id != scope.binding.correlation_id
        ):
            _fail(
                "LIVE_PAGE_MODE_FENCE_INVALID",
                f"{type(row).__name__} differs from the Journey LIVE scope",
            )
    binding = scope.binding
    if (
        binding.execution_profile not in _LIVE_EXECUTION_PROFILES
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or scope.team.status != TeamStatus.ACTIVE
        or scope.team.active_runtime_binding_id != binding.id
    ):
        _fail("LIVE_PAGE_RUNTIME_FENCE_INVALID", "LIVE runtime binding is not active")


def _assert_business_scope(scope: _LockedScope, *, now: datetime) -> None:
    mandate = scope.mandate
    campaign = scope.campaign
    hypothesis = scope.hypothesis
    product = scope.product_snapshot
    journey = scope.journey
    binding = scope.binding
    account_region = _account_region(journey)
    account_type = journey.account_type
    product_id = str(product.catalog_product_id)
    page_scope = mandate.portfolio_scope
    if (
        not isinstance(page_scope, Mapping)
        or page_scope.get("page_publish") is not True
        or page_scope.get("research_only") is True
    ):
        _fail(
            "LIVE_PAGE_MANDATE_PAGE_AUTHORITY_INVALID",
            "active Mandate does not authorize the standard Journey page lane",
        )
    if (
        mandate.organization_id != journey.organization_id
        or mandate.company_growth_team_id != scope.team.id
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != journey.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or product_id in {str(value) for value in mandate.excluded_product_ids}
        or (
            mandate.allowed_product_ids is not None
            and product_id not in {str(value) for value in mandate.allowed_product_ids}
        )
        or account_type not in set(mandate.allowed_account_types)
        or account_region not in set(mandate.allowed_regions)
        or account_region in set(mandate.blocked_regions)
        or not isinstance(mandate.allowed_claim_policy, Mapping)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail("LIVE_PAGE_MANDATE_FENCE_INVALID", "Journey is outside the active Mandate")
    if (
        campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != product.id
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
        or journey.campaign_id != campaign.id
        or journey.mandate_id != mandate.id
        or journey.hypothesis_id != hypothesis.id
        or journey.product_snapshot_id != product.id
        or journey.runtime_binding_id != binding.id
        or journey.activation_epoch != binding.activation_epoch
        or journey.binding_generation != binding.generation
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or scope.team_run.runtime_binding_id != binding.id
        or scope.team_run.mandate_id != mandate.id
        or scope.portfolio_snapshot.team_run_id != scope.team_run.id
    ):
        _fail("LIVE_PAGE_LINEAGE_INVALID", "Campaign/Journey lineage is stale")
    parent_runnable = (
        isinstance(scope.parent, MarketExperiment)
        and scope.parent.status == MarketExperimentStatus.RUNNING
        and scope.parent.evaluation_due_at > now
    ) or (
        isinstance(scope.parent, GrowthProgram)
        and scope.parent.status
        in {
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        }
    )
    if (
        not parent_runnable
        or scope.parent.team_id != scope.team.id
        or scope.parent.mandate_id != mandate.id
        or scope.parent.hypothesis_id != hypothesis.id
        or scope.parent.product_snapshot_id != product.id
        or scope.parent.runtime_binding_id != binding.id
        or hypothesis.status
        not in {
            ProductMarketHypothesisStatus.SELECTED,
            ProductMarketHypothesisStatus.TESTING,
            ProductMarketHypothesisStatus.VALIDATED,
        }
        or bool(hypothesis.stale_reason_codes)
        or hypothesis.mandate_id != mandate.id
        or hypothesis.product_snapshot_id != product.id
        or hypothesis.portfolio_snapshot_id != scope.portfolio_snapshot.id
        or hypothesis.product_promotion_assessment_id != scope.assessment.id
    ):
        _fail("LIVE_PAGE_LINEAGE_INVALID", "product-market parent lineage is stale")


def _assert_product_truth(scope: _LockedScope) -> None:
    product = scope.product_snapshot
    assessment = scope.assessment
    try:
        product.full_clean()
        assessment.full_clean()
        catalog_document = validate_catalog_product_snapshot(product.catalog_source_document)
        catalog_hash = recompute_product_snapshot_content_hash(product.catalog_source_document)
    except (DjangoValidationError, TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_PRODUCT_TRUTH_INVALID",
            "Catalog ProductSnapshot no longer validates",
        ) from exc
    if (
        product.simulation_override_id is not None
        or product.content_hash != product.catalog_content_hash
        or catalog_hash != product.catalog_content_hash
        or catalog_document.content_hash != product.catalog_content_hash
        or product.publication_status != "PUBLISHED"
        or assessment.status != ProductPromotionStatus.READY
        or assessment.product_snapshot_id != product.id
        or assessment.portfolio_snapshot_id != scope.portfolio_snapshot.id
        or assessment.mandate_id != scope.mandate.id
        or assessment.mandate_version != scope.mandate.version
        or assessment.team_run_id != scope.team_run.id
        or assessment.rule_bundle_version != "STRICT_V2"
    ):
        _fail(
            "LIVE_PAGE_PRODUCT_TRUTH_INVALID",
            "LIVE page requires unmodified, STRICT_V2 READY Catalog truth",
        )


def _account_region(journey: ProspectJourney) -> str:
    profile = journey.account_profile
    if isinstance(profile, Mapping):
        value = profile.get("geographic_region") or profile.get("jurisdiction")
        if isinstance(value, str):
            return value
    return ""


def _gate_bundle(scope: _LockedScope) -> frozenset[str]:
    codes = frozenset(item.gate_code for item in scope.gates)
    if codes != _STANDARD_ACCOUNT_GATES:
        _fail(
            "LIVE_PAGE_ACCOUNT_GATES_INVALID",
            "Journey does not carry the complete standard six-gate bundle",
        )
    if (
        len(scope.gates) != len(codes)
        or any(not item.critical or item.outcome != GateOutcome.PASS for item in scope.gates)
        or len({item.input_hash for item in scope.gates}) != 1
        or len({item.rule_version for item in scope.gates}) != 1
        or any(not item.evidence_refs or item.contrary_evidence_refs for item in scope.gates)
    ):
        _fail("LIVE_PAGE_ACCOUNT_GATES_INVALID", "all persisted account gates must PASS")
    return codes


def _assert_account_truth(scope: _LockedScope, *, now: datetime) -> _AccountTruth:
    journey = scope.journey
    if (
        journey.status != JourneyStatus.ELIGIBLE
        or journey.account_gate_status != GateOutcome.PASS
        or journey.delivery_readiness != DeliveryReadiness.NOT_READY
        or not journey.legal_entity_key
        or "UNVERIFIED" in journey.legal_entity_key.upper()
    ):
        _fail(
            "LIVE_PAGE_JOURNEY_NOT_ELIGIBLE",
            "page-only materialization requires an untouched deterministic ELIGIBLE Journey",
        )
    if AutomationStopLatch.objects.filter(
        journey=journey,
        organization_id=journey.organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
    ).exists():
        _fail(
            "LIVE_PAGE_JOURNEY_STOPPED",
            "Journey automation stop latch blocks private-page materialization",
        )
    gate_codes = _gate_bundle(scope)
    evidence_by_ref: dict[str, EvidenceObject] = {}
    for item in scope.evidence:
        authorized_basis = item.legal_basis in _PUBLIC_OR_AUTHORIZED or (
            is_exact_current_mandate_scope_evidence_v1(item, scope.mandate)
        )
        if (
            not authorized_basis
            or item.source_type.upper() == "SIMULATION_FIXTURE"
            or "SIMULATION" in item.provider_name.upper()
            or not _safe_public_url(item.source_url)
            or not _safe_public_url(item.canonical_url)
            or (isinstance(item.object_value, Mapping) and item.object_value.get("simulation"))
            or item.epistemic_type
            not in {EpistemicType.VERIFIED_FACT, EpistemicType.SUPPORTED_INFERENCE}
            or (item.valid_until is not None and item.valid_until <= now)
        ):
            continue
        evidence_by_ref[item.evidence_ref] = item
    gate_evidence = {str(ref) for gate in scope.gates for ref in gate.evidence_refs}
    if not gate_evidence or not gate_evidence.issubset(evidence_by_ref):
        _fail(
            "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID",
            "gate evidence is missing, expired, simulated, or unauthorized",
        )
    mandate_evidence_refs = {
        ref
        for ref, evidence in evidence_by_ref.items()
        if is_exact_current_mandate_scope_evidence_v1(evidence, scope.mandate)
    }
    if mandate_evidence_refs:
        for gate in scope.gates:
            refs = set(map(str, gate.evidence_refs))
            ordinary_refs = refs - mandate_evidence_refs
            if (refs & mandate_evidence_refs and gate.gate_code not in _MANDATE_SCOPE_GATES) or (
                gate.gate_code in _MANDATE_SCOPE_GATES
                and (
                    not mandate_evidence_refs.issubset(refs)
                    or not any(
                        evidence_by_ref[ref].legal_basis in _PUBLIC_OR_AUTHORIZED
                        for ref in ordinary_refs
                    )
                )
            ):
                _fail(
                    "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID",
                    "Mandate authority may support only policy gates with enterprise facts",
                )
    for gate in scope.gates:
        if gate.gate_code in _IDENTITY_AND_DIRECT_GATES and any(
            evidence_by_ref[str(ref)].epistemic_type != EpistemicType.VERIFIED_FACT
            for ref in gate.evidence_refs
        ):
            _fail(
                "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID",
                "identity and direct-account gates require verified facts",
            )

    del gate_codes
    try:
        account = JourneyAccountInputV1.model_validate(journey.account_profile)
    except (TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_ACCOUNT_TRUTH_INVALID",
            "Journey account profile does not match the frozen contract",
        ) from exc
    labels = {item.upper() for item in account.source_labels}
    if (
        account.normalized_account_key != journey.normalized_account_key
        or account.legal_entity_key != journey.legal_entity_key
        or account.account_type != journey.account_type
        or not _safe_public_url(account.website)
        or any("SIMULATION" in value or "UNVERIFIED" in value for value in labels)
        or not labels.intersection(
            {"PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL", "OFFICIAL_REGISTRY"}
        )
        or "SIMULATION" in account.provider_version.upper()
        or "UNVERIFIED" in account.provider_result_ref.upper()
    ):
        _fail(
            "LIVE_PAGE_ACCOUNT_TRUTH_INVALID",
            "Journey does not identify a verified public/authorized enterprise",
        )
    if not any(
        item.subject_entity_ref
        in {journey.legal_entity_key, f"account:{journey.normalized_account_key}"}
        for item in evidence_by_ref.values()
    ):
        _fail(
            "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID",
            "Journey lacks entity-bound verified evidence",
        )
    return _AccountTruth(
        legal_name=account.legal_name,
        region=account.geographic_region,
        account_label=account.account_type,
        website=account.website,
        gate_evidence_refs=tuple(sorted(gate_evidence)),
    )


def _approved_claims(product: ProductSnapshot) -> dict[str, Mapping[str, Any]]:
    if not isinstance(product.approved_claims, list):
        return {}
    return {
        str(item["claim_id"]): item
        for item in product.approved_claims
        if isinstance(item, Mapping)
        and isinstance(item.get("claim_id"), str)
        and _PROVIDER_IDENTIFIER.fullmatch(item["claim_id"]) is not None
        and item.get("approval_scope") == "OUTBOUND"
        and isinstance(item.get("text"), str)
        and bool(item["text"].strip())
        and isinstance(item.get("evidence_ids"), list)
        and bool(item["evidence_ids"])
    }


def _content_ref_uuid(value: str, *, prefix: str) -> UUID:
    marker = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(marker):
        _fail("LIVE_PAGE_CONTENT_PLAN_DRIFT", f"{prefix} reference is invalid")
    try:
        return UUID(value[len(marker) :])
    except (TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            f"{prefix} reference is invalid",
        ) from exc


def _journey_content_hash_at_version(journey: ProspectJourney, *, version: int) -> str:
    return canonical_live_page_content_hash(
        {
            "id": str(journey.id),
            "organization_id": str(journey.organization_id),
            "version": version,
            "campaign_id": str(journey.campaign_id),
            "mandate_id": str(journey.mandate_id),
            "mandate_version": journey.mandate_version,
            "hypothesis_id": str(journey.hypothesis_id),
            "product_snapshot_id": str(journey.product_snapshot_id),
            "runtime_binding_id": str(journey.runtime_binding_id),
            "activation_epoch": journey.activation_epoch,
            "binding_generation": journey.binding_generation,
            "normalized_account_key": journey.normalized_account_key,
            "legal_entity_key": journey.legal_entity_key,
            "account_profile": journey.account_profile,
            "account_type": journey.account_type,
            "account_gate_status": journey.account_gate_status,
            "risks": journey.risks,
            "unknowns": journey.unknowns,
            "delivery_readiness": journey.delivery_readiness,
            "status": journey.status,
        }
    )


def _qualification_snapshot_hash(scope: _LockedScope, *, journey_version: int) -> str:
    evidence_by_ref = {item.evidence_ref: item for item in scope.evidence}
    used_refs = tuple(sorted({str(ref) for gate in scope.gates for ref in gate.evidence_refs}))
    if not used_refs or any(ref not in evidence_by_ref for ref in used_refs):
        _fail("LIVE_PAGE_CONTENT_PLAN_DRIFT", "qualification evidence drifted")
    document = {
        "journey_ref": f"prospect-journey:{scope.journey.id}",
        "journey_version": journey_version,
        "gates": [
            {
                "gate_code": gate.gate_code,
                "critical": gate.critical,
                "outcome": gate.outcome,
                "evidence_refs": list(gate.evidence_refs),
                "contrary_evidence_refs": list(gate.contrary_evidence_refs),
                "reason_codes": list(gate.reason_codes),
                "rule_version": gate.rule_version,
                "input_hash": gate.input_hash,
            }
            for gate in scope.gates
        ],
        "evidence": [
            {
                "evidence_ref": item.evidence_ref,
                "content_hash": item.content_hash,
                "predicate": item.predicate,
                "epistemic_type": item.epistemic_type,
                "subject_entity_ref": item.subject_entity_ref,
                "valid_until": item.valid_until.isoformat() if item.valid_until else None,
            }
            for item in (evidence_by_ref[ref] for ref in used_refs)
        ],
    }
    return canonical_live_page_content_hash(document)


def _content_application_hash(
    *,
    artifact: AgentArtifact,
    application: ArtifactApplication,
) -> str:
    return canonical_live_page_content_hash(
        {
            "artifact_ref": f"agent-artifact:{artifact.id}",
            "artifact_content_hash": artifact.content_hash,
            "application_ref": f"artifact-application:{application.id}",
            "application_type": application.application_type,
            "target_entity_type": application.target_entity_type,
            "target_entity_id": str(application.target_entity_id),
            "target_version": application.target_version,
            "application_service_version": application.application_service_version,
            "policy_version": application.policy_version,
        }
    )


def _assert_content_plan(
    scope: _LockedScope,
    *,
    account: _AccountTruth,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
) -> LandingSemanticProposalV1 | None:
    if content_plan is None:
        return None
    proposal = content_plan.proposal
    artifact_hash = canonical_live_page_content_hash(proposal)
    expected_journey_ref = f"prospect-journey:{scope.journey.id}"
    expected_product_ref = f"product-snapshot:{scope.product_snapshot.id}"
    expected_assessment_ref = f"product-promotion-assessment:{scope.assessment.id}"
    expected_qualification_ref = (
        f"journey-qualification:{scope.journey.id}:v{proposal.journey_version}"
    )
    journey_version_matches = scope.journey.version == proposal.journey_version or (
        scope.journey.version == proposal.journey_version + 1
        and scope.journey.personalized_page_version_id is not None
    )
    if (
        content_plan.artifact_content_hash != artifact_hash
        or not isinstance(content_plan.application_content_hash, str)
        or len(content_plan.application_content_hash) != 64
        or proposal.journey_ref != expected_journey_ref
        or not journey_version_matches
        or proposal.qualification_snapshot_ref != expected_qualification_ref
        or proposal.product_snapshot_ref != expected_product_ref
        or proposal.promotion_assessment_ref != expected_assessment_ref
        or proposal.selected_claim_refs != approved_claim_refs
        or proposal.product_snapshot_hash
        != scope.product_snapshot.content_hash.removeprefix("sha256:")
        or proposal.promotion_assessment_hash
        != scope.assessment.content_hash.removeprefix("sha256:")
        or proposal.account_evidence_refs != account.gate_evidence_refs
        or proposal.page_publish_count != 0
        or proposal.provider_send_count != 0
        or proposal.customer_side_effect_count != 0
        or proposal.external_side_effect_count != 0
    ):
        _fail(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            "ContentSpecialist proposal crossed its Journey or ProductTruth fence",
        )

    artifact_id = _content_ref_uuid(content_plan.artifact_ref, prefix="agent-artifact")
    application_id = _content_ref_uuid(
        content_plan.application_ref,
        prefix="artifact-application",
    )
    try:
        artifact = (
            AgentArtifact.objects.select_for_update()
            .select_related("team_run", "work_item")
            .get(
                id=artifact_id,
                organization_id=scope.journey.organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id=None,
            )
        )
        application = ArtifactApplication.objects.select_for_update().get(
            id=application_id,
            organization_id=scope.journey.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            artifact=artifact,
        )
    except (AgentArtifact.DoesNotExist, ArtifactApplication.DoesNotExist) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            "ContentSpecialist Artifact/Application is unavailable",
        ) from exc

    content_run = artifact.team_run
    content_work_item = artifact.work_item
    raw_input = content_run.usage.get("run_input")
    raw_projection = content_run.usage.get(LIVE_PAGE_CONTENT_INPUT_USAGE_KEY)
    try:
        run_input = LivePageContentRunInputV1.model_validate(raw_input)
        if not isinstance(raw_projection, Mapping):
            raise TypeError("content input ledger is absent")
        research_input = ContentResearchInputV1.model_validate(raw_projection["input"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            "ContentSpecialist input ledger is invalid",
        ) from exc

    expected_sources = [
        proposal.journey_ref,
        proposal.qualification_snapshot_ref,
        proposal.product_snapshot_ref,
        proposal.promotion_assessment_ref,
    ]
    expected_artifact_evidence = list(
        dict.fromkeys((*proposal.account_evidence_refs, *proposal.selected_claim_evidence_refs))
    )
    expected_run_values = (
        (run_input.organization_id, f"organization:{scope.journey.organization_id}"),
        (run_input.team_id, f"company-growth-team:{scope.team.id}"),
        (run_input.runtime_binding_id, f"runtime-binding:{scope.binding.id}"),
        (run_input.team_run_id, proposal.lineage.team_run_id),
        (run_input.work_item_ref, proposal.lineage.work_item_ref),
        (run_input.mandate_ref, proposal.lineage.mandate_ref),
        (run_input.mandate_ref, f"growth-mandate:{scope.mandate.id}:v{scope.mandate.version}"),
        (run_input.mandate_content_hash, proposal.lineage.mandate_content_hash),
        (run_input.mandate_content_hash, mandate_content_hash(scope.mandate)),
        (run_input.journey_ref, proposal.journey_ref),
        (run_input.journey_content_hash, proposal.journey_content_hash),
        (
            run_input.journey_content_hash,
            _journey_content_hash_at_version(
                scope.journey,
                version=proposal.journey_version,
            ),
        ),
        (run_input.qualification_snapshot_ref, proposal.qualification_snapshot_ref),
        (run_input.qualification_snapshot_hash, proposal.qualification_snapshot_hash),
        (
            run_input.qualification_snapshot_hash,
            _qualification_snapshot_hash(
                scope,
                journey_version=proposal.journey_version,
            ),
        ),
        (run_input.catalog_product_ref, proposal.catalog_product_ref),
        (
            run_input.catalog_product_ref,
            f"catalog-product:{scope.product_snapshot.catalog_product_id}",
        ),
        (run_input.product_snapshot_ref, proposal.product_snapshot_ref),
        (run_input.product_snapshot_hash, proposal.product_snapshot_hash),
        (run_input.promotion_assessment_ref, proposal.promotion_assessment_ref),
        (run_input.promotion_assessment_hash, proposal.promotion_assessment_hash),
    )
    if (
        content_run.usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA
        or any(actual != expected for actual, expected in expected_run_values)
        or run_input.activation_epoch != scope.binding.activation_epoch
        or run_input.binding_generation != scope.binding.generation
        or run_input.journey_version != proposal.journey_version
        or run_input.prompt_bundle_version != proposal.lineage.prompt_bundle_version
        or run_input.model_bundle_version != proposal.lineage.model_bundle_version
        or run_input.toolset_version != proposal.lineage.toolset_version
        or run_input.policy_bundle_version != proposal.lineage.policy_bundle_version
        or content_run.id != _content_ref_uuid(proposal.lineage.team_run_id, prefix="team-run")
        or content_run.runtime_binding_id != scope.binding.id
        or content_run.mandate_id != scope.mandate.id
        or content_run.mandate_version != scope.mandate.version
        or content_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or content_run.correlation_id != scope.binding.correlation_id
        or content_work_item.id
        != _content_ref_uuid(proposal.lineage.work_item_ref, prefix="team-work-item")
        or content_work_item.team_run_id != content_run.id
        or content_work_item.assigned_role != AgentRole.CONTENT_SPECIALIST
        or content_work_item.status != TeamWorkItemStatus.SUCCEEDED
        or artifact.producer_role != AgentRole.CONTENT_SPECIALIST
        or artifact.artifact_type != LIVE_PAGE_CONTENT_ARTIFACT_TYPE
        or artifact.schema_version != LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA
        or artifact.structured_payload != proposal.model_dump(mode="json")
        or artifact.source_refs != expected_sources
        or artifact.evidence_refs != expected_artifact_evidence
        or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
        or artifact.model_snapshot != run_input.model_bundle_version
        or artifact.prompt_version != run_input.prompt_bundle_version
        or artifact.toolset_version != run_input.toolset_version
        or artifact.policy_version != run_input.policy_bundle_version
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.content_hash != artifact_hash
        or content_plan.artifact_content_hash != artifact.content_hash
        or application.application_type != LIVE_PAGE_CONTENT_APPLICATION_TYPE
        or application.target_entity_type != "ProspectJourney"
        or application.target_entity_id != scope.journey.id
        or application.target_version != proposal.journey_version
        or application.application_service_version != LIVE_PAGE_CONTENT_APPLICATION_SERVICE
        or application.policy_version != LIVE_PAGE_CONTENT_APPLICATION_POLICY
        or content_plan.application_content_hash
        != _content_application_hash(artifact=artifact, application=application)
        or raw_projection.get("content_hash") != canonical_live_page_content_hash(research_input)
        or proposal.content_research_input_hash != canonical_live_page_content_hash(research_input)
        or research_input.lineage != proposal.lineage
    ):
        _fail(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            "ContentSpecialist durable Artifact/Application closure drifted",
        )

    claims = _approved_claims(scope.product_snapshot)
    expected_hashes: list[str] = []
    expected_evidence: list[str] = []
    for claim_ref in approved_claim_refs:
        claim = claims.get(claim_ref)
        if claim is None:
            _fail("LIVE_PAGE_CONTENT_PLAN_DRIFT", "proposal selected an unavailable Claim")
        evidence_refs = tuple(str(value) for value in claim["evidence_ids"])
        expected_hashes.append(
            canonical_live_page_content_hash(
                {
                    "claim_ref": claim_ref,
                    "text": str(claim["text"]).strip(),
                    "evidence_refs": evidence_refs,
                }
            )
        )
        expected_evidence.extend(evidence_refs)
    if proposal.selected_claim_content_hashes != tuple(
        expected_hashes
    ) or proposal.selected_claim_evidence_refs != tuple(dict.fromkeys(expected_evidence)):
        _fail(
            "LIVE_PAGE_CONTENT_PLAN_DRIFT",
            "ContentSpecialist Claim projection no longer matches ProductTruth",
        )
    return proposal


def _deterministic_modules(
    scope: _LockedScope,
    *,
    account: _AccountTruth,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None = None,
) -> tuple[PageModule, ...]:
    claims = _approved_claims(scope.product_snapshot)
    if any(ref not in claims for ref in approved_claim_refs):
        _fail("LIVE_PAGE_CLAIM_INVALID", "page references a non-OUTBOUND Catalog Claim")
    product_evidence = {
        str(item["evidence_id"])
        for item in scope.product_snapshot.evidence_refs
        if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
    }
    claim_evidence = {
        str(value) for ref in approved_claim_refs for value in claims[ref]["evidence_ids"]
    }
    if not claim_evidence or not claim_evidence.issubset(product_evidence):
        _fail(
            "LIVE_PAGE_CLAIM_EVIDENCE_INVALID",
            "selected OUTBOUND Claim evidence is outside the frozen ProductSnapshot",
        )
    # Catalog owns product truth and only accepts refs from the frozen product
    # snapshot.  Account/gate evidence remains bound into ``_request_document``
    # below, but must not cross the Catalog page-module evidence namespace.
    evidence_refs = tuple(sorted(claim_evidence))
    if not 1 <= len(evidence_refs) <= 16:
        _fail(
            "LIVE_PAGE_EVIDENCE_INVALID",
            "deterministic page evidence must fit the controlled module contract",
        )
    proposal = _assert_content_plan(
        scope,
        account=account,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
    )
    claim_text = " ".join(str(claims[ref]["text"]).strip() for ref in approved_claim_refs)
    if proposal is None or proposal.page_emphasis is PageEmphasisV1.APPLICATION_FIT:
        heading = "产品适配与证据"
        assessment = (
            f"面向{account.legal_name}的产品适配仅作初步评估，具体适配需基于图纸与工况验证。"
        )
    elif proposal.page_emphasis is PageEmphasisV1.DFM_REVIEW:
        heading = "制造可行性评审"
        assessment = (
            f"面向{account.legal_name}的制造可行性评估仅作为评审起点，"
            "材料、图纸、公差与工况仍需逐项确认。"
        )
    else:
        heading = "产品证据与适配边界"
        assessment = (
            f"以上产品表述均来自已批准商品 Claim；面向{account.legal_name}的适配结论"
            "仍需基于图纸与工况验证。"
        )
    unknown_boundary = " 页面未确认的技术与商务条件不会被视为事实。" if proposal is not None else ""
    body = f"{scope.product_snapshot.product_name}：{claim_text} {assessment}{unknown_boundary}"
    try:
        modules = (
            PageModule(
                module_key=LIVE_PAGE_MODULE_KEYS[0],
                heading=heading,
                body=body,
                evidence_refs=evidence_refs,
            ),
        )
    except (TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_CONTENT_INVALID",
            "frozen truth cannot be rendered into the controlled page template",
        ) from exc
    if tuple(item.module_key for item in modules) != LIVE_PAGE_MODULE_KEYS:
        _fail("LIVE_PAGE_CONTENT_INVALID", "page module structure is not allowed")
    audit = _audit_content(
        product_snapshot=scope.product_snapshot,
        approved_claim_refs=approved_claim_refs,
        page_modules=modules,
        message_subject="",
        message_body="",
    )
    if not audit.content_audit_passed or audit.contains_restricted_commitment:
        _fail(
            "LIVE_PAGE_CONTENT_AUDIT_FAILED",
            "deterministic page content failed Claim/commitment audit",
        )
    return modules


def _request_document(
    scope: _LockedScope,
    *,
    account: _AccountTruth,
    provider_binding_version: str,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
) -> dict[str, Any]:
    return {
        "schema_version": "live-catalog-page-only.v1",
        "organization_id": str(scope.journey.organization_id),
        "runtime_binding_id": str(scope.binding.id),
        "activation_epoch": scope.binding.activation_epoch,
        "binding_generation": scope.binding.generation,
        "binding_desired_state": scope.binding.desired_state,
        "binding_observed_state": scope.binding.observed_state,
        "mandate_id": str(scope.mandate.id),
        "mandate_version": scope.mandate.version,
        "mandate_status": scope.mandate.status,
        "campaign_id": str(scope.campaign.id),
        "campaign_status": scope.campaign.status,
        "parent_id": str(scope.parent.id),
        "parent_status": scope.parent.status,
        "hypothesis_id": str(scope.hypothesis.id),
        "hypothesis_status": scope.hypothesis.status,
        "hypothesis_content_hash": scope.hypothesis.content_hash,
        "journey_id": str(scope.journey.id),
        "journey_status": scope.journey.status,
        "journey_account_key": scope.journey.normalized_account_key,
        "journey_legal_entity_key": scope.journey.legal_entity_key,
        "account_profile_hash": canonical_sha256(scope.journey.account_profile),
        "account_legal_name": account.legal_name,
        "account_region": account.region,
        "account_label": account.account_label,
        "account_website": account.website,
        "account_evidence": [
            {
                "evidence_ref": item.evidence_ref,
                "content_hash": item.content_hash,
                "legal_basis": item.legal_basis,
                "source_type": item.source_type,
                "canonical_url": item.canonical_url,
                "subject_entity_ref": item.subject_entity_ref,
                "epistemic_type": item.epistemic_type,
                "valid_until": item.valid_until,
            }
            for item in scope.evidence
        ],
        "account_gates": [
            {
                "gate_code": item.gate_code,
                "outcome": item.outcome,
                "critical": item.critical,
                "input_hash": item.input_hash,
                "rule_version": item.rule_version,
                "evidence_refs": item.evidence_refs,
            }
            for item in scope.gates
        ],
        "product_snapshot_id": str(scope.product_snapshot.id),
        "catalog_product_id": str(scope.product_snapshot.catalog_product_id),
        "catalog_snapshot_id": str(scope.product_snapshot.catalog_snapshot_id),
        "catalog_snapshot_version": scope.product_snapshot.catalog_snapshot_version,
        "product_content_hash": scope.product_snapshot.content_hash,
        "catalog_content_hash": scope.product_snapshot.catalog_content_hash,
        "assessment_id": str(scope.assessment.id),
        "assessment_hash": scope.assessment.content_hash,
        "provider_binding_version": provider_binding_version,
        "controlled_preview_origin": controlled_preview_origin,
        "template_version": template_version,
        "approved_claim_refs": list(approved_claim_refs),
        "page_modules": [item.model_dump(mode="json") for item in page_modules],
        "content_plan": (
            None
            if content_plan is None
            else {
                "artifact_ref": content_plan.artifact_ref,
                "artifact_content_hash": content_plan.artifact_content_hash,
                "application_ref": content_plan.application_ref,
                "application_content_hash": content_plan.application_content_hash,
                "proposal": content_plan.proposal.model_dump(mode="json"),
            }
        ),
        "expires_at": expires_at,
        "logical_operation_id": str(logical_operation_id),
        "action_version": action_version,
        "idempotency_key": idempotency_key,
    }


def _page_request(
    scope: _LockedScope,
    *,
    account: _AccountTruth,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
) -> PageCreateRequest:
    return PageCreateRequest(
        execution_mode=ProviderExecutionMode.LIVE,
        scenario_id=None,
        organization_id=str(scope.journey.organization_id),
        journey_id=str(scope.journey.id),
        campaign_id=str(scope.campaign.id),
        product_snapshot_id=str(scope.product_snapshot.id),
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        modules=page_modules,
        logical_operation_id=str(logical_operation_id),
        action_version=action_version,
        idempotency_key=f"{idempotency_key}.catalog-page",
        recipient_name=account.legal_name,
        recipient_label=account.account_label,
        language="zh-CN",
        cta_intent=(
            None if content_plan is None else PageCtaIntent(content_plan.proposal.cta_intent.value)
        ),
        expires_at=expires_at,
    )


def _current_document(
    scope: _LockedScope,
    *,
    provider_binding_version: str,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
    now: datetime,
) -> tuple[_AccountTruth, tuple[PageModule, ...], dict[str, Any]]:
    _assert_live_scope(scope)
    _assert_business_scope(scope, now=now)
    _assert_product_truth(scope)
    account = _assert_account_truth(scope, now=now)
    modules = _deterministic_modules(
        scope,
        account=account,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
    )
    document = _request_document(
        scope,
        account=account,
        provider_binding_version=provider_binding_version,
        controlled_preview_origin=controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        page_modules=modules,
        content_plan=content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )
    return account, modules, document


def _operation_id(journey_id: UUID) -> str:
    return f"live-page:{journey_id}"


def live_page_provider_attempt_count_v1(error_code: str) -> int | None:
    """Read the pre-I/O attempt counter from the durable page-operation row."""

    if not isinstance(error_code, str):
        return None
    match = _PAGE_PROVIDER_ATTEMPT_CODE.match(error_code)
    return None if match is None else int(match.group("count"))


def _provider_attempt_error_code(
    *,
    attempt_count: int,
    operation: str,
    outcome_code: str | None = None,
) -> str:
    if attempt_count not in {1, 2, 3, 4} or operation not in {
        "CREATE",
        "PUBLISH",
        "VALIDATE",
        "DISABLE",
    }:
        _fail("LIVE_PAGE_PROVIDER_BUDGET_INVALID", "page Provider attempt is invalid")
    if outcome_code is None:
        return f"PAGE_IO_{attempt_count}_{operation}"
    return f"PAGE_IO_{attempt_count}:{outcome_code}"[:120]


def _reconciled_disable_error_code(previous_error_code: str) -> str:
    """Retain the original I/O budget while recording a recovery disable.

    A colon marks a post-call outcome and therefore an exact prior count.  An
    underscore marker was committed before its delegate call, so the recovery
    total remains a conservative upper bound even after disable succeeds.
    """

    previous_count = live_page_provider_attempt_count_v1(previous_error_code)
    if previous_count is None:
        return _provider_attempt_error_code(
            attempt_count=4,
            operation="DISABLE",
        )
    reconciled_count = min(previous_count + 1, 4)
    if previous_count == 4 or re.match(r"^PAGE_IO_[1-4]:", previous_error_code) is None:
        return _provider_attempt_error_code(
            attempt_count=reconciled_count,
            operation="DISABLE",
        )
    return _provider_attempt_error_code(
        attempt_count=reconciled_count,
        operation="DISABLE",
        outcome_code="LIVE_PAGE_ORPHAN_DISABLED",
    )


@transaction.atomic
def _record_provider_attempt(
    *,
    organization_id: UUID,
    idempotency_key: str,
    claimed: _ClaimedPageOperation,
    attempt_count: int,
    operation: str,
) -> None:
    """Linearize every Catalog call before I/O without holding the DB lock."""

    now = timezone.now()
    records = IdempotencyRecord.objects.select_for_update().filter(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        operation_type=LIVE_PAGE_OPERATION,
        request_hash=claimed.request_hash,
        started_at=claimed.claim_started_at,
    )
    values: dict[str, object] = {
        "error_code": _provider_attempt_error_code(
            attempt_count=attempt_count,
            operation=operation,
        ),
        "updated_at": now,
    }
    if operation == "DISABLE":
        # A lease reconciler may have conservatively marked a still-running
        # synchronous create UNKNOWN.  The exact original claim may resume
        # solely to compensate it; UNKNOWN remains non-reclaimable for create.
        records = records.filter(
            status__in=[IdempotencyStatus.IN_PROGRESS, IdempotencyStatus.UNKNOWN]
        )
        values.update(
            status=IdempotencyStatus.IN_PROGRESS,
            completed_at=None,
            expires_at=now + LIVE_PAGE_LEASE,
        )
    else:
        records = records.filter(status=IdempotencyStatus.IN_PROGRESS)
    updated = records.update(**values)
    if updated != 1:
        _fail(
            "LIVE_PAGE_IDEMPOTENCY_DRIFT",
            "page Provider attempt could not be recorded before I/O",
        )


def _record_query(
    *,
    idempotency_key: str,
    logical_operation_id: str,
    action_version: int,
) -> Q:
    return Q(idempotency_key=idempotency_key) | Q(
        logical_operation_id=logical_operation_id,
        action_version=action_version,
    )


def _validate_page_row(
    scope: _LockedScope,
    *,
    page: PersonalizedPageVersion,
    provider_binding_version: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    expires_at: datetime,
    now: datetime,
) -> LivePageMaterializationResult:
    if (
        page.organization_id != scope.journey.organization_id
        or page.execution_mode != ExecutionMode.LIVE
        or page.simulation
        or page.scenario_id is not None
        or page.correlation_id != scope.binding.correlation_id
        or page.journey_id != scope.journey.id
        or page.campaign_id != scope.campaign.id
        or page.product_snapshot_id != scope.product_snapshot.id
        or page.provider_binding_version != provider_binding_version
        or page.template_version != template_version
        or tuple(page.approved_claim_refs) != approved_claim_refs
        or page.status != PageStatus.READY
        or page.public_access
        or page.ready_at is None
        or page.expires_at != expires_at
        or page.expires_at <= now
        or scope.journey.personalized_page_version_id != page.id
        or scope.journey.status != JourneyStatus.ELIGIBLE
        or scope.journey.delivery_readiness != DeliveryReadiness.NOT_READY
        or page.token_digest
        != canonical_sha256(
            {
                "provider_page_version_ref": page.provider_page_version_ref,
                "content_ref": page.content_ref,
            }
        )
    ):
        _fail("LIVE_PAGE_REPLAY_DRIFT", "persisted LIVE page lineage drifted")
    parsed = urlparse(page.content_ref)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or _CONTROLLED_PREVIEW_REF.fullmatch(parsed.path) is None
    ):
        _fail("LIVE_PAGE_REPLAY_DRIFT", "persisted controlled preview URL drifted")
    return LivePageMaterializationResult(
        journey_id=scope.journey.id,
        journey_status=scope.journey.status,
        delivery_readiness=scope.journey.delivery_readiness,
        page_version_id=page.id,
        provider_page_version_ref=page.provider_page_version_ref,
        content_ref=page.content_ref,
        content_hash=page.content_hash,
        expires_at=page.expires_at,
        created=False,
    )


def _replay_result(
    scope: _LockedScope,
    *,
    record: IdempotencyRecord,
    provider_binding_version: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    expires_at: datetime,
    now: datetime,
) -> LivePageMaterializationResult:
    if record.target_entity_id is None:
        _fail("LIVE_PAGE_REPLAY_DRIFT", "successful operation has no page target")
    try:
        page = PersonalizedPageVersion.objects.select_for_update().get(
            id=record.target_entity_id,
            organization_id=scope.journey.organization_id,
            journey_id=scope.journey.id,
        )
    except PersonalizedPageVersion.DoesNotExist as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_REPLAY_DRIFT",
            "successful operation page is missing",
        ) from exc
    return _validate_page_row(
        scope,
        page=page,
        provider_binding_version=provider_binding_version,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        expires_at=expires_at,
        now=now,
    )


@transaction.atomic
def _claim_operation(
    *,
    organization_id: UUID,
    journey_id: UUID,
    provider_binding_version: str,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
) -> _ClaimedPageOperation:
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    now = timezone.now()
    local_page_version = (
        PersonalizedPageVersion.objects.filter(journey=scope.journey).aggregate(
            value=Max("version")
        )["value"]
        or 0
    ) + 1
    account, modules, document = _current_document(
        scope,
        provider_binding_version=provider_binding_version,
        controlled_preview_origin=controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
        now=now,
    )
    request_hash = canonical_sha256(document)
    operation = _operation_id(journey_id)
    records = list(
        IdempotencyRecord.objects.select_for_update()
        .filter(organization_id=organization_id)
        .filter(
            _record_query(
                idempotency_key=idempotency_key,
                logical_operation_id=operation,
                action_version=action_version,
            )
        )
    )
    if len(records) > 1:
        _fail("LIVE_PAGE_IDEMPOTENCY_CONFLICT", "operation and key map to different records")
    record = records[0] if records else None
    if record is not None:
        if (
            record.idempotency_key != idempotency_key
            or record.logical_operation_id != operation
            or record.action_version != action_version
            or record.operation_type != LIVE_PAGE_OPERATION
            or record.target_entity_type != "PersonalizedPageVersion"
            or record.request_hash != request_hash
            or record.execution_mode != ExecutionMode.LIVE
            or record.simulation
            or record.scenario_id is not None
        ):
            _fail(
                "LIVE_PAGE_IDEMPOTENCY_CONFLICT",
                "idempotency key or logical operation belongs to different input",
            )
        if record.status == IdempotencyStatus.SUCCEEDED:
            replay = _replay_result(
                scope,
                record=record,
                provider_binding_version=provider_binding_version,
                template_version=template_version,
                approved_claim_refs=approved_claim_refs,
                expires_at=expires_at,
                now=now,
            )
            return _ClaimedPageOperation(
                request=_page_request(
                    scope,
                    account=account,
                    template_version=template_version,
                    approved_claim_refs=approved_claim_refs,
                    page_modules=modules,
                    content_plan=content_plan,
                    logical_operation_id=logical_operation_id,
                    action_version=action_version,
                    idempotency_key=idempotency_key,
                    expires_at=expires_at,
                ),
                request_hash=request_hash,
                claim_started_at=record.started_at,
                provider_binding_version=provider_binding_version,
                controlled_preview_origin=controlled_preview_origin,
                local_page_version=local_page_version,
                replay=replay,
            )
        if record.status == IdempotencyStatus.FAILED:
            _fail(
                "LIVE_PAGE_PREVIOUS_ATTEMPT_FAILED",
                "failed operation was cleaned up; use a new action_version and key",
            )
        if record.status == IdempotencyStatus.UNKNOWN:
            _fail(
                "LIVE_PAGE_RECOVERY_REQUIRED",
                "unknown Provider outcome must be reconciled before another create",
            )
        if record.status == IdempotencyStatus.IN_PROGRESS and (
            record.expires_at is None or record.expires_at > now
        ):
            _fail("LIVE_PAGE_IN_PROGRESS", "page materialization is already in progress")
        if record.status != IdempotencyStatus.IN_PROGRESS:
            _fail("LIVE_PAGE_IDEMPOTENCY_CONFLICT", "operation cannot be reclaimed")
        if (
            record.target_entity_id is not None
            or record.result_ref.startswith(_UPSTREAM_REF_PREFIX)
            or live_page_provider_attempt_count_v1(record.error_code) is not None
        ):
            _fail(
                "LIVE_PAGE_RECOVERY_REQUIRED",
                "begun Provider I/O must be reconciled before another create",
            )
        IdempotencyRecord.objects.filter(id=record.id).update(
            status=IdempotencyStatus.IN_PROGRESS,
            error_code="",
            started_at=now,
            completed_at=None,
            expires_at=now + LIVE_PAGE_LEASE,
            updated_at=now,
        )
    else:
        competing = (
            IdempotencyRecord.objects.select_for_update()
            .filter(
                organization_id=organization_id,
                operation_type=LIVE_PAGE_OPERATION,
                logical_operation_id=operation,
            )
            .filter(
                Q(status=IdempotencyStatus.UNKNOWN)
                | Q(status=IdempotencyStatus.IN_PROGRESS, expires_at__gt=now)
                | Q(status=IdempotencyStatus.IN_PROGRESS, expires_at__isnull=True)
                | Q(
                    status=IdempotencyStatus.IN_PROGRESS,
                    error_code__startswith="PAGE_IO_",
                )
                | Q(
                    status=IdempotencyStatus.IN_PROGRESS,
                    target_entity_id__isnull=False,
                )
                | Q(
                    status=IdempotencyStatus.IN_PROGRESS,
                    result_ref__startswith=_UPSTREAM_REF_PREFIX,
                )
            )
        )
        if competing.exists():
            _fail(
                "LIVE_PAGE_RECOVERY_REQUIRED",
                "another page operation has an active or unknown upstream outcome",
            )
        if PersonalizedPageVersion.objects.filter(
            journey=scope.journey,
            status__in=[
                PageStatus.GENERATED,
                PageStatus.VALIDATING,
                PageStatus.READY,
                PageStatus.BLOCKED,
            ],
        ).exists():
            _fail("LIVE_PAGE_EXISTING_PAGE_CONFLICT", "Journey already owns an active page")
        try:
            with transaction.atomic():
                IdempotencyRecord.objects.create(
                    organization_id=organization_id,
                    execution_mode=ExecutionMode.LIVE,
                    correlation_id=scope.binding.correlation_id,
                    simulation=False,
                    scenario_id=None,
                    logical_operation_id=operation,
                    action_version=action_version,
                    idempotency_key=idempotency_key,
                    operation_type=LIVE_PAGE_OPERATION,
                    target_entity_type="PersonalizedPageVersion",
                    request_hash=request_hash,
                    status=IdempotencyStatus.IN_PROGRESS,
                    started_at=now,
                    expires_at=now + LIVE_PAGE_LEASE,
                )
        except IntegrityError as exc:
            raise LivePageMaterializationError(
                "LIVE_PAGE_IN_PROGRESS",
                "a concurrent page materialization claimed this operation",
            ) from exc
    return _ClaimedPageOperation(
        request=_page_request(
            scope,
            account=account,
            template_version=template_version,
            approved_claim_refs=approved_claim_refs,
            page_modules=modules,
            content_plan=content_plan,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=idempotency_key,
            expires_at=expires_at,
        ),
        request_hash=request_hash,
        claim_started_at=now,
        provider_binding_version=provider_binding_version,
        controlled_preview_origin=controlled_preview_origin,
        local_page_version=local_page_version,
        replay=None,
    )


def _assert_claim_current(
    *,
    organization_id: UUID,
    journey_id: UUID,
    claimed: _ClaimedPageOperation,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
) -> _LockedScope:
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    now = timezone.now()
    if scope.journey.personalized_page_version_id is not None:
        _fail(
            "LIVE_PAGE_EXISTING_PAGE_CONFLICT",
            "Journey acquired a page while materialization was in progress",
        )
    _account, _modules, document = _current_document(
        scope,
        provider_binding_version=claimed.provider_binding_version,
        controlled_preview_origin=claimed.controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
        now=now,
    )
    if canonical_sha256(document) != claimed.request_hash:
        _fail("LIVE_PAGE_INPUT_DRIFT", "Journey, product, account, or Claim input drifted")
    try:
        record = IdempotencyRecord.objects.select_for_update().get(
            organization_id=organization_id,
            idempotency_key=idempotency_key,
            logical_operation_id=_operation_id(journey_id),
            action_version=action_version,
            operation_type=LIVE_PAGE_OPERATION,
        )
    except IdempotencyRecord.DoesNotExist as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_IDEMPOTENCY_DRIFT",
            "page materialization claim disappeared",
        ) from exc
    if (
        record.request_hash != claimed.request_hash
        or record.started_at != claimed.claim_started_at
        or record.status != IdempotencyStatus.IN_PROGRESS
    ):
        _fail("LIVE_PAGE_IDEMPOTENCY_DRIFT", "page materialization claim changed")
    return scope


@transaction.atomic
def _fence_and_record_provider_attempt(
    *,
    organization_id: UUID,
    journey_id: UUID,
    claimed: _ClaimedPageOperation,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
    attempt_count: int,
    operation: str,
) -> None:
    """Make the fresh mutable-authority fence and I/O claim one transaction."""

    _assert_claim_current(
        organization_id=organization_id,
        journey_id=journey_id,
        claimed=claimed,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )
    _record_provider_attempt(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        claimed=claimed,
        attempt_count=attempt_count,
        operation=operation,
    )


@transaction.atomic
def _record_created_page(
    *,
    organization_id: UUID,
    journey_id: UUID,
    claimed: _ClaimedPageOperation,
    template_version: str,
    idempotency_key: str,
    created,
) -> None:
    # Persist the Provider target before rechecking mutable business authority.
    # The create call already passed the atomic pre-I/O fence.  If pause/stop
    # wins immediately after that call, retaining this target is what makes a
    # failed compensation disable recoverable instead of creating an orphan
    # that no durable ledger can identify.
    now = timezone.now()
    provider_id = claimed.provider_binding_version.split("@", 1)[0]
    if (
        created.provider_id != provider_id
        or created.journey_id != str(journey_id)
        or created.template_version != template_version
        or created.status is not ProviderPageStatus.GENERATED
        or created.public_access
        or created.simulation
        or created.created_at > now + LIVE_PAGE_CLOCK_SKEW
        or _CONTROLLED_PREVIEW_REF.fullmatch(created.controlled_preview_ref) is None
    ):
        _fail("LIVE_PAGE_RESULT_DRIFT", "Catalog page create result drifted")
    try:
        upstream_id = UUID(created.page_version_id)
    except (TypeError, ValueError) as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_RESULT_DRIFT",
            "Catalog page version id is not canonical UUID",
        ) from exc
    updated = IdempotencyRecord.objects.filter(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        operation_type=LIVE_PAGE_OPERATION,
        request_hash=claimed.request_hash,
        started_at=claimed.claim_started_at,
        status__in=[IdempotencyStatus.IN_PROGRESS, IdempotencyStatus.UNKNOWN],
    ).update(
        status=IdempotencyStatus.IN_PROGRESS,
        target_entity_id=upstream_id,
        result_ref=f"{_UPSTREAM_REF_PREFIX}{upstream_id}",
        completed_at=None,
        expires_at=now + LIVE_PAGE_LEASE,
        updated_at=now,
    )
    if updated != 1:
        _fail("LIVE_PAGE_IDEMPOTENCY_DRIFT", "upstream page could not be recorded")


def _validate_published(created, published, *, claimed: _ClaimedPageOperation) -> None:
    provider_id = claimed.provider_binding_version.split("@", 1)[0]
    now = timezone.now()
    if (
        published.provider_id != provider_id
        or published.page_version_id != created.page_version_id
        or published.status is not ProviderPageStatus.VALIDATING
        or published.public_access
        or published.simulation
        or published.content_hash != created.content_hash
        or published.controlled_preview_ref != created.controlled_preview_ref
        or published.published_at < created.created_at
        or published.published_at > now + LIVE_PAGE_CLOCK_SKEW
    ):
        _fail("LIVE_PAGE_RESULT_DRIFT", "Catalog page publish result drifted")


def _validate_ready(created, published, validated, *, claimed: _ClaimedPageOperation) -> None:
    provider_id = claimed.provider_binding_version.split("@", 1)[0]
    validation_ref = getattr(validated, "controlled_preview_ref", published.controlled_preview_ref)
    now = timezone.now()
    if (
        validated.provider_id != provider_id
        or validated.page_version_id != created.page_version_id
        or validated.status is not ProviderPageStatus.READY
        or not validated.reachable
        or validated.public_access
        or bool(getattr(validated, "simulation", False))
        or validated.content_hash != created.content_hash
        or validation_ref != created.controlled_preview_ref
        or validated.validated_at < published.published_at
        or validated.validated_at > now + LIVE_PAGE_CLOCK_SKEW
    ):
        _fail("LIVE_PAGE_RESULT_DRIFT", "Catalog page validation result drifted")


def _controlled_preview_url(origin: str, ref: str) -> str:
    if _CONTROLLED_PREVIEW_REF.fullmatch(ref) is None:
        _fail("LIVE_PAGE_RESULT_DRIFT", "Provider returned an invalid controlled preview ref")
    return f"{origin}{ref}"


@transaction.atomic
def _commit_operation(
    *,
    organization_id: UUID,
    journey_id: UUID,
    claimed: _ClaimedPageOperation,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    content_plan: LivePageContentPlanBinding | None,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    expires_at: datetime,
    created,
    published,
    validated,
    request_id: str,
) -> LivePageMaterializationResult:
    scope = _assert_claim_current(
        organization_id=organization_id,
        journey_id=journey_id,
        claimed=claimed,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        content_plan=content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )
    now = timezone.now()
    _validate_published(created, published, claimed=claimed)
    _validate_ready(created, published, validated, claimed=claimed)
    if expires_at <= now or expires_at <= validated.validated_at:
        _fail("LIVE_PAGE_EXPIRY_INVALID", "Catalog page is already expired")
    if (
        scope.journey.personalized_page_version_id is not None
        or PersonalizedPageVersion.objects.filter(
            journey=scope.journey,
            status__in=[
                PageStatus.GENERATED,
                PageStatus.VALIDATING,
                PageStatus.READY,
                PageStatus.BLOCKED,
            ],
        ).exists()
    ):
        _fail("LIVE_PAGE_EXISTING_PAGE_CONFLICT", "Journey already owns another active page")
    preview_url = _controlled_preview_url(
        claimed.controlled_preview_origin,
        created.controlled_preview_ref,
    )
    page = PersonalizedPageVersion.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=scope.binding.correlation_id,
        simulation=False,
        scenario_id=None,
        journey=scope.journey,
        campaign=scope.campaign,
        product_snapshot=scope.product_snapshot,
        version=claimed.local_page_version,
        provider_binding_version=claimed.provider_binding_version,
        provider_page_version_ref=created.page_version_id,
        template_version=template_version,
        approved_claim_refs=list(approved_claim_refs),
        content_ref=preview_url,
        content_hash=created.content_hash,
        public_access=False,
        token_digest=canonical_sha256(
            {
                "provider_page_version_ref": created.page_version_id,
                "content_ref": preview_url,
            }
        ),
        status=PageStatus.READY,
        ready_at=validated.validated_at,
        expires_at=expires_at,
    )
    before_version = scope.journey.version
    scope.journey.personalized_page_version = page
    scope.journey.delivery_readiness = DeliveryReadiness.NOT_READY
    scope.journey.version += 1
    scope.journey.save(
        update_fields=[
            "personalized_page_version",
            "delivery_readiness",
            "version",
            "updated_at",
        ]
    )
    updated = IdempotencyRecord.objects.filter(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        operation_type=LIVE_PAGE_OPERATION,
        request_hash=claimed.request_hash,
        started_at=claimed.claim_started_at,
        status=IdempotencyStatus.IN_PROGRESS,
    ).update(
        status=IdempotencyStatus.SUCCEEDED,
        target_entity_id=page.id,
        result_ref=f"personalized-page-version:{page.id}",
        error_code="",
        completed_at=now,
        updated_at=now,
    )
    if updated != 1:
        _fail("LIVE_PAGE_IDEMPOTENCY_DRIFT", "page commit lost its idempotency claim")
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.SYSTEM,
        actor_id="live-page-only-materializer",
        action="prospect_journey.live_page_materialized",
        entity_type="PersonalizedPageVersion",
        entity_id=page.id,
        before={},
        after={
            "journey_id": str(scope.journey.id),
            "journey_status": scope.journey.status,
            "delivery_readiness": scope.journey.delivery_readiness,
            "provider_binding_version": claimed.provider_binding_version,
            "provider_page_version_ref": page.provider_page_version_ref,
            "content_hash": page.content_hash,
            "expires_at": page.expires_at.isoformat(),
            "public_access": False,
            "channel_created": False,
            "message_created": False,
            "delivery_created": False,
        },
        request_id=request_id,
    )
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.SYSTEM,
        actor_id="live-page-only-materializer",
        action="prospect_journey.live_page_attached",
        entity_type="ProspectJourney",
        entity_id=scope.journey.id,
        before={
            "status": JourneyStatus.ELIGIBLE,
            "delivery_readiness": DeliveryReadiness.NOT_READY,
            "version": before_version,
            "personalized_page_version_id": None,
        },
        after={
            "status": JourneyStatus.ELIGIBLE,
            "delivery_readiness": DeliveryReadiness.NOT_READY,
            "version": scope.journey.version,
            "personalized_page_version_id": str(page.id),
        },
        request_id=request_id,
    )
    return LivePageMaterializationResult(
        journey_id=scope.journey.id,
        journey_status=scope.journey.status,
        delivery_readiness=scope.journey.delivery_readiness,
        page_version_id=page.id,
        provider_page_version_ref=page.provider_page_version_ref,
        content_ref=page.content_ref,
        content_hash=page.content_hash,
        expires_at=page.expires_at,
        created=True,
    )


@transaction.atomic
def _mark_outcome(
    *,
    organization_id: UUID,
    idempotency_key: str,
    request_hash: str,
    claim_started_at: datetime,
    status: str,
    error_code: str,
    upstream_id: UUID | None,
    upstream_disabled: bool,
) -> None:
    outcome_now = timezone.now()
    values: dict[str, Any] = {
        "status": status,
        "error_code": error_code[:120],
        "completed_at": outcome_now,
        "updated_at": outcome_now,
    }
    if upstream_id is not None:
        values["target_entity_id"] = upstream_id
        prefix = _DISABLED_UPSTREAM_REF_PREFIX if upstream_disabled else _UPSTREAM_REF_PREFIX
        values["result_ref"] = f"{prefix}{upstream_id}"
    IdempotencyRecord.objects.select_for_update().filter(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        operation_type=LIVE_PAGE_OPERATION,
        request_hash=request_hash,
        started_at=claim_started_at,
        status=IdempotencyStatus.IN_PROGRESS,
    ).update(**values)


def _created_page_uuid(created) -> UUID | None:
    if created is None:
        return None
    try:
        return UUID(created.page_version_id)
    except (TypeError, ValueError):
        return None


def _cleanup_failed_page(
    *,
    page_provider: ShowraPageProvider,
    upstream_id: UUID | None,
    reason_code: str,
) -> bool:
    if upstream_id is None:
        return False
    try:
        page_provider.disable(upstream_id.hex, f"MATERIALIZATION_FAILED:{reason_code}"[:500])
    except Exception:
        return False
    return True


def materialize_live_page_only(
    *,
    organization_id: UUID,
    journey_id: UUID,
    page_provider: ShowraPageProvider,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: Sequence[str],
    expires_at: datetime,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    request_id: str = "",
    _content_plan: LivePageContentPlanBinding | None = None,
) -> LivePageMaterializationResult:
    """Materialize one private LIVE Catalog page and nothing else.

    This application-only entry point deterministically builds its sole module;
    it never discovers/registers a channel and never creates MessageVersion,
    PolicyDecisionRecord, DeliveryAttempt, or a send command.  The Journey
    intentionally remains ``ELIGIBLE`` with ``delivery_readiness=NOT_READY``.
    """

    if not isinstance(organization_id, UUID) or not isinstance(journey_id, UUID):
        _fail("LIVE_PAGE_INPUT_INVALID", "organization_id and journey_id must be UUIDs")
    if (
        not isinstance(logical_operation_id, UUID)
        or not isinstance(action_version, int)
        or isinstance(action_version, bool)
        or action_version < 1
    ):
        _fail("LIVE_PAGE_INPUT_INVALID", "logical operation and action version are invalid")
    if not isinstance(request_id, str) or request_id != request_id.strip() or len(request_id) > 64:
        _fail("LIVE_PAGE_INPUT_INVALID", "request_id must be canonical and at most 64 chars")
    canonical_key = _canonical_identifier(idempotency_key, field_name="idempotency_key")
    if len(canonical_key) > 100:
        _fail("LIVE_PAGE_INPUT_INVALID", "idempotency_key must be at most 100 chars")
    canonical_template = _canonical_identifier(template_version, field_name="template_version")
    claims = _canonical_claim_refs(approved_claim_refs)
    origin = _canonical_preview_origin(controlled_preview_origin)
    expiry = _canonical_expiry(expires_at, now=timezone.now())
    _capabilities, provider_binding = _provider_admission(
        page_provider,
        template_version=canonical_template,
    )
    claimed = _claim_operation(
        organization_id=organization_id,
        journey_id=journey_id,
        provider_binding_version=provider_binding,
        controlled_preview_origin=origin,
        template_version=canonical_template,
        approved_claim_refs=claims,
        content_plan=_content_plan,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=canonical_key,
        expires_at=expiry,
    )
    if claimed.replay is not None:
        return claimed.replay
    created = None
    provider_call_count = 0
    try:
        _fence_and_record_provider_attempt(
            organization_id=organization_id,
            journey_id=journey_id,
            idempotency_key=canonical_key,
            claimed=claimed,
            template_version=canonical_template,
            approved_claim_refs=claims,
            content_plan=_content_plan,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            expires_at=expiry,
            attempt_count=1,
            operation="CREATE",
        )
        provider_call_count = 1
        created = page_provider.create(claimed.request)
        _record_created_page(
            organization_id=organization_id,
            journey_id=journey_id,
            claimed=claimed,
            template_version=canonical_template,
            idempotency_key=canonical_key,
            created=created,
        )
        _fence_and_record_provider_attempt(
            organization_id=organization_id,
            journey_id=journey_id,
            idempotency_key=canonical_key,
            claimed=claimed,
            template_version=canonical_template,
            approved_claim_refs=claims,
            content_plan=_content_plan,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            expires_at=expiry,
            attempt_count=2,
            operation="PUBLISH",
        )
        provider_call_count = 2
        published = page_provider.publish(created.page_version_id)
        with transaction.atomic():
            _assert_claim_current(
                organization_id=organization_id,
                journey_id=journey_id,
                claimed=claimed,
                template_version=canonical_template,
                approved_claim_refs=claims,
                content_plan=_content_plan,
                logical_operation_id=logical_operation_id,
                action_version=action_version,
                idempotency_key=canonical_key,
                expires_at=expiry,
            )
            _validate_published(created, published, claimed=claimed)
        _fence_and_record_provider_attempt(
            organization_id=organization_id,
            journey_id=journey_id,
            idempotency_key=canonical_key,
            claimed=claimed,
            template_version=canonical_template,
            approved_claim_refs=claims,
            content_plan=_content_plan,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            expires_at=expiry,
            attempt_count=3,
            operation="VALIDATE",
        )
        provider_call_count = 3
        validated = page_provider.validate(created.page_version_id)
        return _commit_operation(
            organization_id=organization_id,
            journey_id=journey_id,
            claimed=claimed,
            template_version=canonical_template,
            approved_claim_refs=claims,
            content_plan=_content_plan,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=canonical_key,
            expires_at=expiry,
            created=created,
            published=published,
            validated=validated,
            request_id=request_id,
        )
    except LivePageMaterializationError as exc:
        upstream_id = _created_page_uuid(created)
        disable_attempted = upstream_id is not None
        if disable_attempted:
            _record_provider_attempt(
                organization_id=organization_id,
                idempotency_key=canonical_key,
                claimed=claimed,
                attempt_count=min(provider_call_count + 1, 4),
                operation="DISABLE",
            )
            provider_call_count = min(provider_call_count + 1, 4)
        disabled = _cleanup_failed_page(
            page_provider=page_provider,
            upstream_id=upstream_id,
            reason_code=exc.reason_code,
        )
        _mark_outcome(
            organization_id=organization_id,
            idempotency_key=canonical_key,
            request_hash=claimed.request_hash,
            claim_started_at=claimed.claim_started_at,
            status=(
                IdempotencyStatus.FAILED
                if provider_call_count == 0 or (upstream_id is not None and disabled)
                else IdempotencyStatus.UNKNOWN
            ),
            error_code=(
                exc.reason_code
                if provider_call_count == 0
                else _provider_attempt_error_code(
                    attempt_count=provider_call_count,
                    operation=("DISABLE" if disable_attempted else "CREATE"),
                    outcome_code=(
                        exc.reason_code if disabled else f"{exc.reason_code}_RECONCILE_REQUIRED"
                    ),
                )
            ),
            upstream_id=upstream_id,
            upstream_disabled=disabled,
        )
        exc.provider_call_count = provider_call_count
        exc.external_write_count = int(upstream_id is not None)
        raise
    except Exception as exc:
        provider_code = str(getattr(exc, "code", type(exc).__name__))
        upstream_id = _created_page_uuid(created)
        disable_attempted = upstream_id is not None
        if disable_attempted:
            _record_provider_attempt(
                organization_id=organization_id,
                idempotency_key=canonical_key,
                claimed=claimed,
                attempt_count=min(provider_call_count + 1, 4),
                operation="DISABLE",
            )
            provider_call_count = min(provider_call_count + 1, 4)
        disabled = _cleanup_failed_page(
            page_provider=page_provider,
            upstream_id=upstream_id,
            reason_code=provider_code,
        )
        _mark_outcome(
            organization_id=organization_id,
            idempotency_key=canonical_key,
            request_hash=claimed.request_hash,
            claim_started_at=claimed.claim_started_at,
            status=(
                IdempotencyStatus.FAILED
                if provider_call_count == 0 or (upstream_id is not None and disabled)
                else IdempotencyStatus.UNKNOWN
            ),
            error_code=(
                provider_code
                if provider_call_count == 0
                else _provider_attempt_error_code(
                    attempt_count=provider_call_count,
                    operation=("DISABLE" if disable_attempted else "CREATE"),
                    outcome_code=(
                        provider_code if disabled else f"{provider_code}_RECONCILE_REQUIRED"
                    ),
                )
            ),
            upstream_id=upstream_id,
            upstream_disabled=disabled,
        )
        raise LivePageMaterializationError(
            "LIVE_PAGE_PROVIDER_FAILED",
            f"Catalog page Provider failed closed ({provider_code})",
            provider_call_count=provider_call_count,
            external_write_count=int(upstream_id is not None),
        ) from exc


def materialize_live_page_from_content_specialist(
    *,
    organization_id: UUID,
    journey_id: UUID,
    page_provider: ShowraPageProvider,
    controlled_preview_origin: str,
    template_version: str,
    content_plan: LivePageContentPlanBinding,
    expires_at: datetime,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    request_id: str = "",
) -> LivePageMaterializationResult:
    """Apply one accepted ContentSpecialist proposal to a private Catalog page.

    The model never supplies copy, identifiers, or Provider instructions.  Its
    accepted proposal selects only frozen Claim ordinals and bounded page
    semantics; this service maps those choices back to ProductTruth and
    rechecks the full Journey/Campaign/runtime fence around every network step.
    """

    if not isinstance(content_plan, LivePageContentPlanBinding):
        _fail("LIVE_PAGE_CONTENT_PLAN_INVALID", "content plan binding is required")
    return materialize_live_page_only(
        organization_id=organization_id,
        journey_id=journey_id,
        page_provider=page_provider,
        controlled_preview_origin=controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=content_plan.proposal.selected_claim_refs,
        expires_at=expires_at,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        request_id=request_id,
        _content_plan=content_plan,
    )


@transaction.atomic
def _disable_reason_is_current(
    *,
    journey: ProspectJourney,
    page: PersonalizedPageVersion,
    reason_code: str,
    now: datetime,
) -> bool:
    if reason_code == "OPERATOR_DISABLED":
        return True
    if reason_code == "CAMPAIGN_PAUSED":
        return journey.campaign.status != AutopilotCampaignStatus.RUNNING
    if reason_code == "JOURNEY_STOPPED":
        return AutomationStopLatch.objects.filter(
            journey_id=journey.id,
            organization_id=journey.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
        ).exists()
    if reason_code == "MANDATE_REVOKED":
        mandate = journey.mandate
        page_scope = mandate.portfolio_scope
        return bool(
            mandate.status != MandateStatus.ACTIVE
            or mandate.effective_from > now
            or (mandate.expires_at is not None and mandate.expires_at <= now)
            or not isinstance(page_scope, Mapping)
            or page_scope.get("page_publish") is not True
            or page_scope.get("research_only") is True
        )
    if reason_code == "RUNTIME_STOPPED":
        binding = journey.runtime_binding
        return bool(
            binding.desired_state != RuntimeDesiredState.RUNNING
            or binding.observed_state != RuntimeObservedState.RUNNING
        )
    if reason_code == "PAGE_EXPIRED":
        return page.expires_at <= now
    if reason_code == "PAGE_RECONCILIATION":
        return ArtifactApplication.objects.filter(
            organization_id=journey.organization_id,
            application_type=LIVE_PAGE_CONTENT_APPLICATION_TYPE,
            target_entity_type="ProspectJourney",
            target_entity_id=journey.id,
            target_version=journey.version - 1,
            artifact__team_run__status=TeamRunStatus.FAILED,
        ).exists()
    return False


@transaction.atomic
def _disable_snapshot(
    *,
    organization_id: UUID,
    journey_id: UUID,
    reason_code: str,
    expected_page_version_id: UUID | None,
    expected_provider_page_version_ref: str | None,
) -> tuple[UUID, str, bool]:
    try:
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
        )
    except ProspectJourney.DoesNotExist as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_SCOPE_NOT_FOUND",
            "Journey is unavailable in this organization",
        ) from exc
    if journey.personalized_page_version_id is None:
        _fail("LIVE_PAGE_NOT_ATTACHED", "Journey has no attached page")
    page = PersonalizedPageVersion.objects.select_for_update().get(
        id=journey.personalized_page_version_id,
        organization_id=organization_id,
        journey=journey,
    )
    if (expected_page_version_id is None) != (expected_provider_page_version_ref is None):
        _fail(
            "LIVE_PAGE_DISABLE_TARGET_INVALID",
            "expected page id and Provider ref must be supplied together",
        )
    if expected_page_version_id is not None and (
        page.id != expected_page_version_id
        or page.provider_page_version_ref != expected_provider_page_version_ref
    ):
        _fail(
            "LIVE_PAGE_DISABLE_TARGET_CHANGED",
            "attached page changed before the disable operation",
        )
    if (
        page.execution_mode != ExecutionMode.LIVE
        or page.simulation
        or page.scenario_id is not None
        or page.public_access
        or page.provider_binding_version
        != f"{CATALOG_GROWTH_PAGE_PROVIDER_ID}@{CATALOG_GROWTH_PAGE_PROVIDER_VERSION}"
    ):
        _fail("LIVE_PAGE_DISABLE_SCOPE_INVALID", "attached page is outside LIVE Catalog scope")
    if not _disable_reason_is_current(
        journey=journey,
        page=page,
        reason_code=reason_code,
        now=timezone.now(),
    ):
        _fail(
            "LIVE_PAGE_DISABLE_REASON_STALE",
            "page disable authority is no longer current",
        )
    return page.id, page.provider_page_version_ref, page.status == PageStatus.DISABLED


def disable_live_page_only(
    *,
    organization_id: UUID,
    journey_id: UUID,
    page_provider: ShowraPageProvider,
    reason_code: str,
    request_id: str = "",
    expected_page_version_id: UUID | None = None,
    expected_provider_page_version_ref: str | None = None,
) -> LivePageDisableResult:
    """Disable one attached page after pause/revoke/operator action.

    Upstream disable happens first.  A crash before the local update is safe to
    reconcile because Provider validation will report the page as disabled and
    another disable call is idempotent at the Catalog contract boundary.
    """

    if reason_code not in _DISABLE_REASON_CODES:
        _fail("LIVE_PAGE_DISABLE_REASON_INVALID", "disable reason code is not allowed")
    _provider_admission(page_provider, template_version=CATALOG_GROWTH_PAGE_TEMPLATE)
    page_id, provider_ref, already_disabled = _disable_snapshot(
        organization_id=organization_id,
        journey_id=journey_id,
        reason_code=reason_code,
        expected_page_version_id=expected_page_version_id,
        expected_provider_page_version_ref=expected_provider_page_version_ref,
    )
    if already_disabled:
        return LivePageDisableResult(
            journey_id=journey_id,
            page_version_id=page_id,
            page_status=PageStatus.DISABLED,
            disabled=False,
        )
    page_provider.disable(provider_ref, reason_code)
    with transaction.atomic():
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
        )
        page = PersonalizedPageVersion.objects.select_for_update().get(
            id=page_id,
            organization_id=organization_id,
            journey=journey,
            provider_page_version_ref=provider_ref,
        )
        now = timezone.now()
        page.status = PageStatus.DISABLED
        page.disabled_at = now
        page.save(update_fields=["status", "disabled_at", "updated_at"])
        if journey.personalized_page_version_id == page.id:
            journey.personalized_page_version = None
            journey.delivery_readiness = DeliveryReadiness.NOT_READY
            journey.version += 1
            journey.save(
                update_fields=[
                    "personalized_page_version",
                    "delivery_readiness",
                    "version",
                    "updated_at",
                ]
            )
        AuditEvent.objects.create(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            actor_type=ActorType.SYSTEM,
            actor_id="live-page-only-materializer",
            action="prospect_journey.live_page_disabled",
            entity_type="PersonalizedPageVersion",
            entity_id=page.id,
            before={"status": PageStatus.READY},
            after={"status": PageStatus.DISABLED, "reason_code": reason_code},
            request_id=request_id,
        )
    return LivePageDisableResult(
        journey_id=journey_id,
        page_version_id=page_id,
        page_status=PageStatus.DISABLED,
        disabled=True,
    )


def _pending_upstream_id(result_ref: str) -> UUID | None:
    if not result_ref.startswith(_UPSTREAM_REF_PREFIX):
        return None
    try:
        return UUID(result_ref.removeprefix(_UPSTREAM_REF_PREFIX))
    except ValueError:
        return None


def reconcile_live_page_only_orphans(
    *,
    organization_id: UUID,
    journey_id: UUID,
    page_provider: ShowraPageProvider,
) -> LivePageReconcileResult:
    """Disable known upstream pages left by UNKNOWN/failed materializations."""

    _provider_admission(page_provider, template_version=CATALOG_GROWTH_PAGE_TEMPLATE)
    try:
        journey = ProspectJourney.objects.get(
            id=journey_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
        )
    except ProspectJourney.DoesNotExist as exc:
        raise LivePageMaterializationError(
            "LIVE_PAGE_SCOPE_NOT_FOUND",
            "Journey is unavailable in this organization",
        ) from exc
    now = timezone.now()
    records = list(
        IdempotencyRecord.objects.filter(
            organization_id=organization_id,
            operation_type=LIVE_PAGE_OPERATION,
            logical_operation_id=_operation_id(journey.id),
        )
        .filter(
            Q(status__in=[IdempotencyStatus.UNKNOWN, IdempotencyStatus.FAILED])
            | Q(status=IdempotencyStatus.IN_PROGRESS, expires_at__lte=now)
        )
        .order_by("action_version", "id")
    )
    disabled = 0
    unresolved = 0
    for record in records:
        upstream_id = _pending_upstream_id(record.result_ref)
        if upstream_id is None:
            if record.status == IdempotencyStatus.UNKNOWN:
                unresolved += 1
            continue
        if PersonalizedPageVersion.objects.filter(
            organization_id=organization_id,
            journey=journey,
            provider_page_version_ref=str(upstream_id),
        ).exists():
            continue
        previous_error_code = record.error_code
        with transaction.atomic():
            locked = (
                IdempotencyRecord.objects.select_for_update()
                .filter(
                    id=record.id,
                    organization_id=organization_id,
                    result_ref=record.result_ref,
                )
                .first()
            )
            if locked is None:
                continue
            previous_error_code = locked.error_code
            reserve_now = timezone.now()
            if locked.status == IdempotencyStatus.IN_PROGRESS:
                if locked.expires_at is None or locked.expires_at > reserve_now:
                    continue
                IdempotencyRecord.objects.filter(id=locked.id).update(
                    status=IdempotencyStatus.UNKNOWN,
                    completed_at=reserve_now,
                    updated_at=reserve_now,
                )
            elif locked.status not in {IdempotencyStatus.UNKNOWN, IdempotencyStatus.FAILED}:
                continue
        try:
            page_provider.disable(str(upstream_id), "PAGE_RECONCILIATION")
        except Exception:
            unresolved += 1
            continue
        with transaction.atomic():
            reconcile_now = timezone.now()
            updated = (
                IdempotencyRecord.objects.select_for_update()
                .filter(
                    id=record.id,
                    organization_id=organization_id,
                    result_ref=record.result_ref,
                    status__in=[IdempotencyStatus.UNKNOWN, IdempotencyStatus.FAILED],
                )
                .update(
                    status=IdempotencyStatus.FAILED,
                    result_ref=f"{_DISABLED_UPSTREAM_REF_PREFIX}{upstream_id}",
                    error_code=_reconciled_disable_error_code(previous_error_code),
                    completed_at=reconcile_now,
                    updated_at=reconcile_now,
                )
            )
        if updated == 1:
            disabled += 1
    return LivePageReconcileResult(
        journey_id=journey.id,
        disabled_orphans=disabled,
        unresolved_operations=unresolved,
    )
