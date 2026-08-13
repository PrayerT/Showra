"""Apply one accepted exact-search preparation to a formal LIVE hypothesis.

The initial LIVE research TeamRun deliberately persisted only a proposal-bound
``LiveResearchExactSearchPreparationReceiptV1``.  This module is the narrow,
deterministic application boundary that turns that already accepted proposal
into the existing canonical ``ProductMarketHypothesis`` model.

It does not call a model or Provider, create a Study/Campaign/Journey, grant an
account qualification, publish a page, or authorize delivery.  The model-owned
conversion suggestion is narrowed to a research-only action and the score and
confidence are fixed at zero so selection cannot be interpreted as demand or
purchase probability.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, model_validator

from organizations.models import Organization
from portfolio.live_hypothesis_services import (
    LiveResearchHypothesisSelectionResult,
    LiveResearchHypothesisSelectionV1,
    select_live_research_hypothesis,
)
from portfolio.models import ProductMarketHypothesis
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    TeamRun,
    TeamRunStatus,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    canonical_live_research_agent_hash,
)
from .live_research_exact_search_contracts import (
    ExactSearchPreparationStatusV1,
    LiveResearchAcceptedAgentStageV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactSearchPreparationRequestV1,
)
from .live_research_exact_search_preparation import prepare_live_research_exact_search_v1

LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1 = "live_research_hypothesis_materializations_v1"
LIVE_RESEARCH_HYPOTHESIS_APPLICATION_SERVICE_VERSION_V1 = (
    "live-research-exact-hypothesis-application.v1"
)
LIVE_RESEARCH_HYPOTHESIS_APPLICATION_POLICY_VERSION_V1 = (
    "live-research-zero-side-effect-selection.v1"
)
LIVE_RESEARCH_HYPOTHESIS_SCORE_VERSION_V1 = "live-research-unscored-selection.v1"
LIVE_RESEARCH_SAFE_CONVERSION_ACTION_V1 = "形成公开企业研究候选，不进行触达"


class LiveResearchHypothesisApplicationError(RuntimeError):
    """Fail-closed application error with a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class LiveResearchHypothesisApplicationReceiptV1(BaseModel):
    """Hash-bound receipt persisted on the source research TeamRun."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "showra.growth.live-research-hypothesis-application.v1"
    research_team_run_ref: str
    exact_preparation_ref: str
    exact_preparation_receipt_hash: str
    exact_preparation_request_hash: str
    hypothesis_ref: str
    hypothesis_content_hash: str
    hypothesis_version: int = Field(ge=1)
    proposal_artifact_ref: str
    proposal_application_ref: str
    proposal_hypothesis_application_ref: str
    proposal_hypothesis_application_hash: str
    growth_selection_artifact_ref: str
    growth_selection_application_ref: str
    growth_hypothesis_application_ref: str
    growth_hypothesis_application_hash: str
    application_service_version: str
    application_policy_version: str
    product_market_score: int = Field(ge=0, le=0)
    confidence: float = Field(ge=0, le=0)
    provider_call_count: int = Field(ge=0, le=0)
    source_fetch_count: int = Field(ge=0, le=0)
    study_write_count: int = Field(ge=0, le=0)
    campaign_write_count: int = Field(ge=0, le=0)
    qualification_grant_count: int = Field(ge=0, le=0)
    journey_write_count: int = Field(ge=0, le=0)
    page_write_count: int = Field(ge=0, le=0)
    provider_send_count: int = Field(ge=0, le=0)
    customer_side_effect_count: int = Field(ge=0, le=0)
    receipt_hash: str

    @model_validator(mode="after")
    def exact_hash(self) -> LiveResearchHypothesisApplicationReceiptV1:
        expected = canonical_payload_hash(self.model_dump(mode="json", exclude={"receipt_hash"}))
        if self.receipt_hash != expected:
            raise ValueError("hypothesis application receipt hash drifted")
        return self


@dataclass(frozen=True, slots=True)
class LiveResearchHypothesisApplicationResultV1:
    hypothesis: ProductMarketHypothesis
    receipt: LiveResearchHypothesisApplicationReceiptV1
    hypothesis_created: bool
    receipt_created: bool


def _fail(reason_code: str, message: str) -> None:
    raise LiveResearchHypothesisApplicationError(reason_code, message)


def _canonical_uuid_from_ref(value: str, *, prefix: str, field: str) -> UUID:
    expected_prefix = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(expected_prefix):
        _fail("LIVE_HYPOTHESIS_APPLICATION_REF_INVALID", f"{field} has an invalid prefix")
    raw = value.removeprefix(expected_prefix)
    try:
        parsed = UUID(raw)
    except (AttributeError, TypeError, ValueError):
        _fail("LIVE_HYPOTHESIS_APPLICATION_REF_INVALID", f"{field} is not a UUID ref")
    if raw != str(parsed):
        _fail("LIVE_HYPOTHESIS_APPLICATION_REF_INVALID", f"{field} is not canonical")
    return parsed


def _prefixed_sha256(value: str, *, field: str) -> str:
    candidate = value.removeprefix("sha256:") if isinstance(value, str) else ""
    if len(candidate) != 64 or any(char not in "0123456789abcdef" for char in candidate):
        _fail("LIVE_HYPOTHESIS_APPLICATION_HASH_INVALID", f"{field} is not canonical sha256")
    return f"sha256:{candidate}"


def _mandate_id_from_ref(value: str, *, expected_version: int) -> UUID:
    prefix = "growth-mandate:"
    suffix = f":v{expected_version}"
    if not isinstance(value, str) or not value.startswith(prefix) or not value.endswith(suffix):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_REF_INVALID",
            "authority.mandate_ref does not match the pinned version",
        )
    raw = value[len(prefix) : -len(suffix)]
    try:
        parsed = UUID(raw)
    except (AttributeError, TypeError, ValueError):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_REF_INVALID",
            "authority.mandate_ref is not a UUID ref",
        )
    if raw != str(parsed):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_REF_INVALID",
            "authority.mandate_ref is not canonical",
        )
    return parsed


def _application_document(application: ArtifactApplication) -> dict[str, Any]:
    return {
        "application_ref": f"artifact-application:{application.id}",
        "artifact_ref": f"agent-artifact:{application.artifact_id}",
        "application_type": application.application_type,
        "target_entity_type": application.target_entity_type,
        "target_entity_id": str(application.target_entity_id),
        "target_version": application.target_version,
        "application_service_version": application.application_service_version,
        "policy_version": application.policy_version,
        "applied_at": application.applied_at.isoformat(),
    }


def _validated_frozen_preparation(
    record: Mapping[str, Any],
) -> tuple[
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
]:
    if set(record) != {"idempotency_key", "receipt", "request", "request_hash"}:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "exact preparation ledger record shape drifted",
        )
    try:
        request = LiveResearchExactSearchPreparationRequestV1.model_validate(record["request"])
        entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(record["receipt"])
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisApplicationError(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "exact preparation ledger failed its strict contract",
        ) from exc
    request_hash = canonical_payload_hash(request)
    recomputed = prepare_live_research_exact_search_v1(request)
    if (
        record["idempotency_key"] != request.idempotency_key
        or record["request_hash"] != request_hash
        or entry.idempotency_key != request.idempotency_key
        or entry.request_hash != request_hash
        or entry.preparation_receipt != recomputed
        or entry.preparation_receipt.status is not ExactSearchPreparationStatusV1.PREPARED
        or entry.preparation_receipt.hypothesis_preparation is None
    ):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "exact preparation request and receipt do not form one immutable PREPARED record",
        )
    return request, entry


def build_live_research_hypothesis_selection_from_exact_preparation_v1(
    *,
    request: LiveResearchExactSearchPreparationRequestV1,
    entry: LiveResearchExactSearchPreparationLedgerEntryV1,
) -> LiveResearchHypothesisSelectionV1:
    """Project only the deterministic, research-only hypothesis fields."""

    if entry.request_hash != canonical_payload_hash(request):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "preparation request hash does not match the durable entry",
        )
    receipt = entry.preparation_receipt
    if receipt != prepare_live_research_exact_search_v1(request):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "preparation receipt is not the deterministic result of its request",
        )
    plan = receipt.hypothesis_preparation
    if receipt.status is not ExactSearchPreparationStatusV1.PREPARED or plan is None:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_NOT_PREPARED",
            "only a PREPARED exact-search receipt can select a hypothesis",
        )
    if len(plan.geographic_regions) != 1:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_REGION_AMBIGUOUS",
            "one formal hypothesis must bind exactly one geographic region",
        )
    product_id = _canonical_uuid_from_ref(
        plan.product_snapshot_ref,
        prefix="growth-product-snapshot",
        field="product_snapshot_ref",
    )
    assessment_id = _canonical_uuid_from_ref(
        plan.promotion_assessment_ref,
        prefix="product-promotion-assessment",
        field="promotion_assessment_ref",
    )
    portfolio_id = _canonical_uuid_from_ref(
        plan.portfolio_snapshot_ref,
        prefix="portfolio-snapshot",
        field="portfolio_snapshot_ref",
    )
    materialization_run_id = _canonical_uuid_from_ref(
        plan.materialization_team_run_ref,
        prefix="team-run",
        field="materialization_team_run_ref",
    )
    catalog_product_id = _canonical_uuid_from_ref(
        plan.catalog_product_ref,
        prefix="catalog-product",
        field="catalog_product_ref",
    )
    authority = request.authority
    return LiveResearchHypothesisSelectionV1(
        schema_version="1.0",
        team_id=str(
            _canonical_uuid_from_ref(
                authority.team_id,
                prefix="company-growth-team",
                field="authority.team_id",
            )
        ),
        mandate_id=str(
            _mandate_id_from_ref(
                authority.mandate_ref,
                expected_version=authority.mandate_version,
            )
        ),
        mandate_version=authority.mandate_version,
        runtime_binding_id=str(
            _canonical_uuid_from_ref(
                authority.runtime_binding_id,
                prefix="runtime-binding",
                field="authority.runtime_binding_id",
            )
            if authority.runtime_binding_id.startswith("runtime-binding:")
            else UUID(authority.runtime_binding_id)
        ),
        runtime_activation_epoch=authority.activation_epoch,
        runtime_generation=authority.binding_generation,
        team_run_id=str(materialization_run_id),
        portfolio_snapshot_id=str(portfolio_id),
        portfolio_snapshot_content_hash=_prefixed_sha256(
            plan.portfolio_snapshot_hash,
            field="portfolio_snapshot_hash",
        ),
        product_snapshot_id=str(product_id),
        product_snapshot_content_hash=_prefixed_sha256(
            plan.product_snapshot_hash,
            field="product_snapshot_hash",
        ),
        product_promotion_assessment_id=str(assessment_id),
        product_promotion_assessment_content_hash=_prefixed_sha256(
            plan.promotion_assessment_hash,
            field="promotion_assessment_hash",
        ),
        assessment_gate_content_hashes=tuple(
            _prefixed_sha256(value, field="assessment_gate_content_hashes")
            for value in plan.assessment_gate_content_hashes
        ),
        application_scenario=plan.application_scenario,
        downstream_industry=plan.downstream_industry,
        target_account_type=plan.target_account_type,
        geographic_region=plan.geographic_regions[0],
        value_proposition=plan.value_proposition,
        conversion_action=LIVE_RESEARCH_SAFE_CONVERSION_ACTION_V1,
        supporting_evidence=(
            f"catalog-product:{catalog_product_id}",
            f"growth-product-snapshot:{product_id}",
            f"product-promotion-assessment:{assessment_id}",
            authority.mandate_ref,
        ),
        assumptions=plan.assumption_codes,
        unknowns=plan.unknown_codes,
        risks=plan.risk_codes,
        research_source_feasibility="PASS",
        product_market_score=0,
        score_version=LIVE_RESEARCH_HYPOTHESIS_SCORE_VERSION_V1,
        confidence=0.0,
    )


def _exact_records(team_run: TeamRun) -> list[Mapping[str, Any]]:
    usage = team_run.usage
    records = (
        usage.get("live_research_exact_search_preparations_v1") if isinstance(usage, dict) else None
    )
    if not isinstance(records, list) or not records:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_MISSING",
            "research TeamRun has no exact-search preparation",
        )
    if any(not isinstance(record, Mapping) for record in records):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
            "exact-search preparation ledger is not an object list",
        )
    return records


def _select_exact_record(
    team_run: TeamRun,
    *,
    preparation_receipt_hash: str,
) -> tuple[
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
]:
    matches: list[
        tuple[
            LiveResearchExactSearchPreparationRequestV1,
            LiveResearchExactSearchPreparationLedgerEntryV1,
        ]
    ] = []
    for record in _exact_records(team_run):
        request, entry = _validated_frozen_preparation(record)
        if entry.preparation_receipt_hash == preparation_receipt_hash:
            matches.append((request, entry))
    if len(matches) != 1:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_NOT_UNIQUE",
            "receipt hash must identify exactly one PREPARED record",
        )
    return matches[0]


def _assert_research_run_scope(
    team_run: TeamRun,
    *,
    organization: Organization,
    request: LiveResearchExactSearchPreparationRequestV1,
) -> None:
    authority = request.authority
    if (
        team_run.organization_id != organization.id
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
        or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or authority.organization_id != f"organization:{organization.id}"
        or authority.team_run_id != f"team-run:{team_run.id}"
        or authority.activation_epoch != team_run.runtime_binding.activation_epoch
        or authority.binding_generation != team_run.runtime_binding.generation
        or authority.mandate_version != team_run.mandate_version
    ):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_SCOPE_INVALID",
            "research TeamRun and exact authority lineage differ",
        )


def _assert_stage_rows(
    *,
    team_run: TeamRun,
    stage: LiveResearchAcceptedAgentStageV1,
    expected_role: str,
    expected_payload: BaseModel,
    expected_organization_ref: str,
    expected_target_ref: str,
    expected_target_content_hash: str,
    expected_target_id: UUID,
    expected_target_version: int,
) -> AgentArtifact:
    artifact_id = _canonical_uuid_from_ref(
        stage.artifact_ref,
        prefix="agent-artifact",
        field=f"{expected_role}.artifact_ref",
    )
    application_id = _canonical_uuid_from_ref(
        stage.application_ref,
        prefix="artifact-application",
        field=f"{expected_role}.application_ref",
    )
    artifact = (
        AgentArtifact.objects.select_for_update()
        .select_related("work_item")
        .filter(id=artifact_id, organization_id=team_run.organization_id)
        .first()
    )
    application = (
        ArtifactApplication.objects.select_for_update()
        .filter(id=application_id, organization_id=team_run.organization_id)
        .first()
    )
    if (
        artifact is None
        or application is None
        or artifact.team_run_id != team_run.id
        or artifact.execution_mode != ExecutionMode.LIVE
        or artifact.simulation
        or artifact.scenario_id is not None
        or artifact.producer_role != expected_role
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.content_hash != stage.artifact_hash
        or artifact.content_hash != canonical_live_research_agent_hash(expected_payload)
        or artifact.structured_payload != expected_payload.model_dump(mode="json")
        or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
        or artifact.work_item.output_artifact_ids != [str(artifact.id)]
        or stage.organization_id != expected_organization_ref
        or stage.team_run_id != f"team-run:{team_run.id}"
        or stage.work_item_ref != f"team-work-item:{artifact.work_item_id}"
        or stage.role.value != expected_role
        or stage.application_target_ref != expected_target_ref
        or stage.application_target_content_hash != expected_target_content_hash
        or stage.business_decision != "PROCEED"
        or application.artifact_id != artifact.id
        or application.application_type != f"APPLY_{expected_role}_PROPOSAL_V2"
        or application.target_entity_type != "GROWTH_MANDATE"
        or application.target_entity_id != expected_target_id
        or application.target_version != expected_target_version
        or canonical_payload_hash(_application_document(application)) != stage.application_hash
        or application.application_service_version != stage.application_service_version
        or application.policy_version != stage.application_policy_version
    ):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_AGENT_LINEAGE_INVALID",
            f"{expected_role} Artifact/Application lineage drifted",
        )
    return artifact


def _hypothesis_application(
    *,
    artifact: AgentArtifact,
    hypothesis: ProductMarketHypothesis,
    application_type: str,
) -> ArtifactApplication:
    existing = (
        ArtifactApplication.objects.select_for_update()
        .filter(
            artifact=artifact,
            application_type=application_type,
            target_entity_type="ProductMarketHypothesis",
            target_entity_id=hypothesis.id,
            target_version=hypothesis.version,
        )
        .first()
    )
    expected = {
        "organization_id": hypothesis.organization_id,
        "execution_mode": ExecutionMode.LIVE,
        "correlation_id": hypothesis.correlation_id,
        "simulation": False,
        "scenario_id": None,
        "artifact": artifact,
        "application_type": application_type,
        "target_entity_type": "ProductMarketHypothesis",
        "target_entity_id": hypothesis.id,
        "target_version": hypothesis.version,
        "application_service_version": (LIVE_RESEARCH_HYPOTHESIS_APPLICATION_SERVICE_VERSION_V1),
        "policy_version": LIVE_RESEARCH_HYPOTHESIS_APPLICATION_POLICY_VERSION_V1,
    }
    if existing is None:
        candidate = ArtifactApplication(**expected)
        candidate.full_clean()
        candidate.save()
        return candidate
    for field, wanted in expected.items():
        actual = (
            getattr(existing, f"{field}_id", None)
            if hasattr(wanted, "pk")
            else getattr(existing, field)
        )
        comparison = wanted.pk if hasattr(wanted, "pk") else wanted
        if actual != comparison:
            _fail(
                "LIVE_HYPOTHESIS_APPLICATION_IDEMPOTENCY_CONFLICT",
                f"existing hypothesis application field {field} drifted",
            )
    return existing


def _receipt(
    *,
    research_team_run: TeamRun,
    entry: LiveResearchExactSearchPreparationLedgerEntryV1,
    selection: LiveResearchHypothesisSelectionResult,
    proposal_application: ArtifactApplication,
    growth_application: ArtifactApplication,
) -> LiveResearchHypothesisApplicationReceiptV1:
    plan = entry.preparation_receipt.hypothesis_preparation
    assert plan is not None
    body = {
        "schema_version": "showra.growth.live-research-hypothesis-application.v1",
        "research_team_run_ref": f"team-run:{research_team_run.id}",
        "exact_preparation_ref": entry.preparation_ref,
        "exact_preparation_receipt_hash": entry.preparation_receipt_hash,
        "exact_preparation_request_hash": entry.request_hash,
        "hypothesis_ref": f"product-market-hypothesis:{selection.hypothesis.id}",
        "hypothesis_content_hash": selection.hypothesis.content_hash,
        "hypothesis_version": selection.hypothesis.version,
        "proposal_artifact_ref": plan.proposal_artifact_ref,
        "proposal_application_ref": plan.proposal_application_ref,
        "proposal_hypothesis_application_ref": (f"artifact-application:{proposal_application.id}"),
        "proposal_hypothesis_application_hash": canonical_payload_hash(
            _application_document(proposal_application)
        ),
        "growth_selection_artifact_ref": plan.growth_selection_artifact_ref,
        "growth_selection_application_ref": plan.growth_selection_application_ref,
        "growth_hypothesis_application_ref": f"artifact-application:{growth_application.id}",
        "growth_hypothesis_application_hash": canonical_payload_hash(
            _application_document(growth_application)
        ),
        "application_service_version": (LIVE_RESEARCH_HYPOTHESIS_APPLICATION_SERVICE_VERSION_V1),
        "application_policy_version": LIVE_RESEARCH_HYPOTHESIS_APPLICATION_POLICY_VERSION_V1,
        "product_market_score": 0,
        "confidence": 0.0,
        "provider_call_count": 0,
        "source_fetch_count": 0,
        "study_write_count": 0,
        "campaign_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "page_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return LiveResearchHypothesisApplicationReceiptV1(
        **body,
        receipt_hash=canonical_payload_hash(body),
    )


@transaction.atomic
def apply_live_research_exact_preparation_to_hypothesis_v1(
    *,
    organization: Organization,
    actor: Any,
    research_team_run_id: UUID | str,
    preparation_receipt_hash: str,
    request_id: str = "",
) -> LiveResearchHypothesisApplicationResultV1:
    """Apply exactly one frozen preparation; replay never creates a second row."""

    try:
        parsed_run_id = UUID(str(research_team_run_id))
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveResearchHypothesisApplicationError(
            "LIVE_HYPOTHESIS_APPLICATION_REF_INVALID",
            "research_team_run_id must be a UUID",
        ) from exc
    research_run = (
        TeamRun.objects.select_related("runtime_binding", "mandate")
        .filter(id=parsed_run_id, organization=organization)
        .first()
    )
    if research_run is None:
        _fail("LIVE_HYPOTHESIS_APPLICATION_RUN_NOT_FOUND", "research TeamRun was not found")
    request, entry = _select_exact_record(
        research_run,
        preparation_receipt_hash=preparation_receipt_hash,
    )
    _assert_research_run_scope(research_run, organization=organization, request=request)
    selection_dto = build_live_research_hypothesis_selection_from_exact_preparation_v1(
        request=request,
        entry=entry,
    )
    selection_key = f"live-exact-hypothesis:{entry.preparation_receipt_hash[:48]}"
    selection = select_live_research_hypothesis(
        organization=organization,
        actor=actor,
        selection=selection_dto,
        idempotency_key=selection_key,
        request_id=request_id,
    )

    locked_run = (
        TeamRun.objects.select_for_update()
        .select_related("runtime_binding", "mandate")
        .get(id=research_run.id, organization=organization)
    )
    locked_request, locked_entry = _select_exact_record(
        locked_run,
        preparation_receipt_hash=preparation_receipt_hash,
    )
    if locked_request != request or locked_entry != entry:
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_PREPARATION_CHANGED",
            "exact preparation changed while the hypothesis was being applied",
        )
    proposal_artifact = _assert_stage_rows(
        team_run=locked_run,
        stage=request.hypothesis_stage,
        expected_role="PORTFOLIO_STRATEGIST",
        expected_payload=LiveHypothesisProposalV2.model_validate(request.hypothesis_proposal),
        expected_organization_ref=request.authority.organization_id,
        expected_target_ref=request.authority.mandate_ref,
        expected_target_content_hash=request.authority.mandate_content_hash,
        expected_target_id=_mandate_id_from_ref(
            request.authority.mandate_ref,
            expected_version=request.authority.mandate_version,
        ),
        expected_target_version=request.authority.mandate_version,
    )
    growth_artifact = _assert_stage_rows(
        team_run=locked_run,
        stage=request.growth_lead_stage,
        expected_role="GROWTH_LEAD",
        expected_payload=GrowthLeadSelectionV2.model_validate(request.growth_lead_selection),
        expected_organization_ref=request.authority.organization_id,
        expected_target_ref=request.authority.mandate_ref,
        expected_target_content_hash=request.authority.mandate_content_hash,
        expected_target_id=_mandate_id_from_ref(
            request.authority.mandate_ref,
            expected_version=request.authority.mandate_version,
        ),
        expected_target_version=request.authority.mandate_version,
    )
    if (
        request.growth_lead_selection.decision is not GrowthLeadDecisionV2.SELECT
        or request.growth_lead_selection.selected_hypothesis_proposal_ref
        != request.hypothesis_proposal.proposal_ref
    ):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_SELECTION_INVALID",
            "GrowthLead did not select the frozen hypothesis proposal",
        )
    proposal_application = _hypothesis_application(
        artifact=proposal_artifact,
        hypothesis=selection.hypothesis,
        application_type="APPLY_PORTFOLIO_STRATEGIST_EXACT_HYPOTHESIS_V1",
    )
    growth_application = _hypothesis_application(
        artifact=growth_artifact,
        hypothesis=selection.hypothesis,
        application_type="APPLY_GROWTH_LEAD_EXACT_HYPOTHESIS_SELECTION_V1",
    )
    candidate = _receipt(
        research_team_run=locked_run,
        entry=entry,
        selection=selection,
        proposal_application=proposal_application,
        growth_application=growth_application,
    )
    usage = deepcopy(locked_run.usage)
    existing_values = usage.get(LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1, [])
    if not isinstance(existing_values, list):
        _fail(
            "LIVE_HYPOTHESIS_APPLICATION_LEDGER_INVALID",
            "hypothesis application ledger is not a list",
        )
    matching = [
        value
        for value in existing_values
        if isinstance(value, Mapping)
        and value.get("exact_preparation_ref") == entry.preparation_ref
    ]
    if matching:
        if len(matching) != 1:
            _fail(
                "LIVE_HYPOTHESIS_APPLICATION_LEDGER_INVALID",
                "preparation has multiple hypothesis application receipts",
            )
        try:
            existing = LiveResearchHypothesisApplicationReceiptV1.model_validate(matching[0])
        except (TypeError, ValueError) as exc:
            raise LiveResearchHypothesisApplicationError(
                "LIVE_HYPOTHESIS_APPLICATION_LEDGER_INVALID",
                "persisted application receipt failed its strict contract",
            ) from exc
        if existing != candidate:
            _fail(
                "LIVE_HYPOTHESIS_APPLICATION_IDEMPOTENCY_CONFLICT",
                "persisted hypothesis application receipt drifted",
            )
        return LiveResearchHypothesisApplicationResultV1(
            hypothesis=selection.hypothesis,
            receipt=existing,
            hypothesis_created=selection.created,
            receipt_created=False,
        )
    existing_values.append(candidate.model_dump(mode="json"))
    usage[LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1] = existing_values
    locked_run.usage = usage
    locked_run.save(update_fields=["usage", "updated_at"])
    return LiveResearchHypothesisApplicationResultV1(
        hypothesis=selection.hypothesis,
        receipt=candidate,
        hypothesis_created=selection.created,
        receipt_created=True,
    )


__all__ = [
    "LIVE_RESEARCH_HYPOTHESIS_APPLICATION_POLICY_VERSION_V1",
    "LIVE_RESEARCH_HYPOTHESIS_APPLICATION_SERVICE_VERSION_V1",
    "LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1",
    "LiveResearchHypothesisApplicationError",
    "LiveResearchHypothesisApplicationReceiptV1",
    "LiveResearchHypothesisApplicationResultV1",
    "apply_live_research_exact_preparation_to_hypothesis_v1",
    "build_live_research_hypothesis_selection_from_exact_preparation_v1",
]
