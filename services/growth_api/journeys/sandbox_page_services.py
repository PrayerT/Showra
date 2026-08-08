"""Narrow SANDBOX materializer for controlled Showra page previews.

The service starts from an already-screened, channel-ready SANDBOX Journey.  It
calls the Catalog-backed ShowraPageProvider without holding database locks, then
rechecks the complete immutable lineage before attaching one READY page version.
It deliberately does not create messages, policy decisions, delivery attempts,
Temporal commands, or any LIVE object.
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

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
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
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_PROVIDER_ID,
    CATALOG_GROWTH_PAGE_PROVIDER_VERSION,
)
from providers.contracts import (
    DataAuthorizationBasis,
    PageCapabilities,
    PageCreateRequest,
    PageModule,
    ShowraPageProvider,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import (
    PageStatus as ProviderPageStatus,
)
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRuntimeBinding,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

from .contracts import JourneyAccountInputV1
from .models import (
    ChannelEndpoint,
    ChannelEndpointStatus,
    DeliveryReadiness,
    EvidenceObject,
    GateOutcome,
    GateResult,
    JourneyStatus,
    PageStatus,
    PersonalizedPageVersion,
    ProspectJourney,
)
from .preparation_services import _audit_content
from .state_machines import assert_journey_transition

SANDBOX_PAGE_OPERATION = "SANDBOX_CATALOG_PAGE_READY_V1"
SANDBOX_PAGE_VALIDITY = timedelta(days=30)
SANDBOX_PAGE_LEASE = timedelta(minutes=10)
SANDBOX_PAGE_CLOCK_SKEW = timedelta(minutes=5)
SANDBOX_PAGE_REASON_CODE = "SANDBOX_CATALOG_PAGE_READY"

_PROVIDER_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CONTROLLED_PREVIEW_REF = re.compile(r"^/s/[A-Za-z0-9_-]{20,200}$")
_PUBLIC_OR_AUTHORIZED = frozenset(
    {
        DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL.value,
    }
)
_REQUIRED_ACCOUNT_GATES = frozenset(
    {
        "ENTITY_IDENTITY",
        "DIRECT_PROCUREMENT_CHAIN",
        "APPLICATION_TECHNICAL_FIT",
        "REGION",
        "ACCOUNT_TYPE",
        "EXCLUSION",
    }
)
_REPLAYABLE_JOURNEY_STATUSES = frozenset(
    {
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
        JourneyStatus.SENT,
        JourneyStatus.ENGAGED,
        JourneyStatus.HANDOFF,
        JourneyStatus.CONVERTED,
        JourneyStatus.REVIEW,
        JourneyStatus.SUPPRESSED,
        JourneyStatus.DELIVERY_FAILED,
        JourneyStatus.CLOSED_NO_RESPONSE,
        JourneyStatus.CLOSED_NOT_CONVERTED,
        JourneyStatus.DO_NOT_CONTACT,
    }
)


class SandboxPageMaterializationError(ValueError):
    """Fail-closed service error with a stable machine-readable reason."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class SandboxPageMaterializationResult:
    journey_id: UUID
    journey_status: str
    page_version_id: UUID
    provider_page_version_ref: str
    content_ref: str
    content_hash: str
    created: bool


@dataclass(frozen=True, slots=True)
class _LockedScope:
    scenario: SimulationScenario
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
    endpoints: tuple[ChannelEndpoint, ...]
    gates: tuple[GateResult, ...]


@dataclass(frozen=True, slots=True)
class _ClaimedPageOperation:
    request: PageCreateRequest
    request_hash: str
    claim_started_at: datetime
    provider_binding_version: str
    controlled_preview_origin: str
    replay: SandboxPageMaterializationResult | None


def _fail(reason_code: str, message: str) -> None:
    raise SandboxPageMaterializationError(reason_code, message)


def _canonical_identifier(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or _PROVIDER_IDENTIFIER.fullmatch(value) is None:
        _fail(
            "SANDBOX_PAGE_INPUT_INVALID",
            f"{field_name} must be a canonical Provider identifier",
        )
    return value


def _canonical_claim_refs(values: Sequence[str]) -> tuple[str, ...]:
    refs = tuple(values)
    if (
        not refs
        or len(refs) > 32
        or any(
            not isinstance(value, str) or not value or value != value.strip() or len(value) > 160
            for value in refs
        )
        or len(refs) != len(set(refs))
    ):
        _fail(
            "SANDBOX_PAGE_INPUT_INVALID",
            "approved_claim_refs must contain 1-32 unique canonical values",
        )
    return tuple(sorted(refs))


def _canonical_modules(values: Sequence[PageModule]) -> tuple[PageModule, ...]:
    modules = tuple(values)
    if (
        not modules
        or len(modules) > 16
        or any(not isinstance(item, PageModule) for item in modules)
        or len({item.module_key for item in modules}) != len(modules)
    ):
        _fail(
            "SANDBOX_PAGE_INPUT_INVALID",
            "page_modules must contain 1-16 unique PageModule values",
        )
    return modules


def _canonical_preview_origin(value: str) -> str:
    if not isinstance(value, str) or value != value.strip():
        _fail("SANDBOX_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be canonical HTTPS")
    try:
        parsed = urlparse(value)
        hostname_value = parsed.hostname
        port_value = parsed.port
    except ValueError:
        _fail("SANDBOX_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be an HTTPS origin")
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
        _fail("SANDBOX_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin must be an HTTPS origin")
    hostname = hostname_value.rstrip(".").lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
        (".localhost", ".invalid", ".test")
    ):
        _fail("SANDBOX_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin is not routable")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            _fail("SANDBOX_PAGE_PREVIEW_ORIGIN_INVALID", "preview origin is not public")
    port = f":{port_value}" if port_value is not None else ""
    return f"https://{hostname}{port}"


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
        _fail("SANDBOX_PAGE_PROVIDER_INVALID", "provider does not implement ShowraPageProvider")
    try:
        capabilities = provider.capabilities()
    except Exception as exc:
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_PROVIDER_INVALID",
            "page Provider capabilities are unavailable",
        ) from exc
    descriptor = capabilities.descriptor
    if (
        descriptor.provider_id != CATALOG_GROWTH_PAGE_PROVIDER_ID
        or descriptor.provider_version != CATALOG_GROWTH_PAGE_PROVIDER_VERSION
        or descriptor.supported_modes != (ProviderExecutionMode.SANDBOX,)
        or not descriptor.simulation
        or descriptor.customer_side_effects
        or not descriptor.network_access
        or capabilities.supports_public_publish
        or not capabilities.supports_controlled_preview
        or template_version not in capabilities.templates
    ):
        _fail(
            "SANDBOX_PAGE_PROVIDER_INVALID",
            "Catalog Showra page Provider is outside the controlled SANDBOX binding",
        )
    return capabilities, f"{descriptor.provider_id}@{descriptor.provider_version}"


def _lock_scope(*, organization_id: UUID, journey_id: UUID) -> _LockedScope:
    base = (
        ProspectJourney.objects.filter(id=journey_id, organization_id=organization_id)
        .values(
            "scenario_id",
            "runtime_binding_id",
            "mandate_id",
            "hypothesis_id",
            "product_snapshot_id",
            "campaign_id",
        )
        .first()
    )
    if base is None or base["scenario_id"] is None:
        _fail("SANDBOX_PAGE_SCOPE_NOT_FOUND", "Journey is unavailable in this organization")
    try:
        scenario = SimulationScenario.objects.select_for_update().get(
            id=base["scenario_id"],
            organization_id=organization_id,
        )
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
        SimulationScenario.DoesNotExist,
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
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_SCOPE_NOT_FOUND",
            "Journey lineage is incomplete in this organization",
        ) from exc
    evidence = tuple(
        EvidenceObject.objects.select_for_update()
        .filter(journey=journey, organization_id=organization_id)
        .order_by("id")
    )
    endpoints = tuple(
        ChannelEndpoint.objects.select_for_update()
        .filter(journey=journey, organization_id=organization_id)
        .order_by("id")
    )
    gates = tuple(
        GateResult.objects.select_for_update()
        .filter(journey=journey, organization_id=organization_id)
        .order_by("gate_code", "id")
    )
    return _LockedScope(
        scenario=scenario,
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
        endpoints=endpoints,
        gates=gates,
    )


def _assert_mode_scope(scope: _LockedScope) -> None:
    scenario = scope.scenario
    binding = scope.binding
    expected_correlation = binding.correlation_id
    mode_bound = (
        scope.team_run,
        scope.portfolio_snapshot,
        scope.assessment,
        scope.hypothesis,
        scope.parent,
        scope.campaign,
        scope.product_snapshot,
        scope.journey,
        *scope.evidence,
        *scope.endpoints,
        *scope.gates,
    )
    if (
        scenario.execution_mode != ExecutionMode.SANDBOX
        or scenario.execution_profile != ScenarioExecutionProfile.SANDBOX_CONTROLLED
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.validated_at is None
    ):
        _fail("SANDBOX_PAGE_SCOPE_INVALID", "Scenario is not an ACTIVE SANDBOX_CONTROLLED scope")
    for row in mode_bound:
        if (
            row.organization_id != scope.journey.organization_id
            or row.execution_mode != ExecutionMode.SANDBOX
            or not row.simulation
            or row.scenario_id != scenario.id
            or row.correlation_id != expected_correlation
        ):
            _fail(
                "SANDBOX_PAGE_SCOPE_INVALID",
                f"{type(row).__name__} differs from the Journey SANDBOX scope",
            )
    if (
        binding.execution_mode != ExecutionMode.SANDBOX
        or not binding.simulation
        or binding.scenario_id != scenario.id
        or binding.execution_profile != ExecutionProfile.SANDBOX_CONTROLLED
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or scope.team.status != TeamStatus.ACTIVE
        or scope.team.active_runtime_binding_id != binding.id
    ):
        _fail("SANDBOX_PAGE_RUNTIME_FENCE_INVALID", "SANDBOX runtime binding is not active")


def _assert_business_scope(scope: _LockedScope, *, now) -> None:
    mandate = scope.mandate
    campaign = scope.campaign
    hypothesis = scope.hypothesis
    product = scope.product_snapshot
    journey = scope.journey
    parent = scope.parent
    if (
        mandate.organization_id != journey.organization_id
        or mandate.company_growth_team_id != scope.team.id
        or mandate.execution_mode != ExecutionMode.SANDBOX
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != journey.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or _binding_mismatch(scope)
    ):
        _fail("SANDBOX_PAGE_MANDATE_FENCE_INVALID", "Mandate/runtime scope is stale")
    product_id = str(product.catalog_product_id)
    if (
        product_id in {str(value) for value in mandate.excluded_product_ids}
        or (
            mandate.allowed_product_ids is not None
            and product_id not in {str(value) for value in mandate.allowed_product_ids}
        )
        or journey.account_type not in set(mandate.allowed_account_types)
        or journey.account_profile.get("geographic_region") not in set(mandate.allowed_regions)
        or journey.account_profile.get("geographic_region") in set(mandate.blocked_regions)
        or journey.account_profile.get("downstream_industry") in set(mandate.blocked_industries)
        or not isinstance(mandate.allowed_claim_policy, Mapping)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail("SANDBOX_PAGE_MANDATE_SCOPE_INVALID", "Journey is outside the active Mandate")
    if (
        campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != product.id
        or campaign.runtime_binding_id != scope.binding.id
        or campaign.activation_epoch != scope.binding.activation_epoch
        or campaign.binding_generation != scope.binding.generation
        or journey.campaign_id != campaign.id
        or journey.mandate_id != mandate.id
        or journey.hypothesis_id != hypothesis.id
        or journey.product_snapshot_id != product.id
        or journey.runtime_binding_id != scope.binding.id
        or journey.activation_epoch != scope.binding.activation_epoch
        or journey.binding_generation != scope.binding.generation
    ):
        _fail("SANDBOX_PAGE_LINEAGE_INVALID", "Campaign/Journey lineage is stale")
    parent_runnable = (
        isinstance(parent, MarketExperiment) and parent.status == MarketExperimentStatus.RUNNING
    ) or (
        isinstance(parent, GrowthProgram)
        and parent.status
        in {
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        }
    )
    if (
        not parent_runnable
        or parent.team_id != scope.team.id
        or parent.mandate_id != mandate.id
        or parent.hypothesis_id != hypothesis.id
        or parent.product_snapshot_id != product.id
        or parent.runtime_binding_id != scope.binding.id
        or hypothesis.status
        not in {ProductMarketHypothesisStatus.TESTING, ProductMarketHypothesisStatus.VALIDATED}
        or hypothesis.mandate_id != mandate.id
        or hypothesis.product_snapshot_id != product.id
        or hypothesis.portfolio_snapshot_id != scope.portfolio_snapshot.id
        or hypothesis.product_promotion_assessment_id != scope.assessment.id
    ):
        _fail("SANDBOX_PAGE_LINEAGE_INVALID", "product-market parent lineage is stale")


def _binding_mismatch(scope: _LockedScope) -> bool:
    binding = scope.binding
    mandate = scope.mandate
    return bool(
        binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or scope.team_run.runtime_binding_id != binding.id
        or scope.team_run.mandate_id != mandate.id
        or scope.portfolio_snapshot.team_run_id != scope.team_run.id
    )


def _assert_product_truth(scope: _LockedScope) -> None:
    product = scope.product_snapshot
    assessment = scope.assessment
    try:
        product.full_clean()
        assessment.full_clean()
        catalog_document = validate_catalog_product_snapshot(product.catalog_source_document)
        catalog_hash = recompute_product_snapshot_content_hash(product.catalog_source_document)
    except (DjangoValidationError, TypeError, ValueError) as exc:
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_PRODUCT_TRUTH_INVALID",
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
            "SANDBOX_PAGE_PRODUCT_TRUTH_INVALID",
            "SANDBOX page requires unmodified, READY Catalog product truth",
        )


def _assert_account_truth(scope: _LockedScope, *, now) -> JourneyAccountInputV1:
    journey = scope.journey
    try:
        account = JourneyAccountInputV1.model_validate(journey.account_profile)
    except (TypeError, ValueError) as exc:
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_ACCOUNT_TRUTH_INVALID",
            "Journey AccountProfile does not match the frozen account contract",
        ) from exc
    if (
        account.normalized_account_key != journey.normalized_account_key
        or not journey.legal_entity_key
        or account.account_type != journey.account_type
        or not _safe_public_url(account.website)
        or "SIMULATION_FIXTURE" in account.source_labels
    ):
        _fail(
            "SANDBOX_PAGE_ACCOUNT_TRUTH_INVALID",
            "Journey does not identify a real, source-backed enterprise",
        )
    evidence_by_ref: dict[str, EvidenceObject] = {}
    for item in scope.evidence:
        if (
            item.legal_basis not in _PUBLIC_OR_AUTHORIZED
            or item.source_type == DataAuthorizationBasis.SIMULATION_FIXTURE.value
            or not _safe_public_url(item.source_url)
            or not _safe_public_url(item.canonical_url)
            or (isinstance(item.object_value, Mapping) and item.object_value.get("simulation"))
            or (item.valid_until is not None and item.valid_until <= now)
        ):
            continue
        evidence_by_ref[item.evidence_ref] = item
    if not evidence_by_ref or not any(
        item.subject_entity_ref == f"account:{journey.normalized_account_key}"
        for item in evidence_by_ref.values()
    ):
        _fail(
            "SANDBOX_PAGE_ACCOUNT_TRUTH_INVALID",
            "Journey lacks current public/authorized enterprise evidence",
        )
    valid_endpoints = [
        endpoint
        for endpoint in scope.endpoints
        if endpoint.status == ChannelEndpointStatus.VALID
        and endpoint.endpoint_type in set(scope.mandate.allowed_channels)
        and endpoint.authorization_basis in _PUBLIC_OR_AUTHORIZED
        and endpoint.provider_scenario_ref == str(scope.scenario.id)
        and endpoint.source_ref in evidence_by_ref
        and endpoint.validated_at is not None
        and endpoint.validated_at <= now
        and (endpoint.valid_until is None or endpoint.valid_until > now)
    ]
    if not valid_endpoints:
        _fail(
            "SANDBOX_PAGE_CHANNEL_NOT_READY",
            "CHANNEL_READY Journey lacks a valid public/authorized corporate endpoint",
        )
    if journey.account_gate_status != GateOutcome.PASS:
        _fail("SANDBOX_PAGE_ACCOUNT_GATES_INVALID", "account hard gates must be PASS")
    gate_map = {item.gate_code: item.outcome for item in scope.gates}
    if set(gate_map) != _REQUIRED_ACCOUNT_GATES or any(
        gate_map[code] != GateOutcome.PASS for code in _REQUIRED_ACCOUNT_GATES
    ):
        _fail(
            "SANDBOX_PAGE_ACCOUNT_GATES_INVALID",
            "all six persisted account hard gates must be PASS",
        )
    return account


def _approved_claims(product: ProductSnapshot) -> dict[str, Mapping[str, Any]]:
    if not isinstance(product.approved_claims, list):
        return {}
    return {
        str(item["claim_id"]): item
        for item in product.approved_claims
        if isinstance(item, Mapping)
        and isinstance(item.get("claim_id"), str)
        and item.get("approval_scope") == "OUTBOUND"
        and isinstance(item.get("evidence_ids"), list)
        and bool(item["evidence_ids"])
    }


def _assert_page_content(
    scope: _LockedScope,
    *,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
) -> None:
    claims = _approved_claims(scope.product_snapshot)
    if any(ref not in claims for ref in approved_claim_refs):
        _fail("SANDBOX_PAGE_CLAIM_INVALID", "page references an unapproved Catalog Claim")
    allowed_evidence = {item.evidence_ref for item in scope.evidence}
    for item in scope.product_snapshot.evidence_refs:
        if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str):
            allowed_evidence.add(item["evidence_id"])
    for claim in claims.values():
        allowed_evidence.update(str(value) for value in claim["evidence_ids"])
    if any(
        evidence_ref not in allowed_evidence
        for module in page_modules
        for evidence_ref in module.evidence_refs
    ):
        _fail("SANDBOX_PAGE_EVIDENCE_INVALID", "page module evidence is outside frozen truth")
    audit = _audit_content(
        product_snapshot=scope.product_snapshot,
        approved_claim_refs=approved_claim_refs,
        page_modules=page_modules,
        message_subject="",
        message_body="",
    )
    if not audit.content_audit_passed or audit.contains_restricted_commitment:
        _fail(
            "SANDBOX_PAGE_CONTENT_AUDIT_FAILED",
            "page content contains unapproved facts or a restricted commitment",
        )


def _request_document(
    scope: _LockedScope,
    *,
    provider_binding_version: str,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
) -> dict[str, Any]:
    return {
        "schema_version": "sandbox-catalog-page-ready.v1",
        "organization_id": str(scope.journey.organization_id),
        "scenario_id": str(scope.scenario.id),
        "scenario_version": scope.scenario.version,
        "scenario_content_hash": scope.scenario.content_hash,
        "runtime_binding_id": str(scope.binding.id),
        "activation_epoch": scope.binding.activation_epoch,
        "binding_generation": scope.binding.generation,
        "mandate_id": str(scope.mandate.id),
        "mandate_version": scope.mandate.version,
        "campaign_id": str(scope.campaign.id),
        "journey_id": str(scope.journey.id),
        "journey_account_key": scope.journey.normalized_account_key,
        "journey_legal_entity_key": scope.journey.legal_entity_key,
        "account_profile_hash": canonical_sha256(scope.journey.account_profile),
        "account_evidence": [
            {
                "evidence_ref": item.evidence_ref,
                "content_hash": item.content_hash,
                "legal_basis": item.legal_basis,
                "source_type": item.source_type,
                "source_url": item.source_url,
                "canonical_url": item.canonical_url,
                "subject_entity_ref": item.subject_entity_ref,
                "valid_until": item.valid_until,
            }
            for item in scope.evidence
        ],
        "account_gates": [
            {
                "gate_code": item.gate_code,
                "outcome": item.outcome,
                "input_hash": item.input_hash,
                "evidence_refs": item.evidence_refs,
            }
            for item in scope.gates
        ],
        "channel_endpoints": [
            {
                "provider_binding_version": item.provider_binding_version,
                "provider_endpoint_ref": item.provider_endpoint_ref,
                "endpoint_type": item.endpoint_type,
                "normalized_endpoint": item.normalized_endpoint,
                "source_ref": item.source_ref,
                "authorization_basis": item.authorization_basis,
                "status": item.status,
                "validated_at": item.validated_at,
                "valid_until": item.valid_until,
                "content_hash": item.content_hash,
            }
            for item in scope.endpoints
        ],
        "product_snapshot_id": str(scope.product_snapshot.id),
        "catalog_product_id": str(scope.product_snapshot.catalog_product_id),
        "catalog_snapshot_id": str(scope.product_snapshot.catalog_snapshot_id),
        "catalog_snapshot_version": scope.product_snapshot.catalog_snapshot_version,
        "product_content_hash": scope.product_snapshot.content_hash,
        "catalog_content_hash": scope.product_snapshot.catalog_content_hash,
        "provider_binding_version": provider_binding_version,
        "controlled_preview_origin": controlled_preview_origin,
        "template_version": template_version,
        "approved_claim_refs": list(approved_claim_refs),
        "page_modules": [item.model_dump(mode="json") for item in page_modules],
        "logical_operation_id": str(logical_operation_id),
        "action_version": action_version,
        "idempotency_key": idempotency_key,
    }


def _page_integrity_digest(page: PersonalizedPageVersion) -> str:
    return canonical_sha256(
        {
            "organization_id": str(page.organization_id),
            "execution_mode": page.execution_mode,
            "correlation_id": str(page.correlation_id),
            "scenario_id": str(page.scenario_id),
            "journey_id": str(page.journey_id),
            "campaign_id": str(page.campaign_id),
            "product_snapshot_id": str(page.product_snapshot_id),
            "version": page.version,
            "provider_binding_version": page.provider_binding_version,
            "provider_page_version_ref": page.provider_page_version_ref,
            "template_version": page.template_version,
            "approved_claim_refs": page.approved_claim_refs,
            "content_ref": page.content_ref,
            "content_hash": page.content_hash,
            "public_access": page.public_access,
            "status": page.status,
            "ready_at": page.ready_at,
            "expires_at": page.expires_at,
        }
    )


def _controlled_preview_url(origin: str, ref: str) -> str:
    if _CONTROLLED_PREVIEW_REF.fullmatch(ref) is None:
        _fail("SANDBOX_PAGE_RESULT_DRIFT", "Provider returned an invalid controlled preview ref")
    return f"{origin}{ref}"


def _validate_page_row(
    scope: _LockedScope,
    *,
    page: PersonalizedPageVersion,
    provider_binding_version: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    now,
) -> SandboxPageMaterializationResult:
    if (
        page.organization_id != scope.journey.organization_id
        or page.execution_mode != ExecutionMode.SANDBOX
        or not page.simulation
        or page.scenario_id != scope.scenario.id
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
        or page.expires_at <= now
        or scope.journey.personalized_page_version_id != page.id
        or scope.journey.status not in _REPLAYABLE_JOURNEY_STATUSES
        or page.token_digest != _page_integrity_digest(page)
    ):
        _fail("SANDBOX_PAGE_REPLAY_DRIFT", "persisted SANDBOX page lineage drifted")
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
        _fail("SANDBOX_PAGE_REPLAY_DRIFT", "persisted controlled preview URL drifted")
    return SandboxPageMaterializationResult(
        journey_id=scope.journey.id,
        journey_status=scope.journey.status,
        page_version_id=page.id,
        provider_page_version_ref=page.provider_page_version_ref,
        content_ref=page.content_ref,
        content_hash=page.content_hash,
        created=False,
    )


def _replay_result(
    scope: _LockedScope,
    *,
    record: IdempotencyRecord,
    provider_binding_version: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    now,
) -> SandboxPageMaterializationResult:
    if record.target_entity_id is None:
        _fail("SANDBOX_PAGE_REPLAY_DRIFT", "successful operation has no page target")
    try:
        page = PersonalizedPageVersion.objects.select_for_update().get(
            id=record.target_entity_id,
            organization_id=scope.journey.organization_id,
            journey_id=scope.journey.id,
        )
    except PersonalizedPageVersion.DoesNotExist as exc:
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_REPLAY_DRIFT",
            "successful operation page is missing",
        ) from exc
    return _validate_page_row(
        scope,
        page=page,
        provider_binding_version=provider_binding_version,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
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
    page_modules: tuple[PageModule, ...],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
) -> _ClaimedPageOperation:
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    now = timezone.now()
    _assert_mode_scope(scope)
    _assert_business_scope(scope, now=now)
    account = _assert_account_truth(scope, now=now)
    _assert_product_truth(scope)
    _assert_page_content(
        scope,
        approved_claim_refs=approved_claim_refs,
        page_modules=page_modules,
    )
    document = _request_document(
        scope,
        provider_binding_version=provider_binding_version,
        controlled_preview_origin=controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        page_modules=page_modules,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
    )
    request_hash = canonical_sha256(document)
    # One immutable page slot per Journey.  The caller operation id remains part
    # of request_hash, while the database uniqueness fence prevents two callers
    # with different keys/operation ids from creating competing upstream pages.
    operation = f"sandbox-page:{journey_id}"
    records = list(
        IdempotencyRecord.objects.select_for_update()
        .filter(organization_id=organization_id)
        .filter(
            _q_for_operation(
                idempotency_key=idempotency_key,
                logical_operation_id=operation,
                action_version=action_version,
            )
        )
    )
    if len(records) > 1:
        _fail("SANDBOX_PAGE_IDEMPOTENCY_CONFLICT", "operation and key map to different records")
    record = records[0] if records else None
    if record is not None:
        if (
            record.idempotency_key != idempotency_key
            or record.logical_operation_id != operation
            or record.action_version != action_version
            or record.operation_type != SANDBOX_PAGE_OPERATION
            or record.target_entity_type != "PersonalizedPageVersion"
            or record.request_hash != request_hash
            or record.execution_mode != ExecutionMode.SANDBOX
            or not record.simulation
            or record.scenario_id != scope.scenario.id
        ):
            _fail(
                "SANDBOX_PAGE_IDEMPOTENCY_CONFLICT",
                "idempotency key or logical operation belongs to different input",
            )
        if record.status == IdempotencyStatus.SUCCEEDED:
            replay = _replay_result(
                scope,
                record=record,
                provider_binding_version=provider_binding_version,
                template_version=template_version,
                approved_claim_refs=approved_claim_refs,
                now=now,
            )
            return _ClaimedPageOperation(
                request=_page_request(
                    scope,
                    account=account,
                    template_version=template_version,
                    approved_claim_refs=approved_claim_refs,
                    page_modules=page_modules,
                    logical_operation_id=logical_operation_id,
                    action_version=action_version,
                    idempotency_key=idempotency_key,
                ),
                request_hash=request_hash,
                claim_started_at=record.started_at,
                provider_binding_version=provider_binding_version,
                controlled_preview_origin=controlled_preview_origin,
                replay=replay,
            )
        if record.status == IdempotencyStatus.IN_PROGRESS and (
            record.expires_at is None or record.expires_at > now
        ):
            _fail("SANDBOX_PAGE_IN_PROGRESS", "page materialization is already in progress")
        if scope.journey.status != JourneyStatus.CHANNEL_READY:
            _fail(
                "SANDBOX_PAGE_JOURNEY_NOT_CHANNEL_READY",
                "retrying page materialization requires a CHANNEL_READY Journey",
            )
        if (
            scope.journey.personalized_page_version_id is not None
            or PersonalizedPageVersion.objects.filter(journey=scope.journey).exists()
        ):
            _fail("SANDBOX_PAGE_EXISTING_PAGE_CONFLICT", "Journey already owns a page version")
        record.status = IdempotencyStatus.IN_PROGRESS
        record.error_code = ""
        record.target_entity_id = None
        record.result_ref = ""
        record.started_at = now
        record.completed_at = None
        record.expires_at = now + SANDBOX_PAGE_LEASE
        record.save(
            update_fields=[
                "status",
                "error_code",
                "target_entity_id",
                "result_ref",
                "started_at",
                "completed_at",
                "expires_at",
                "updated_at",
            ]
        )
    else:
        if scope.journey.status != JourneyStatus.CHANNEL_READY:
            _fail(
                "SANDBOX_PAGE_JOURNEY_NOT_CHANNEL_READY",
                "new page materialization requires a CHANNEL_READY Journey",
            )
        if (
            scope.journey.personalized_page_version_id is not None
            or PersonalizedPageVersion.objects.filter(journey=scope.journey).exists()
        ):
            _fail("SANDBOX_PAGE_EXISTING_PAGE_CONFLICT", "Journey already owns a page version")
        try:
            with transaction.atomic():
                IdempotencyRecord.objects.create(
                    organization_id=organization_id,
                    execution_mode=ExecutionMode.SANDBOX,
                    correlation_id=scope.binding.correlation_id,
                    simulation=True,
                    scenario_id=scope.scenario.id,
                    logical_operation_id=operation,
                    action_version=action_version,
                    idempotency_key=idempotency_key,
                    operation_type=SANDBOX_PAGE_OPERATION,
                    target_entity_type="PersonalizedPageVersion",
                    request_hash=request_hash,
                    status=IdempotencyStatus.IN_PROGRESS,
                    started_at=now,
                    expires_at=now + SANDBOX_PAGE_LEASE,
                )
        except IntegrityError as exc:
            raise SandboxPageMaterializationError(
                "SANDBOX_PAGE_IN_PROGRESS",
                "a concurrent page materialization claimed this operation",
            ) from exc
    return _ClaimedPageOperation(
        request=_page_request(
            scope,
            account=account,
            template_version=template_version,
            approved_claim_refs=approved_claim_refs,
            page_modules=page_modules,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=idempotency_key,
        ),
        request_hash=request_hash,
        claim_started_at=now,
        provider_binding_version=provider_binding_version,
        controlled_preview_origin=controlled_preview_origin,
        replay=None,
    )


def _q_for_operation(
    *,
    idempotency_key: str,
    logical_operation_id: str,
    action_version: int,
) -> Q:
    return Q(idempotency_key=idempotency_key) | Q(
        logical_operation_id=logical_operation_id,
        action_version=action_version,
    )


def _page_request(
    scope: _LockedScope,
    *,
    account: JourneyAccountInputV1,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
) -> PageCreateRequest:
    return PageCreateRequest(
        execution_mode=ProviderExecutionMode.SANDBOX,
        scenario_id=str(scope.scenario.id),
        organization_id=str(scope.journey.organization_id),
        journey_id=str(scope.journey.id),
        campaign_id=str(scope.campaign.id),
        product_snapshot_id=str(scope.product_snapshot.id),
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        modules=page_modules,
        logical_operation_id=str(logical_operation_id),
        action_version=action_version,
        idempotency_key=f"{idempotency_key}.page",
        recipient_name=account.legal_name,
        recipient_label=account.account_type,
        language="zh-CN",
    )


def _validate_provider_results(
    *,
    journey_id: UUID,
    provider_binding_version: str,
    template_version: str,
    now: datetime,
    created,
    published,
    validated,
) -> tuple[str, str]:
    provider_id = provider_binding_version.split("@", 1)[0]
    validation_ref = getattr(validated, "controlled_preview_ref", published.controlled_preview_ref)
    if (
        created.provider_id != provider_id
        or published.provider_id != provider_id
        or validated.provider_id != provider_id
        or created.page_version_id != published.page_version_id
        or created.page_version_id != validated.page_version_id
        or created.journey_id != str(journey_id)
        or created.template_version != template_version
        or created.status is not ProviderPageStatus.GENERATED
        or published.status is not ProviderPageStatus.VALIDATING
        or validated.status is not ProviderPageStatus.READY
        or not validated.reachable
        or created.public_access
        or published.public_access
        or validated.public_access
        or not created.simulation
        or not published.simulation
        or created.content_hash != published.content_hash
        or created.content_hash != validated.content_hash
        or created.controlled_preview_ref != published.controlled_preview_ref
        or created.controlled_preview_ref != validation_ref
        or published.published_at < created.created_at
        or validated.validated_at < published.published_at
        or created.created_at > now + SANDBOX_PAGE_CLOCK_SKEW
        or published.published_at > now + SANDBOX_PAGE_CLOCK_SKEW
        or validated.validated_at > now + SANDBOX_PAGE_CLOCK_SKEW
    ):
        _fail("SANDBOX_PAGE_RESULT_DRIFT", "Catalog page create/publish/validate results drifted")
    return created.page_version_id, created.controlled_preview_ref


@transaction.atomic
def _commit_operation(
    *,
    organization_id: UUID,
    journey_id: UUID,
    claimed: _ClaimedPageOperation,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    created,
    published,
    validated,
    request_id: str,
) -> SandboxPageMaterializationResult:
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    now = timezone.now()
    _assert_mode_scope(scope)
    _assert_business_scope(scope, now=now)
    _assert_account_truth(scope, now=now)
    _assert_product_truth(scope)
    _assert_page_content(
        scope,
        approved_claim_refs=approved_claim_refs,
        page_modules=page_modules,
    )
    current_document = _request_document(
        scope,
        provider_binding_version=claimed.provider_binding_version,
        controlled_preview_origin=claimed.controlled_preview_origin,
        template_version=template_version,
        approved_claim_refs=approved_claim_refs,
        page_modules=page_modules,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
    )
    if canonical_sha256(current_document) != claimed.request_hash:
        _fail("SANDBOX_PAGE_INPUT_DRIFT", "Journey, product, account, or Claim input drifted")
    try:
        record = IdempotencyRecord.objects.select_for_update().get(
            organization_id=organization_id,
            idempotency_key=idempotency_key,
            logical_operation_id=f"sandbox-page:{journey_id}",
            action_version=action_version,
            operation_type=SANDBOX_PAGE_OPERATION,
        )
    except IdempotencyRecord.DoesNotExist as exc:
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_IDEMPOTENCY_DRIFT",
            "page materialization claim disappeared",
        ) from exc
    if record.request_hash != claimed.request_hash or record.started_at != claimed.claim_started_at:
        _fail("SANDBOX_PAGE_IDEMPOTENCY_DRIFT", "page materialization claim changed")
    if record.status == IdempotencyStatus.SUCCEEDED:
        replay = _replay_result(
            scope,
            record=record,
            provider_binding_version=claimed.provider_binding_version,
            template_version=template_version,
            approved_claim_refs=approved_claim_refs,
            now=now,
        )
        if (
            replay.provider_page_version_ref != created.page_version_id
            or replay.content_hash != created.content_hash
        ):
            _fail(
                "SANDBOX_PAGE_RESULT_DRIFT",
                "concurrent Provider result differs from the committed page",
            )
        return replay
    if record.status != IdempotencyStatus.IN_PROGRESS:
        _fail("SANDBOX_PAGE_IDEMPOTENCY_DRIFT", "page materialization claim is not active")
    if scope.journey.status != JourneyStatus.CHANNEL_READY:
        _fail(
            "SANDBOX_PAGE_JOURNEY_NOT_CHANNEL_READY",
            "Journey changed before the page could be committed",
        )
    if (
        scope.journey.personalized_page_version_id is not None
        or PersonalizedPageVersion.objects.filter(journey=scope.journey).exists()
    ):
        _fail("SANDBOX_PAGE_EXISTING_PAGE_CONFLICT", "Journey already owns another page")
    page_ref, preview_ref = _validate_provider_results(
        journey_id=scope.journey.id,
        provider_binding_version=claimed.provider_binding_version,
        template_version=template_version,
        now=now,
        created=created,
        published=published,
        validated=validated,
    )
    preview_url = _controlled_preview_url(claimed.controlled_preview_origin, preview_ref)
    expires_at = created.created_at + SANDBOX_PAGE_VALIDITY
    if expires_at <= now:
        _fail("SANDBOX_PAGE_RESULT_DRIFT", "Catalog page result is already expired")
    page = PersonalizedPageVersion(
        organization_id=organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=scope.binding.correlation_id,
        simulation=True,
        scenario_id=scope.scenario.id,
        journey=scope.journey,
        campaign=scope.campaign,
        product_snapshot=scope.product_snapshot,
        version=1,
        provider_binding_version=claimed.provider_binding_version,
        provider_page_version_ref=page_ref,
        template_version=template_version,
        approved_claim_refs=list(approved_claim_refs),
        content_ref=preview_url,
        content_hash=created.content_hash,
        public_access=False,
        token_digest="",
        status=PageStatus.READY,
        ready_at=validated.validated_at,
        expires_at=expires_at,
    )
    page.token_digest = _page_integrity_digest(page)
    page.save()
    transition = assert_journey_transition(
        scope.journey.status,
        JourneyStatus.PAGE_READY,
        reason_code=SANDBOX_PAGE_REASON_CODE,
    )
    before_version = scope.journey.version
    scope.journey.status = transition.target
    scope.journey.personalized_page_version = page
    scope.journey.delivery_readiness = DeliveryReadiness.NOT_READY
    scope.journey.version += 1
    scope.journey.save(
        update_fields=[
            "status",
            "personalized_page_version",
            "delivery_readiness",
            "version",
            "updated_at",
        ]
    )
    record.status = IdempotencyStatus.SUCCEEDED
    record.target_entity_id = page.id
    record.result_ref = f"personalized-page-version:{page.id}"
    record.error_code = ""
    record.completed_at = now
    record.save(
        update_fields=[
            "status",
            "target_entity_id",
            "result_ref",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        actor_type=ActorType.SYSTEM,
        actor_id="sandbox-page-materializer",
        action="prospect_journey.sandbox_page_materialized",
        entity_type="PersonalizedPageVersion",
        entity_id=page.id,
        before={},
        after={
            "journey_id": str(scope.journey.id),
            "provider_binding_version": claimed.provider_binding_version,
            "provider_page_version_ref": page.provider_page_version_ref,
            "content_hash": page.content_hash,
            "public_access": False,
        },
        request_id=request_id,
    )
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        actor_type=ActorType.SYSTEM,
        actor_id="sandbox-page-materializer",
        action="prospect_journey.transitioned",
        entity_type="ProspectJourney",
        entity_id=scope.journey.id,
        before={"status": transition.source, "version": before_version},
        after={
            "status": transition.target,
            "version": scope.journey.version,
            "reason_code": SANDBOX_PAGE_REASON_CODE,
        },
        request_id=request_id,
    )
    return SandboxPageMaterializationResult(
        journey_id=scope.journey.id,
        journey_status=scope.journey.status,
        page_version_id=page.id,
        provider_page_version_ref=page.provider_page_version_ref,
        content_ref=page.content_ref,
        content_hash=page.content_hash,
        created=True,
    )


@transaction.atomic
def _mark_failed(
    *,
    organization_id: UUID,
    idempotency_key: str,
    request_hash: str,
    claim_started_at: datetime,
    error_code: str,
) -> None:
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            idempotency_key=idempotency_key,
            operation_type=SANDBOX_PAGE_OPERATION,
            request_hash=request_hash,
            started_at=claim_started_at,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .first()
    )
    if record is None:
        return
    record.status = IdempotencyStatus.FAILED
    record.error_code = error_code[:120]
    record.completed_at = timezone.now()
    record.save(update_fields=["status", "error_code", "completed_at", "updated_at"])


def materialize_sandbox_page_ready(
    *,
    organization_id: UUID,
    journey_id: UUID,
    page_provider: ShowraPageProvider,
    controlled_preview_origin: str,
    template_version: str,
    approved_claim_refs: Sequence[str],
    page_modules: Sequence[PageModule],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    request_id: str = "",
) -> SandboxPageMaterializationResult:
    """Create and attach one controlled Catalog page to a SANDBOX Journey.

    The callable owns no retry loop.  Repeating the same logical operation and
    Idempotency-Key replays the committed row; concurrent callers observe an
    explicit in-progress result.  Catalog create uses a derived idempotency key,
    so a retry after a post-provider crash cannot create a second upstream page.
    """

    if not isinstance(organization_id, UUID) or not isinstance(journey_id, UUID):
        _fail("SANDBOX_PAGE_INPUT_INVALID", "organization_id and journey_id must be UUIDs")
    if (
        not isinstance(logical_operation_id, UUID)
        or not isinstance(action_version, int)
        or isinstance(action_version, bool)
    ):
        _fail("SANDBOX_PAGE_INPUT_INVALID", "logical operation and action version are invalid")
    if action_version != 1:
        _fail("SANDBOX_PAGE_INPUT_INVALID", "initial Journey page action_version must be 1")
    if not isinstance(request_id, str) or request_id != request_id.strip() or len(request_id) > 64:
        _fail("SANDBOX_PAGE_INPUT_INVALID", "request_id must be canonical and at most 64 chars")
    canonical_key = _canonical_identifier(idempotency_key, field_name="idempotency_key")
    canonical_template = _canonical_identifier(template_version, field_name="template_version")
    claims = _canonical_claim_refs(approved_claim_refs)
    modules = _canonical_modules(page_modules)
    origin = _canonical_preview_origin(controlled_preview_origin)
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
        page_modules=modules,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=canonical_key,
    )
    if claimed.replay is not None:
        return claimed.replay
    try:
        created = page_provider.create(claimed.request)
        published = page_provider.publish(created.page_version_id)
        validated = page_provider.validate(created.page_version_id)
        return _commit_operation(
            organization_id=organization_id,
            journey_id=journey_id,
            claimed=claimed,
            template_version=canonical_template,
            approved_claim_refs=claims,
            page_modules=modules,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=canonical_key,
            created=created,
            published=published,
            validated=validated,
            request_id=request_id,
        )
    except SandboxPageMaterializationError as exc:
        _mark_failed(
            organization_id=organization_id,
            idempotency_key=canonical_key,
            request_hash=claimed.request_hash,
            claim_started_at=claimed.claim_started_at,
            error_code=exc.reason_code,
        )
        raise
    except Exception as exc:
        provider_code = str(getattr(exc, "code", type(exc).__name__))
        _mark_failed(
            organization_id=organization_id,
            idempotency_key=canonical_key,
            request_hash=claimed.request_hash,
            claim_started_at=claimed.claim_started_at,
            error_code=provider_code,
        )
        raise SandboxPageMaterializationError(
            "SANDBOX_PAGE_PROVIDER_FAILED",
            f"Catalog page Provider failed closed ({provider_code})",
        ) from exc
