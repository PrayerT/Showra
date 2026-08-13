"""Django projection and proposal ledger for LIVE page-content research.

The module has no Catalog ORM or page-provider dependency.  It reads only the
immutable Growth ``ProductSnapshot`` copied through the versioned Catalog HTTP
contract, gives one bounded ``CONTENT_SPECIALIST`` WorkItem a safe truth
projection, and records a proposal against the frozen ``ProspectJourney``
version.  Page creation is a separate application service.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlparse

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from journeys.canonical_mandate_evidence import (
    is_exact_current_mandate_scope_evidence_v1,
)
from journeys.contracts import JourneyAccountInputV1
from journeys.models import (
    DeliveryReadiness,
    EpistemicType,
    EvidenceObject,
    GateOutcome,
    GateResult,
    JourneyStatus,
    ProspectJourney,
)
from portfolio.contracts import (
    recompute_product_snapshot_content_hash,
    validate_catalog_product_snapshot,
)
from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .live_page_content_contracts import (
    CTA_CAPABILITY_BY_INTENT_V1,
    ApprovedLandingClaimProjectionV1,
    ContentResearchInputV1,
    LandingCTAIntentV1,
    LandingSemanticProposalV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from .live_page_content_runtime_contracts import (
    LandingProposalApplicationReceiptV1,
    LandingProposalWriteV1,
    LivePageContentRunInputV1,
    LivePageContentRunPreparationV1,
    canonical_live_page_content_runtime_hash,
)
from .live_research_agent_contracts import LiveResearchAgentLineageV2
from .portfolio_django_port import mandate_content_hash

LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1 = "showra.growth.live-page-content-ledger.v1"
LIVE_PAGE_CONTENT_INPUT_USAGE_KEY_V1 = "live_page_content_research_input_v1"
LIVE_PAGE_CONTENT_PROPOSAL_USAGE_KEY_V1 = "live_page_content_proposals_v1"
LIVE_PAGE_CONTENT_WORK_TYPE_V1 = "LIVE_PAGE_CONTENT_RESEARCH"
LIVE_PAGE_CONTENT_ARTIFACT_TYPE_V1 = "LANDING_SEMANTIC_PROPOSAL"
LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1 = "showra.growth.landing-semantic-proposal.v1"
LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1 = "LANDING_SEMANTIC_PROPOSAL_RECORDED"
LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1 = "live-page-content-application-service-v1"
LIVE_PAGE_CONTENT_POLICY_V1 = "live-page-content-application-policy-v1"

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
_IDENTITY_AND_DIRECT_GATES = frozenset({"ENTITY_IDENTITY", "DIRECT_PROCUREMENT_CHAIN"})
_MANDATE_SCOPE_GATES = frozenset({"REGION", "ACCOUNT_TYPE", "EXCLUSION"})
_LIVE_EXECUTION_PROFILES = frozenset(
    {
        ExecutionProfile.LIVE_SHADOW,
        ExecutionProfile.LIVE_CANARY,
        ExecutionProfile.LIVE_ACTIVE,
    }
)
_PUBLIC_OR_AUTHORIZED = frozenset({"PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL"})
_SAFE_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_REASON = re.compile(r"^[A-Z][A-Z0-9_]{0,119}$")
_CTA_MAP = {
    "DRAWING_UPLOAD": LandingCTAIntentV1.DRAWING_REVIEW,
    "INQUIRY_SUBMISSION": LandingCTAIntentV1.TECHNICAL_REQUIREMENTS,
    "SAMPLE_REQUEST": LandingCTAIntentV1.SAMPLE_REQUEST,
    "SPEC_SELECTION": LandingCTAIntentV1.TECHNICAL_REQUIREMENTS,
    "TECHNICAL_CONFIRMATION": LandingCTAIntentV1.TECHNICAL_REQUIREMENTS,
}


class LivePageContentDjangoPortError(ValueError):
    """Fail-closed error carrying a stable machine-readable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise LivePageContentDjangoPortError(reason_code, message)


@dataclass(frozen=True, slots=True)
class _LockedScope:
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    campaign: AutopilotCampaign
    hypothesis: ProductMarketHypothesis
    product: ProductSnapshot
    assessment: ProductPromotionAssessment
    source_team_run: TeamRun
    journey: ProspectJourney
    evidence: tuple[EvidenceObject, ...]
    gates: tuple[GateResult, ...]


def _raw_hash(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        _fail("LIVE_PAGE_CONTENT_HASH_INVALID", f"{field} is not a SHA-256 value")
    raw = value[7:] if value.startswith("sha256:") else value
    if re.fullmatch(r"[a-f0-9]{64}", raw) is None:
        _fail("LIVE_PAGE_CONTENT_HASH_INVALID", f"{field} is not a SHA-256 value")
    return raw


def _safe_ref(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} is not text")
    normalized = value.strip()
    if normalized != value or _SAFE_REFERENCE.fullmatch(normalized) is None:
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} is not a stable reference")
    return normalized


def _uuid_from_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} has an invalid prefix")
    try:
        return uuid.UUID(value[len(marker) :])
    except (AttributeError, TypeError, ValueError) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_REFERENCE_INVALID",
            f"{field} does not contain a UUID",
        ) from exc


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


def _lock_scope(*, organization_id: uuid.UUID, journey_id: uuid.UUID) -> _LockedScope:
    base = (
        ProspectJourney.objects.filter(id=journey_id, organization_id=organization_id)
        .values(
            "runtime_binding_id",
            "mandate_id",
            "campaign_id",
            "hypothesis_id",
            "product_snapshot_id",
        )
        .first()
    )
    if base is None:
        _fail("LIVE_PAGE_CONTENT_SCOPE_NOT_FOUND", "Journey is unavailable in this organization")
    try:
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=base["runtime_binding_id"], organization_id=organization_id
        )
        team = CompanyGrowthTeam.objects.select_for_update().get(
            id=binding.team_id, organization_id=organization_id
        )
        mandate = GrowthMandate.objects.select_for_update().get(
            id=base["mandate_id"],
            organization_id=organization_id,
            company_growth_team=team,
        )
        campaign = AutopilotCampaign.objects.select_for_update().get(
            id=base["campaign_id"], organization_id=organization_id, team=team
        )
        hypothesis = ProductMarketHypothesis.objects.select_for_update().get(
            id=base["hypothesis_id"], organization_id=organization_id, team=team
        )
        product = ProductSnapshot.objects.select_for_update().get(
            id=base["product_snapshot_id"], organization_id=organization_id
        )
        assessment = ProductPromotionAssessment.objects.select_for_update().get(
            id=hypothesis.product_promotion_assessment_id,
            organization_id=organization_id,
        )
        source_team_run = TeamRun.objects.select_for_update().get(
            id=assessment.team_run_id,
            organization_id=organization_id,
        )
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
            campaign=campaign,
        )
    except (
        TeamRuntimeBinding.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        ProductSnapshot.DoesNotExist,
        ProductPromotionAssessment.DoesNotExist,
        TeamRun.DoesNotExist,
        ProspectJourney.DoesNotExist,
    ) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_SCOPE_NOT_FOUND",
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
        campaign=campaign,
        hypothesis=hypothesis,
        product=product,
        assessment=assessment,
        source_team_run=source_team_run,
        journey=journey,
        evidence=evidence,
        gates=gates,
    )


def _account(scope: _LockedScope) -> JourneyAccountInputV1:
    try:
        return JourneyAccountInputV1.model_validate(scope.journey.account_profile)
    except (PydanticValidationError, TypeError, ValueError) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_ACCOUNT_INVALID",
            "Journey account profile does not match the frozen account contract",
        ) from exc


def _assert_scope(scope: _LockedScope, *, now) -> JourneyAccountInputV1:
    journey = scope.journey
    mode_rows = (
        scope.binding,
        scope.campaign,
        scope.hypothesis,
        scope.product,
        scope.assessment,
        scope.source_team_run,
        journey,
        *scope.evidence,
        *scope.gates,
    )
    if journey.execution_mode != ExecutionMode.LIVE or journey.simulation:
        _fail("LIVE_PAGE_CONTENT_MODE_INVALID", "Journey must be LIVE and non-simulated")
    if any(
        row.organization_id != journey.organization_id
        or row.execution_mode != ExecutionMode.LIVE
        or row.simulation
        or row.scenario_id is not None
        or row.correlation_id != scope.binding.correlation_id
        for row in mode_rows
    ):
        _fail("LIVE_PAGE_CONTENT_MODE_INVALID", "lineage crossed its LIVE execution context")
    if (
        scope.binding.execution_profile not in _LIVE_EXECUTION_PROFILES
        or scope.binding.desired_state != RuntimeDesiredState.RUNNING
        or scope.binding.observed_state != RuntimeObservedState.RUNNING
        or scope.team.status != TeamStatus.ACTIVE
        or scope.team.active_runtime_binding_id != scope.binding.id
    ):
        _fail("LIVE_PAGE_CONTENT_RUNTIME_INACTIVE", "runtime binding is not active")
    mandate = scope.mandate
    product_id = str(scope.product.catalog_product_id)
    if (
        mandate.execution_mode != ExecutionMode.LIVE
        or mandate.status != MandateStatus.ACTIVE
        or mandate.company_growth_team_id != scope.team.id
        or mandate.version != journey.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or product_id in {str(value) for value in mandate.excluded_product_ids}
        or (
            mandate.allowed_product_ids is not None
            and product_id not in {str(value) for value in mandate.allowed_product_ids}
        )
        or not isinstance(mandate.allowed_claim_policy, Mapping)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail("LIVE_PAGE_CONTENT_MANDATE_INVALID", "Journey is outside the active Mandate")
    campaign = scope.campaign
    hypothesis = scope.hypothesis
    binding = scope.binding
    if (
        campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != scope.product.id
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
        or journey.campaign_id != campaign.id
        or journey.mandate_id != mandate.id
        or journey.hypothesis_id != hypothesis.id
        or journey.product_snapshot_id != scope.product.id
        or journey.runtime_binding_id != binding.id
        or journey.activation_epoch != binding.activation_epoch
        or journey.binding_generation != binding.generation
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or hypothesis.mandate_id != mandate.id
        or hypothesis.product_snapshot_id != scope.product.id
        or hypothesis.product_promotion_assessment_id != scope.assessment.id
        or hypothesis.status
        not in {
            ProductMarketHypothesisStatus.SELECTED,
            ProductMarketHypothesisStatus.TESTING,
            ProductMarketHypothesisStatus.VALIDATED,
        }
        or bool(hypothesis.stale_reason_codes)
    ):
        _fail("LIVE_PAGE_CONTENT_LINEAGE_INVALID", "Campaign/Journey lineage is stale")
    if (
        journey.status != JourneyStatus.ELIGIBLE
        or journey.account_gate_status != GateOutcome.PASS
        or journey.delivery_readiness != DeliveryReadiness.NOT_READY
        or not journey.legal_entity_key
        or "UNVERIFIED" in journey.legal_entity_key.upper()
    ):
        _fail("LIVE_PAGE_CONTENT_JOURNEY_INELIGIBLE", "Journey is not untouched ELIGIBLE")
    try:
        scope.product.full_clean()
        scope.assessment.full_clean()
        catalog_document = validate_catalog_product_snapshot(scope.product.catalog_source_document)
        catalog_hash = recompute_product_snapshot_content_hash(
            scope.product.catalog_source_document
        )
    except (DjangoValidationError, PydanticValidationError, TypeError, ValueError) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_PRODUCT_TRUTH_INVALID",
            "Growth ProductSnapshot no longer validates against its Catalog contract",
        ) from exc
    if (
        scope.product.simulation_override_id is not None
        or scope.product.content_hash != scope.product.catalog_content_hash
        or catalog_hash != scope.product.catalog_content_hash
        or catalog_document.content_hash != scope.product.catalog_content_hash
        or scope.product.publication_status != "PUBLISHED"
        or scope.assessment.status != ProductPromotionStatus.READY
        or scope.assessment.rule_bundle_version != "STRICT_V2"
        or scope.assessment.product_snapshot_id != scope.product.id
        or scope.assessment.mandate_id != mandate.id
        or scope.assessment.mandate_version != mandate.version
        or scope.assessment.team_run_id != scope.source_team_run.id
    ):
        _fail(
            "LIVE_PAGE_CONTENT_PRODUCT_TRUTH_INVALID",
            "content research requires unmodified STRICT_V2 READY Catalog truth",
        )
    account = _account(scope)
    if (
        account.normalized_account_key != journey.normalized_account_key
        or account.legal_entity_key != journey.legal_entity_key
        or account.account_type != journey.account_type
        or not _safe_public_url(account.website)
        or any(
            "SIMULATION" in value.upper() or "UNVERIFIED" in value.upper()
            for value in account.source_labels
        )
    ):
        _fail("LIVE_PAGE_CONTENT_ACCOUNT_INVALID", "Journey account truth is not verified")
    if (
        account.account_type not in set(mandate.allowed_account_types)
        or account.geographic_region not in set(mandate.allowed_regions)
        or account.geographic_region in set(mandate.blocked_regions)
    ):
        _fail("LIVE_PAGE_CONTENT_MANDATE_INVALID", "account is outside Mandate scope")
    _qualification_document(scope, now=now)
    return account


def _qualification_document(scope: _LockedScope, *, now) -> dict[str, object]:
    codes = frozenset(item.gate_code for item in scope.gates)
    if (
        codes != _STANDARD_ACCOUNT_GATES
        or len(scope.gates) != len(codes)
        or any(not item.critical or item.outcome != GateOutcome.PASS for item in scope.gates)
        or len({item.input_hash for item in scope.gates}) != 1
        or len({item.rule_version for item in scope.gates}) != 1
        or any(not item.evidence_refs or item.contrary_evidence_refs for item in scope.gates)
    ):
        _fail(
            "LIVE_PAGE_CONTENT_ACCOUNT_GATES_INVALID",
            "exactly the standard six critical account gates must PASS",
        )
    evidence_by_ref = {item.evidence_ref: item for item in scope.evidence}
    used_refs = tuple(sorted({str(ref) for gate in scope.gates for ref in gate.evidence_refs}))
    if not used_refs or any(ref not in evidence_by_ref for ref in used_refs):
        _fail("LIVE_PAGE_CONTENT_EVIDENCE_INVALID", "gate evidence is incomplete")
    used_evidence = tuple(evidence_by_ref[ref] for ref in used_refs)
    if any(
        not (
            item.legal_basis in _PUBLIC_OR_AUTHORIZED
            or is_exact_current_mandate_scope_evidence_v1(item, scope.mandate)
        )
        or item.source_type.upper() == "SIMULATION_FIXTURE"
        or "SIMULATION" in item.provider_name.upper()
        or not _safe_public_url(item.source_url)
        or not _safe_public_url(item.canonical_url)
        or (isinstance(item.object_value, Mapping) and item.object_value.get("simulation"))
        or item.epistemic_type
        not in {EpistemicType.VERIFIED_FACT, EpistemicType.SUPPORTED_INFERENCE}
        or (item.valid_until is not None and item.valid_until <= now)
        for item in used_evidence
    ):
        _fail("LIVE_PAGE_CONTENT_EVIDENCE_INVALID", "gate evidence is unsafe or stale")
    mandate_evidence_refs = {
        item.evidence_ref
        for item in used_evidence
        if is_exact_current_mandate_scope_evidence_v1(item, scope.mandate)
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
                    "LIVE_PAGE_CONTENT_EVIDENCE_INVALID",
                    "Mandate authority may support only policy gates with enterprise facts",
                )
    for gate in scope.gates:
        if gate.gate_code in _IDENTITY_AND_DIRECT_GATES and any(
            evidence_by_ref[str(ref)].epistemic_type != EpistemicType.VERIFIED_FACT
            for ref in gate.evidence_refs
        ):
            _fail(
                "LIVE_PAGE_CONTENT_EVIDENCE_INVALID",
                "identity and direct procurement gates require verified facts",
            )
    return {
        "journey_ref": f"prospect-journey:{scope.journey.id}",
        "journey_version": scope.journey.version,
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
            for item in used_evidence
        ],
    }


def _journey_content_hash(journey: ProspectJourney) -> str:
    return canonical_live_page_content_hash(
        {
            "id": str(journey.id),
            "organization_id": str(journey.organization_id),
            "version": journey.version,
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


def _run_input(scope: _LockedScope) -> LivePageContentRunInputV1:
    journey_hash = _journey_content_hash(scope.journey)
    qualification = _qualification_document(scope, now=timezone.now())
    qualification_hash = canonical_live_page_content_hash(qualification)
    workflow_id = (
        f"live-page-content:{scope.journey.organization_id}:{scope.journey.id}:"
        f"v{scope.journey.version}"
    )
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, workflow_id)
    work_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:content-specialist")
    return LivePageContentRunInputV1(
        organization_id=f"organization:{scope.journey.organization_id}",
        team_id=f"company-growth-team:{scope.team.id}",
        runtime_binding_id=f"runtime-binding:{scope.binding.id}",
        team_run_id=f"team-run:{run_id}",
        work_item_ref=f"team-work-item:{work_item_id}",
        workflow_id=workflow_id,
        activation_epoch=scope.binding.activation_epoch,
        binding_generation=scope.binding.generation,
        mandate_ref=f"growth-mandate:{scope.mandate.id}:v{scope.mandate.version}",
        mandate_version=scope.mandate.version,
        mandate_content_hash=mandate_content_hash(scope.mandate),
        journey_ref=f"prospect-journey:{scope.journey.id}",
        journey_version=scope.journey.version,
        journey_content_hash=journey_hash,
        qualification_snapshot_ref=(
            f"journey-qualification:{scope.journey.id}:v{scope.journey.version}"
        ),
        qualification_snapshot_hash=qualification_hash,
        catalog_product_ref=f"catalog-product:{scope.product.catalog_product_id}",
        product_snapshot_ref=f"product-snapshot:{scope.product.id}",
        product_snapshot_hash=_raw_hash(scope.product.content_hash, field="product.content_hash"),
        promotion_assessment_ref=f"product-promotion-assessment:{scope.assessment.id}",
        promotion_assessment_hash=_raw_hash(
            scope.assessment.content_hash,
            field="assessment.content_hash",
        ),
    )


def _assert_run_input_matches_scope(
    run_input: LivePageContentRunInputV1,
    scope: _LockedScope,
) -> None:
    expected = _run_input(scope)
    if expected != run_input:
        _fail("LIVE_PAGE_CONTENT_RUN_STALE", "run input no longer matches the frozen Journey")


@transaction.atomic
def prepare_live_page_content_run(
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
) -> LivePageContentRunPreparationV1:
    """Create one stable ContentSpecialist TeamRun for an eligible LIVE Journey."""

    if not isinstance(organization_id, uuid.UUID) or not isinstance(journey_id, uuid.UUID):
        _fail("LIVE_PAGE_CONTENT_INPUT_INVALID", "organization_id and journey_id must be UUIDs")
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    _assert_scope(scope, now=timezone.now())
    run_input = _run_input(scope)
    run_id = _uuid_from_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_from_ref(
        run_input.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    now = timezone.now()
    usage = {
        "schema_version": LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
        "run_input": run_input.model_dump(mode="json"),
        LIVE_PAGE_CONTENT_PROPOSAL_USAGE_KEY_V1: {},
    }
    team_run = TeamRun.objects.select_for_update().filter(id=run_id).first()
    workflow_owner = (
        TeamRun.objects.select_for_update().filter(child_workflow_id=run_input.workflow_id).first()
    )
    if workflow_owner is not None and workflow_owner.id != run_id:
        _fail("LIVE_PAGE_CONTENT_IDEMPOTENCY_CONFLICT", "workflow ID is owned by another run")
    created = team_run is None
    if team_run is None:
        team_run = TeamRun(
            id=run_id,
            organization=scope.journey.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=scope.binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team=scope.team,
            runtime_binding=scope.binding,
            trigger_type=TeamRunTriggerType.SCHEDULED,
            mandate=scope.mandate,
            mandate_version=scope.mandate.version,
            portfolio_snapshot_id=scope.product.portfolio_snapshot_id,
            input_cursor=run_input.journey_ref,
            limits={
                "deadline_seconds": run_input.deadline_seconds,
                "model_request_limit": run_input.model_request_limit,
                "research_provider_call_limit": run_input.research_provider_call_limit,
                "page_provider_call_limit": run_input.page_provider_call_limit,
                "provider_send_limit": run_input.provider_send_limit,
                "customer_side_effect_limit": run_input.customer_side_effect_limit,
            },
            status=TeamRunStatus.QUEUED,
            child_workflow_id=run_input.workflow_id,
            usage=usage,
            result_refs=[],
            deadline_at=now + timedelta(seconds=run_input.deadline_seconds),
        )
        team_run.full_clean()
        team_run.save()
    elif any(
        (
            team_run.organization_id != organization_id,
            team_run.team_id != scope.team.id,
            team_run.runtime_binding_id != scope.binding.id,
            team_run.mandate_id != scope.mandate.id,
            team_run.mandate_version != scope.mandate.version,
            team_run.execution_mode != ExecutionMode.LIVE,
            team_run.simulation,
            team_run.scenario_id is not None,
            team_run.correlation_id != scope.binding.correlation_id,
            team_run.child_workflow_id != run_input.workflow_id,
            team_run.input_cursor != run_input.journey_ref,
            team_run.usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
            team_run.usage.get("run_input") != run_input.model_dump(mode="json"),
        )
    ):
        _fail("LIVE_PAGE_CONTENT_IDEMPOTENCY_CONFLICT", "persisted TeamRun scope drifted")
    work_item = TeamWorkItem.objects.select_for_update().filter(id=work_item_id).first()
    expected_refs = [
        run_input.mandate_ref,
        run_input.journey_ref,
        run_input.qualification_snapshot_ref,
        run_input.product_snapshot_ref,
        run_input.promotion_assessment_ref,
    ]
    expected_key = f"live-page-content:{scope.journey.id}:v{scope.journey.version}"
    if work_item is None:
        work_item = TeamWorkItem(
            id=work_item_id,
            organization=scope.journey.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=scope.binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=team_run,
            assigned_role=AgentRole.CONTENT_SPECIALIST,
            work_type=LIVE_PAGE_CONTENT_WORK_TYPE_V1,
            subject_type="PROSPECT_JOURNEY",
            subject_id=scope.journey.id,
            input_refs=expected_refs,
            required_artifact_schema={"schema_version": LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1},
            idempotency_key=expected_key,
            priority=1,
            status=TeamWorkItemStatus.QUEUED,
            attempt_count=0,
            max_attempts=1,
            not_before=now,
            deadline_at=team_run.deadline_at,
            agent_definition_version="live-page-content-specialist-v1",
            prompt_version=run_input.prompt_bundle_version,
            model_snapshot=run_input.model_bundle_version,
            toolset_version=run_input.toolset_version,
            output_artifact_ids=[],
        )
        work_item.full_clean()
        work_item.save()
    elif any(
        (
            work_item.organization_id != organization_id,
            work_item.team_run_id != team_run.id,
            work_item.assigned_role != AgentRole.CONTENT_SPECIALIST,
            work_item.work_type != LIVE_PAGE_CONTENT_WORK_TYPE_V1,
            work_item.subject_type != "PROSPECT_JOURNEY",
            work_item.subject_id != scope.journey.id,
            work_item.input_refs != expected_refs,
            work_item.idempotency_key != expected_key,
            work_item.prompt_version != run_input.prompt_bundle_version,
            work_item.model_snapshot != run_input.model_bundle_version,
            work_item.toolset_version != run_input.toolset_version,
        )
    ):
        _fail("LIVE_PAGE_CONTENT_IDEMPOTENCY_CONFLICT", "persisted WorkItem scope drifted")
    if team_run.work_items.count() != 1:
        _fail("LIVE_PAGE_CONTENT_WORK_ITEM_INVALID", "content TeamRun must have one WorkItem")
    return LivePageContentRunPreparationV1(run_input=run_input, created=created)


def _bounded_unique_texts(
    values: Iterable[object],
    *,
    limit: int,
    field: str,
) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if not isinstance(value, str):
            _fail("LIVE_PAGE_CONTENT_PROJECTION_INVALID", f"{field} is not text")
        normalized = value.strip()
        if not normalized or len(normalized) > 240:
            _fail("LIVE_PAGE_CONTENT_PROJECTION_INVALID", f"{field} is out of bounds")
        if normalized not in result:
            result.append(normalized)
        if len(result) == limit:
            break
    return tuple(result)


def _application_knowledge(product: ProductSnapshot) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(product.applications, list):
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "product applications are malformed")
    verified: list[object] = []
    inferred: list[object] = []
    for item in product.applications:
        if not isinstance(item, Mapping):
            _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "product application is malformed")
        if item.get("epistemic_type") == "VERIFIED_FACT":
            verified.append(item.get("value"))
        elif item.get("epistemic_type") == "SUPPORTED_INFERENCE":
            inferred.append(item.get("value"))
        else:
            _fail(
                "LIVE_PAGE_CONTENT_PRODUCT_INVALID",
                "READY application contains an unapproved epistemic type",
            )
    verified_values = _bounded_unique_texts(
        verified,
        limit=8,
        field="verified application",
    )
    remaining = 8 - len(verified_values)
    inferred_values = (
        _bounded_unique_texts(inferred, limit=remaining, field="supported application")
        if remaining
        else ()
    )
    if not verified_values and not inferred_values:
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "READY product has no application truth")
    return verified_values, inferred_values


def _typed_product_knowledge(
    values: object,
    *,
    field: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(values, list):
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", f"{field} is malformed")
    verified: list[str] = []
    inferred: list[str] = []
    for item in values:
        if not isinstance(item, Mapping):
            _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", f"{field} entry is malformed")
        key = item.get("key")
        value = item.get("value")
        if (
            not isinstance(key, str)
            or not key.strip()
            or not isinstance(value, (str, int, float, bool))
        ):
            _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", f"{field} value is malformed")
        text = f"{key.strip()}: {value}"
        if item.get("epistemic_type") == "VERIFIED_FACT":
            verified.append(text)
        elif item.get("epistemic_type") == "SUPPORTED_INFERENCE":
            inferred.append(text)
        else:
            _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", f"{field} epistemic type is unsafe")
    return (
        _bounded_unique_texts(verified, limit=8, field=f"verified {field}"),
        _bounded_unique_texts(inferred, limit=8, field=f"supported {field}"),
    )


def _commercial_constraint_codes(product: ProductSnapshot) -> tuple[str, ...]:
    value = product.commercial_constraints
    if not isinstance(value, Mapping):
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "commercial constraints are malformed")
    codes: list[str] = []
    if value.get("constraints_known") is True:
        codes.append("COMMERCIAL_CONSTRAINTS_KNOWN")
    if value.get("allowed_regions"):
        codes.append("ALLOWED_REGIONS_DECLARED")
    if value.get("moq") is not None:
        codes.append("MOQ_DECLARED")
    if value.get("lead_time_days") is not None:
        codes.append("LEAD_TIME_DECLARED")
    return tuple(codes[:8])


def _capacity_status(product: ProductSnapshot) -> ProductCapacityStatusV1:
    value = product.capacity_snapshot
    status = value.get("status") if isinstance(value, Mapping) else None
    if status == "AVAILABLE":
        return ProductCapacityStatusV1.VERIFIED_AVAILABLE
    if status == "CONSTRAINED":
        return ProductCapacityStatusV1.VERIFIED_CONSTRAINED
    return ProductCapacityStatusV1.UNKNOWN


def _certification_facts(product: ProductSnapshot) -> tuple[str, ...]:
    value = product.certification_snapshot
    if not isinstance(value, Mapping) or value.get("scope_known") is not True:
        return ()
    facts = ["Certification scope is known"]
    certifications = value.get("certifications")
    if isinstance(certifications, list):
        for item in certifications:
            if isinstance(item, str) and item.strip():
                facts.append(f"Certification: {item.strip()}")
            elif isinstance(item, Mapping):
                name = item.get("name") or item.get("code")
                if isinstance(name, str) and name.strip():
                    facts.append(f"Certification: {name.strip()}")
    return _bounded_unique_texts(facts, limit=8, field="certification fact")


def _claim_cards(
    product: ProductSnapshot,
    *,
    account_evidence_budget: int = 1,
) -> tuple[ApprovedLandingClaimProjectionV1, ...]:
    if not isinstance(product.approved_claims, list) or not isinstance(product.evidence_refs, list):
        _fail("LIVE_PAGE_CONTENT_CLAIM_INVALID", "product Claim projection is malformed")
    product_evidence = {
        _safe_ref(item.get("evidence_id"), field="product evidence ID")
        for item in product.evidence_refs
        if isinstance(item, Mapping)
    }
    candidates: list[tuple[str, str, tuple[str, ...], str]] = []
    for item in product.approved_claims:
        if not isinstance(item, Mapping) or item.get("approval_scope") != "OUTBOUND":
            continue
        claim_ref = _safe_ref(item.get("claim_id"), field="Claim ID")
        text = item.get("text")
        evidence_ids = item.get("evidence_ids")
        if not isinstance(text, str) or not text.strip() or not isinstance(evidence_ids, list):
            _fail("LIVE_PAGE_CONTENT_CLAIM_INVALID", "OUTBOUND Claim is malformed")
        normalized_text = text.strip()
        refs = tuple(_safe_ref(value, field="Claim evidence ID") for value in evidence_ids)
        if not refs or len(refs) != len(set(refs)) or not set(refs).issubset(product_evidence):
            _fail("LIVE_PAGE_CONTENT_CLAIM_INVALID", "Claim evidence is outside ProductSnapshot")
        claim_hash = canonical_live_page_content_hash(
            {"claim_ref": claim_ref, "text": normalized_text, "evidence_refs": refs}
        )
        candidates.append((claim_ref, normalized_text, refs, claim_hash))
    candidates.sort(key=lambda value: value[0])
    selected: list[tuple[str, str, tuple[str, ...], str]] = []
    selected_evidence: set[str] = set()
    for candidate in candidates:
        next_evidence = selected_evidence.union(candidate[2])
        if len(next_evidence) + account_evidence_budget > 16:
            continue
        selected.append(candidate)
        selected_evidence = next_evidence
        if len(selected) == 4:
            break
    if not selected:
        _fail("LIVE_PAGE_CONTENT_CLAIM_INVALID", "no bounded OUTBOUND Claim is available")
    return tuple(
        ApprovedLandingClaimProjectionV1(
            ordinal=index,
            claim_ref=claim_ref,
            claim_content_hash=claim_hash,
            text=text,
            evidence_refs=refs,
        )
        for index, (claim_ref, text, refs, claim_hash) in enumerate(selected, start=1)
    )


def _reason_codes(values: object, *, field: str) -> tuple[str, ...]:
    if not isinstance(values, list):
        _fail("LIVE_PAGE_CONTENT_PROJECTION_INVALID", f"{field} must be a list")
    result: list[str] = []
    for value in values:
        if not isinstance(value, str) or _SAFE_REASON.fullmatch(value) is None:
            _fail("LIVE_PAGE_CONTENT_PROJECTION_INVALID", f"{field} contains an invalid code")
        if value not in result:
            result.append(value)
        if len(result) == 8:
            break
    return tuple(result)


def _content_input(
    scope: _LockedScope,
    run_input: LivePageContentRunInputV1,
) -> ContentResearchInputV1:
    account = _account(scope)
    evidence_by_ref = {item.evidence_ref: item for item in scope.evidence}
    gate_refs = tuple(sorted({str(ref) for gate in scope.gates for ref in gate.evidence_refs}))
    verified_facts: list[str] = []
    supported_inferences: list[str] = []
    gate_text = {
        "ENTITY_IDENTITY": "Legal entity identity gate passed",
        "DIRECT_PROCUREMENT_CHAIN": "Direct procurement chain gate passed",
        "APPLICATION_TECHNICAL_FIT": "Application technical fit gate passed",
        "REGION": f"Region eligibility gate passed: {account.geographic_region}",
        "ACCOUNT_TYPE": f"Account type eligibility gate passed: {account.account_type}",
        "EXCLUSION": "Exclusion gate passed",
    }
    for gate in scope.gates:
        target = (
            verified_facts
            if all(
                evidence_by_ref[str(ref)].epistemic_type == EpistemicType.VERIFIED_FACT
                for ref in gate.evidence_refs
            )
            else supported_inferences
        )
        target.append(gate_text[gate.gate_code])
    verified_product_facts, supported_product_inferences = _typed_product_knowledge(
        scope.product.facts,
        field="product fact",
    )
    technical_facts, technical_inferences = _typed_product_knowledge(
        scope.product.technical_constraints,
        field="technical constraint",
    )
    supported_product_inferences = _bounded_unique_texts(
        (*supported_product_inferences, *technical_inferences),
        limit=8,
        field="supported product inference",
    )
    verified_applications, inferred_applications = _application_knowledge(scope.product)
    claims = _claim_cards(scope.product)
    claim_evidence = {ref for claim in claims for ref in claim.evidence_refs}
    account_budget = 16 - len(claim_evidence)
    account_evidence_refs = tuple(
        _safe_ref(value, field="account evidence ref") for value in gate_refs[:account_budget]
    )
    if not account_evidence_refs:
        _fail("LIVE_PAGE_CONTENT_EVIDENCE_INVALID", "no bounded account evidence is available")
    allowed_ctas = tuple(
        dict.fromkeys(
            _CTA_MAP[value]
            for value in scope.product.cta_capabilities
            if isinstance(value, str) and value in _CTA_MAP
        )
    )
    if not allowed_ctas:
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "READY product has no safe page CTA")
    category = scope.product.category
    if not isinstance(category, str) or not category.strip():
        _fail("LIVE_PAGE_CONTENT_PRODUCT_INVALID", "READY product category is unavailable")
    lineage = LiveResearchAgentLineageV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        work_item_ref=run_input.work_item_ref,
        mandate_ref=run_input.mandate_ref,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.journey_ref,
        subject_content_hash=run_input.journey_content_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        toolset_version=run_input.toolset_version,
        policy_bundle_version=run_input.policy_bundle_version,
    )
    return ContentResearchInputV1(
        lineage=lineage,
        journey_ref=run_input.journey_ref,
        journey_version=run_input.journey_version,
        journey_content_hash=run_input.journey_content_hash,
        qualification_snapshot_ref=run_input.qualification_snapshot_ref,
        qualification_snapshot_hash=run_input.qualification_snapshot_hash,
        recipient_legal_name=account.legal_name,
        recipient_account_type=account.account_type,
        recipient_region=account.geographic_region,
        verified_account_facts=tuple(verified_facts[:8]),
        supported_account_inferences=tuple(supported_inferences[:8]),
        account_evidence_refs=account_evidence_refs,
        catalog_product_ref=run_input.catalog_product_ref,
        product_snapshot_ref=run_input.product_snapshot_ref,
        product_snapshot_hash=run_input.product_snapshot_hash,
        promotion_assessment_ref=run_input.promotion_assessment_ref,
        promotion_assessment_hash=run_input.promotion_assessment_hash,
        product_name=scope.product.product_name,
        product_category=category.strip(),
        verified_product_facts=verified_product_facts,
        supported_product_inferences=supported_product_inferences,
        technical_constraint_facts=technical_facts,
        commercial_constraint_codes=_commercial_constraint_codes(scope.product),
        capacity_status=_capacity_status(scope.product),
        certification_facts=_certification_facts(scope.product),
        verified_application_facts=verified_applications,
        supported_application_inferences=inferred_applications,
        approved_claims=claims,
        unknown_codes=_reason_codes(scope.journey.unknowns, field="Journey unknowns"),
        risk_codes=_reason_codes(scope.journey.risks, field="Journey risks"),
        allowed_page_emphases=(
            PageEmphasisV1.APPLICATION_FIT,
            PageEmphasisV1.DFM_REVIEW,
            PageEmphasisV1.EVIDENCE_TRACEABILITY,
        ),
        allowed_cta_intents=allowed_ctas,
        allowed_cta_capability_codes=tuple(
            CTA_CAPABILITY_BY_INTENT_V1[value] for value in allowed_ctas
        ),
        allowed_unknown_disclosures=(
            UnknownDisclosureV1.EXPLICIT_BEFORE_CTA,
            UnknownDisclosureV1.EXPLICIT_IN_FIT_SECTION,
            UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    )


def _locked_run_graph(
    run_input: LivePageContentRunInputV1,
) -> tuple[_LockedScope, TeamRun, TeamWorkItem]:
    organization_id = _uuid_from_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization_id",
    )
    journey_id = _uuid_from_ref(
        run_input.journey_ref,
        prefix="prospect-journey",
        field="journey_ref",
    )
    scope = _lock_scope(organization_id=organization_id, journey_id=journey_id)
    _assert_scope(scope, now=timezone.now())
    _assert_run_input_matches_scope(run_input, scope)
    run_id = _uuid_from_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_from_ref(
        run_input.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
            assigned_role=AgentRole.CONTENT_SPECIALIST,
            work_type=LIVE_PAGE_CONTENT_WORK_TYPE_V1,
        )
    except (TeamRun.DoesNotExist, TeamWorkItem.DoesNotExist) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_RUN_NOT_FOUND",
            "prepared ContentSpecialist run is unavailable",
        ) from exc
    if (
        team_run.usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1
        or team_run.usage.get("run_input") != run_input.model_dump(mode="json")
        or team_run.work_items.count() != 1
    ):
        _fail("LIVE_PAGE_CONTENT_RUN_STALE", "persisted run ledger drifted")
    return scope, team_run, work_item


@transaction.atomic
def load_content_research_input(
    run_input: LivePageContentRunInputV1,
) -> ContentResearchInputV1:
    """Project bounded Journey and ProductSnapshot truth; never query Catalog ORM."""

    scope, team_run, work_item = _locked_run_graph(run_input)
    projected = _content_input(scope, run_input)
    projected_hash = canonical_live_page_content_hash(projected)
    usage = dict(team_run.usage)
    stored = usage.get(LIVE_PAGE_CONTENT_INPUT_USAGE_KEY_V1)
    if stored is not None:
        try:
            frozen = ContentResearchInputV1.model_validate(stored["input"])
        except (KeyError, PydanticValidationError, TypeError) as exc:
            raise LivePageContentDjangoPortError(
                "LIVE_PAGE_CONTENT_INPUT_LEDGER_INVALID",
                "persisted content input is invalid",
            ) from exc
        if stored.get("content_hash") != projected_hash or frozen != projected:
            _fail("LIVE_PAGE_CONTENT_RUN_STALE", "content research projection drifted")
        return frozen
    usage[LIVE_PAGE_CONTENT_INPUT_USAGE_KEY_V1] = {
        "input": projected.model_dump(mode="json"),
        "content_hash": projected_hash,
    }
    team_run.usage = usage
    if team_run.status == TeamRunStatus.QUEUED:
        team_run.status = TeamRunStatus.RUNNING
        team_run.started_at = timezone.now()
        team_run.save(update_fields=["usage", "status", "started_at", "updated_at"])
    elif team_run.status == TeamRunStatus.RUNNING:
        team_run.save(update_fields=["usage", "updated_at"])
    else:
        _fail("LIVE_PAGE_CONTENT_RUN_TERMINAL", "terminal run cannot load a new input")
    if work_item.status == TeamWorkItemStatus.QUEUED:
        work_item.status = TeamWorkItemStatus.RUNNING
        work_item.attempt_count = 1
        work_item.save(update_fields=["status", "attempt_count", "updated_at"])
    elif work_item.status != TeamWorkItemStatus.RUNNING:
        _fail("LIVE_PAGE_CONTENT_WORK_ITEM_TERMINAL", "WorkItem cannot start content research")
    return projected


def _assert_proposal_matches_input(
    proposal: LandingSemanticProposalV1,
    research_input: ContentResearchInputV1,
) -> None:
    if proposal.content_research_input_hash != canonical_live_page_content_hash(research_input):
        _fail("LIVE_PAGE_CONTENT_PROPOSAL_INVALID", "proposal input hash drifted")
    claims_by_ref = {item.claim_ref: item for item in research_input.approved_claims}
    try:
        selected = tuple(claims_by_ref[value] for value in proposal.selected_claim_refs)
    except KeyError as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_PROPOSAL_INVALID",
            "proposal selected a non-projected Claim",
        ) from exc
    expected_hashes = tuple(item.claim_content_hash for item in selected)
    expected_evidence = tuple(dict.fromkeys(ref for item in selected for ref in item.evidence_refs))
    if (
        proposal.selected_claim_content_hashes != expected_hashes
        or proposal.selected_claim_evidence_refs != expected_evidence
        or proposal.account_evidence_refs != research_input.account_evidence_refs
        or proposal.unknown_codes != research_input.unknown_codes
        or proposal.risk_codes != research_input.risk_codes
        or proposal.page_emphasis not in research_input.allowed_page_emphases
        or proposal.cta_intent not in research_input.allowed_cta_intents
        or proposal.selected_cta_capability_code != CTA_CAPABILITY_BY_INTENT_V1[proposal.cta_intent]
        or proposal.selected_cta_capability_code not in research_input.allowed_cta_capability_codes
        or proposal.unknown_disclosure not in research_input.allowed_unknown_disclosures
        or proposal.capacity_status != research_input.capacity_status
        or proposal.commercial_constraint_codes != research_input.commercial_constraint_codes
    ):
        _fail("LIVE_PAGE_CONTENT_PROPOSAL_INVALID", "proposal crossed the frozen truth projection")


@transaction.atomic
def persist_and_apply_landing_proposal(
    write: LandingProposalWriteV1,
) -> LandingProposalApplicationReceiptV1:
    """Persist and accept a proposal against one Journey version, without a page call."""

    scope, team_run, work_item = _locked_run_graph(write.run_input)
    research_input = _content_input(scope, write.run_input)
    usage = dict(team_run.usage)
    frozen_input = usage.get(LIVE_PAGE_CONTENT_INPUT_USAGE_KEY_V1)
    if (
        not isinstance(frozen_input, Mapping)
        or frozen_input.get("content_hash") != canonical_live_page_content_hash(research_input)
        or frozen_input.get("input") != research_input.model_dump(mode="json")
    ):
        _fail("LIVE_PAGE_CONTENT_INPUT_REQUIRED", "proposal requires its persisted frozen input")
    _assert_proposal_matches_input(write.proposal, research_input)
    request_hash = canonical_live_page_content_runtime_hash(write)
    ledger = dict(usage.get(LIVE_PAGE_CONTENT_PROPOSAL_USAGE_KEY_V1, {}))
    stored = ledger.get(write.idempotency_key)
    if stored is not None:
        if not isinstance(stored, Mapping) or stored.get("request_hash") != request_hash:
            _fail(
                "LIVE_PAGE_CONTENT_IDEMPOTENCY_CONFLICT",
                "proposal idempotency key was reused with different content",
            )
        try:
            receipt = LandingProposalApplicationReceiptV1.model_validate(stored["receipt"])
        except (KeyError, PydanticValidationError, TypeError) as exc:
            raise LivePageContentDjangoPortError(
                "LIVE_PAGE_CONTENT_PROPOSAL_LEDGER_INVALID",
                "persisted proposal receipt is invalid",
            ) from exc
        return receipt.model_copy(update={"created": False})
    artifact, artifact_created = AgentArtifact.objects.get_or_create(
        organization=scope.journey.organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        correlation_id=team_run.correlation_id,
        team_run=team_run,
        work_item=work_item,
        producer_role=AgentRole.CONTENT_SPECIALIST,
        artifact_type=LIVE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
        content_hash=write.proposal_hash,
        defaults={
            "schema_version": LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
            "structured_payload": write.proposal.model_dump(mode="json"),
            "source_refs": [
                write.run_input.journey_ref,
                write.run_input.qualification_snapshot_ref,
                write.run_input.product_snapshot_ref,
                write.run_input.promotion_assessment_ref,
            ],
            "evidence_refs": list(
                dict.fromkeys(
                    (
                        *write.proposal.account_evidence_refs,
                        *write.proposal.selected_claim_evidence_refs,
                    )
                )
            ),
            "epistemic_classification": EpistemicClassification.SUPPORTED_INFERENCE,
            "model_snapshot": write.run_input.model_bundle_version,
            "prompt_version": write.run_input.prompt_bundle_version,
            "toolset_version": write.run_input.toolset_version,
            "policy_version": write.run_input.policy_bundle_version,
            "status": AgentArtifactStatus.PRODUCED,
            "reason_codes": list(
                dict.fromkeys((*write.proposal.unknown_codes, *write.proposal.risk_codes))
            ),
        },
    )
    if not artifact_created and (
        artifact.schema_version != LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1
        or artifact.structured_payload != write.proposal.model_dump(mode="json")
        or artifact.work_item_id != work_item.id
    ):
        _fail("LIVE_PAGE_CONTENT_ARTIFACT_CONFLICT", "proposal Artifact content drifted")
    if artifact_created:
        artifact.full_clean()
    application, application_created = ArtifactApplication.objects.get_or_create(
        organization=scope.journey.organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        correlation_id=team_run.correlation_id,
        artifact=artifact,
        application_type=LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
        target_entity_type="ProspectJourney",
        target_entity_id=scope.journey.id,
        target_version=write.run_input.journey_version,
        defaults={
            "application_service_version": LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1,
            "policy_version": LIVE_PAGE_CONTENT_POLICY_V1,
        },
    )
    if not application_created and (
        application.application_service_version != LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1
        or application.policy_version != LIVE_PAGE_CONTENT_POLICY_V1
    ):
        _fail("LIVE_PAGE_CONTENT_APPLICATION_CONFLICT", "proposal Application policy drifted")
    if application_created:
        application.full_clean()
    artifact_ref = f"agent-artifact:{artifact.id}"
    application_ref = f"artifact-application:{application.id}"
    application_hash = canonical_live_page_content_runtime_hash(
        {
            "artifact_ref": artifact_ref,
            "artifact_content_hash": artifact.content_hash,
            "application_ref": application_ref,
            "application_type": application.application_type,
            "target_entity_type": application.target_entity_type,
            "target_entity_id": str(application.target_entity_id),
            "target_version": application.target_version,
            "application_service_version": application.application_service_version,
            "policy_version": application.policy_version,
        }
    )
    receipt = LandingProposalApplicationReceiptV1(
        organization_id=write.run_input.organization_id,
        team_run_id=write.run_input.team_run_id,
        work_item_ref=write.run_input.work_item_ref,
        journey_ref=write.run_input.journey_ref,
        journey_version=write.run_input.journey_version,
        proposal_ref=write.proposal.proposal_ref,
        proposal_hash=write.proposal_hash,
        artifact_ref=artifact_ref,
        artifact_content_hash=artifact.content_hash,
        application_ref=application_ref,
        application_content_hash=application_hash,
        target_version=write.run_input.journey_version,
        created=artifact_created or application_created,
    )
    artifact.status = AgentArtifactStatus.ACCEPTED
    artifact.save(update_fields=["status", "updated_at"])
    work_item.status = TeamWorkItemStatus.SUCCEEDED
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.save(update_fields=["status", "output_artifact_ids", "updated_at"])
    ledger[write.idempotency_key] = {
        "request_hash": request_hash,
        "receipt": receipt.model_dump(mode="json"),
    }
    usage[LIVE_PAGE_CONTENT_PROPOSAL_USAGE_KEY_V1] = ledger
    team_run.usage = usage
    team_run.result_refs = list(
        dict.fromkeys((*team_run.result_refs, artifact_ref, application_ref))
    )
    team_run.save(update_fields=["usage", "result_refs", "updated_at"])
    return receipt


__all__ = [
    "LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1",
    "LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1",
    "LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1",
    "LIVE_PAGE_CONTENT_ARTIFACT_TYPE_V1",
    "LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1",
    "LIVE_PAGE_CONTENT_POLICY_V1",
    "LivePageContentDjangoPortError",
    "load_content_research_input",
    "persist_and_apply_landing_proposal",
    "prepare_live_page_content_run",
]
