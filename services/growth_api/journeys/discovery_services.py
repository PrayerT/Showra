"""Search-provider to deterministic account-gate application for Slice 3."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from common.request_ids import bounded_request_id
from experiments.models import AutopilotCampaign
from providers.contracts import AccountSearchQuery, ExecutionMode, canonical_sha256
from providers.registry import ProviderRegistry

from .account_decisions import (
    AccountBusinessRole,
    AccountMatchScoreSignalsV1,
    AccountResearchEvidenceV1,
    AccountResearchInputV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
    evaluate_account_research,
)
from .contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from .models import EpistemicType, EvidenceScope, JourneyStatus, ProspectJourney
from .services import JourneyApplicationError, create_prospect_journey_from_decision


@dataclass(frozen=True, slots=True)
class DiscoveryBatchResult:
    journey_ids: tuple[UUID, ...]
    eligible_count: int
    excluded_count: int
    review_count: int
    provider_result_set_hash: str
    registry_hash: str


def _fail(code: str, message: str) -> None:
    raise JourneyApplicationError(code, message)


def _normalized_account_type(value: str) -> str:
    """Ignore formatting-only drift in human-facing account-type labels."""

    return "".join(value.split()).casefold()


def _claim_refs(campaign: AutopilotCampaign) -> tuple[str, ...]:
    refs = tuple(
        str(item.get("claim_id", "")).strip()
        for item in campaign.product_snapshot.approved_claims
        if isinstance(item, dict) and str(item.get("claim_id", "")).strip()
    )
    if not refs:
        _fail("PRODUCT_HAS_NO_APPROVED_CLAIMS", "campaign product has no approved claims")
    return tuple(sorted(set(refs)))


def _simulation_classifications(labels: tuple[str, ...]):
    label_set = set(labels)
    if "TECHNICAL_GATE_FAIL" in label_set:
        technical_fit = ApplicationTechnicalFit.INCOMPATIBLE
    elif "CRITICAL_GATE_UNKNOWN" in label_set:
        technical_fit = ApplicationTechnicalFit.UNKNOWN
    elif "EXPECTED_GATE_PASS" in label_set:
        technical_fit = ApplicationTechnicalFit.VERIFIED_COMPATIBLE
    else:
        _fail(
            "SIMULATION_ACCOUNT_LABEL_MISSING",
            "frozen account lacks a supported gate branch label",
        )
    return technical_fit


def _evidence_inputs(
    *,
    campaign: AutopilotCampaign,
    result,
    source_document,
    observed_at,
) -> tuple[EvidenceObjectInputV1, ...]:
    account_ref = source_document.source_ref
    product_ref = f"product-snapshot:{campaign.product_snapshot_id}:v1"
    mandate_ref = f"mandate:{campaign.mandate_id}:v{campaign.mandate_version}"
    mandate_scope = {
        "mandate_id": str(campaign.mandate_id),
        "version": campaign.mandate_version,
        "allowed_regions": campaign.mandate.allowed_regions,
        "blocked_regions": campaign.mandate.blocked_regions,
        "allowed_account_types": campaign.mandate.allowed_account_types,
        "allowed_channels": campaign.mandate.allowed_channels,
    }
    valid_until = observed_at + timedelta(days=30)
    common = {
        "source_type": "SIMULATION_FIXTURE",
        "source_tier": "SCENARIO",
        "provider_name": "simulation-search-v1",
        "provider_version": "provider-contract-v1",
        "fetched_at": observed_at,
        "observed_at": observed_at,
        "legal_basis": "SIMULATION_FIXTURE",
        "retention_policy": "SCENARIO_LIFETIME",
        "language": "zh-CN",
        "country": "CN",
        "valid_until": valid_until,
    }
    return (
        EvidenceObjectInputV1(
            evidence_ref=account_ref,
            scope=EvidenceScope.ENTITY_IDENTITY,
            source_url=f"simulation://accounts/{result.account_key}",
            canonical_url=f"simulation://accounts/{result.account_key}",
            external_source_id=result.result_ref,
            content_hash=source_document.content_hash,
            locator="frozen-account-document",
            excerpt=source_document.content,
            subject_entity_ref=f"account:{result.account_key}",
            predicate="account_research_fixture",
            object_value={"simulation": True, "legal_name": result.legal_name},
            epistemic_type=EpistemicType.SUPPORTED_INFERENCE,
            confidence=1.0,
            **common,
        ),
        EvidenceObjectInputV1(
            evidence_ref=product_ref,
            scope=EvidenceScope.PRODUCT_LINE,
            source_url=f"scenario://product-snapshots/{campaign.product_snapshot_id}",
            canonical_url=f"scenario://product-snapshots/{campaign.product_snapshot_id}",
            external_source_id=str(campaign.product_snapshot_id),
            content_hash=campaign.product_snapshot.content_hash,
            locator="frozen-product-snapshot",
            excerpt="Frozen simulation product identity and approved Claim set.",
            subject_entity_ref=f"product-snapshot:{campaign.product_snapshot_id}",
            predicate="product_family",
            object_value={
                "family": ProductFamily.SINTERED_GEAR,
                "claim_refs": _claim_refs(campaign),
            },
            epistemic_type=EpistemicType.VERIFIED_FACT,
            confidence=1.0,
            **common,
        ),
        EvidenceObjectInputV1(
            evidence_ref=mandate_ref,
            scope=EvidenceScope.DIRECT_CHAIN,
            source_url=f"scenario://growth-mandates/{campaign.mandate_id}",
            canonical_url=f"scenario://growth-mandates/{campaign.mandate_id}",
            external_source_id=str(campaign.mandate_id),
            content_hash=canonical_sha256(mandate_scope),
            locator="pinned-campaign-mandate",
            excerpt="Pinned DRY_RUN mandate scope.",
            subject_entity_ref=f"mandate:{campaign.mandate_id}",
            predicate="mandate_scope",
            object_value=mandate_scope,
            epistemic_type=EpistemicType.VERIFIED_FACT,
            confidence=1.0,
            **common,
        ),
    )


def discover_and_screen_simulation_accounts(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    registry: ProviderRegistry,
    search_provider_id: str,
    provider_scenario_id: str,
    operation_key: str,
) -> DiscoveryBatchResult:
    if registry.execution_mode is not ExecutionMode.DRY_RUN or registry.live_send_enabled:
        _fail("SEARCH_PROVIDER_MODE_MISMATCH", "Slice 3 discovery requires DRY_RUN registry")
    snapshot = registry.snapshot()
    if not snapshot.sealed:
        _fail("PROVIDER_REGISTRY_NOT_SEALED", "provider registry must be sealed before use")
    try:
        campaign = AutopilotCampaign.objects.select_related(
            "mandate",
            "hypothesis",
            "product_snapshot",
            "scenario",
        ).get(id=campaign_id, organization_id=organization_id)
    except AutopilotCampaign.DoesNotExist:
        _fail("CAMPAIGN_NOT_FOUND", "campaign was not found in the organization")
    if not campaign.simulation or campaign.execution_mode != "DRY_RUN":
        _fail("CAMPAIGN_MODE_MISMATCH", "discovery supports DRY_RUN simulation campaigns only")
    if campaign.target_count < 8:
        _fail("CAMPAIGN_TARGET_TOO_SMALL", "frozen Slice 3 batch requires eight accounts")
    mandate_account_types = {
        _normalized_account_type(value) for value in campaign.mandate.allowed_account_types
    }
    if (
        "CN-JS" not in campaign.mandate.allowed_regions
        or "CN-JS" in campaign.mandate.blocked_regions
        or _normalized_account_type("电动工具 OEM") not in mandate_account_types
        or "CORPORATE_EMAIL" not in campaign.mandate.allowed_channels
    ):
        _fail(
            "MANDATE_ACCOUNT_BATCH_OUT_OF_SCOPE",
            "frozen account batch is outside the pinned mandate",
        )

    provider = registry.search(search_provider_id)
    capabilities = provider.capabilities()
    query = AccountSearchQuery(
        query_id=operation_key,
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=provider_scenario_id,
        geographic_region="CN-JS",
        target_account_type="电动工具 OEM",
        downstream_industry="电动工具",
        keywords=("粉末冶金", "齿轮", "电动工具"),
        limit=8,
    )
    page = provider.search(query)
    if page.next_cursor is not None or len(page.results) != 8:
        _fail("FROZEN_ACCOUNT_BATCH_MISMATCH", "Slice 3 search must return exactly eight accounts")

    observed_at = min(
        source_ref.captured_at for result in page.results for source_ref in result.source_refs
    )
    journey_ids: list[UUID] = []
    for result in page.results:
        source = provider.fetch(result)
        fixture = next(
            (
                line.removeprefix("stable_labels=").removesuffix(".")
                for line in source.content.split("; ")
                if line.startswith("stable_labels=")
            ),
            "",
        )
        labels = tuple(sorted(item for item in fixture.split(",") if item))
        technical_fit = _simulation_classifications(labels)
        evidence = _evidence_inputs(
            campaign=campaign,
            result=result,
            source_document=source,
            observed_at=observed_at,
        )
        evidence_refs = {item.evidence_ref for item in evidence}
        account_ref = source.source_ref
        product_ref = f"product-snapshot:{campaign.product_snapshot_id}:v1"
        mandate_ref = f"mandate:{campaign.mandate_id}:v{campaign.mandate_version}"
        research_input = AccountResearchInputV1(
            account_ref=f"account:{result.account_key}",
            product_market_hypothesis_ref=(
                f"hypothesis:{campaign.hypothesis_id}:v{campaign.hypothesis.version}"
            ),
            product_family=ProductFamily.SINTERED_GEAR,
            entity_identity_status=EntityIdentityStatus.VERIFIED_ACTIVE,
            account_business_role=AccountBusinessRole.MANUFACTURER,
            procurement_relationship=ProcurementRelationship.VERIFIED_EXTERNAL_BUYER,
            application_technical_fit=technical_fit,
            account_region=result.geographic_region,
            allowed_regions=("CN-JS",),
            blocked_regions=(),
            account_type=CanonicalAccountType.POWER_TOOL_OEM,
            allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
            exclusion_classification=ExclusionClassification.CLEAR,
            evidence=AccountResearchEvidenceV1(
                entity_identity=(account_ref,),
                product_family=(product_ref,),
                direct_procurement_chain=(account_ref,),
                application_technical_fit=(account_ref,),
                region=(account_ref,),
                account_type=(account_ref,),
                exclusion=(account_ref,),
                mandate_scope=(mandate_ref,),
            ),
            score_signals=AccountMatchScoreSignalsV1(
                product_fit=30,
                demand_signal=20,
                signal_freshness=10,
                account_value=8,
                reachability=8,
            ),
        )
        decision = evaluate_account_research(research_input)
        if not set(decision.evidence_refs).issubset(evidence_refs):
            _fail("ACCOUNT_EVIDENCE_LINEAGE_MISMATCH", "gate evidence is incomplete")
        created = create_prospect_journey_from_decision(
            organization_id=organization_id,
            campaign_id=campaign_id,
            account=JourneyAccountInputV1(
                normalized_account_key=result.account_key,
                legal_entity_key=f"SIMULATION:{result.account_key}",
                legal_name=result.legal_name,
                geographic_region=result.geographic_region,
                account_type=result.account_type,
                downstream_industry=result.downstream_industry,
                website=result.website,
                provider_result_ref=result.result_ref,
                provider_version=capabilities.descriptor.provider_version,
                discovered_at=observed_at,
                source_labels=labels,
            ),
            decision=decision,
            evidence=evidence,
            request_id=bounded_request_id(f"{operation_key}:{result.account_key}"),
        )
        journey_ids.append(created.journey_id)

    journeys = ProspectJourney.objects.filter(id__in=journey_ids)
    return DiscoveryBatchResult(
        journey_ids=tuple(sorted(journey_ids, key=str)),
        eligible_count=journeys.filter(status=JourneyStatus.ELIGIBLE).count(),
        excluded_count=journeys.filter(status=JourneyStatus.EXCLUDED).count(),
        review_count=journeys.filter(status=JourneyStatus.REVIEW).count(),
        provider_result_set_hash=page.result_set_hash,
        registry_hash=snapshot.content_hash,
    )
