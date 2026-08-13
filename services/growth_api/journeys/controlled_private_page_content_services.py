"""Durable ContentSpecialist semantic-plan ledger for a private PageCase."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageContentInputV1,
    ControlledPrivatePageContentRunInputV1,
    ControlledPrivatePageProposalReceiptV1,
    ControlledPrivatePageProposalWriteV1,
    ControlledPrivatePageSemanticProposalV1,
)
from growth_runtime.controlled_private_page_model_manifest import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
    assert_controlled_private_page_model_manifest_current_v1,
    controlled_private_page_model_manifest_hash_v1,
    controlled_private_page_model_manifest_ref_v1,
    current_controlled_private_page_model_manifest_v1,
)
from growth_runtime.live_page_content_contracts import (
    CTA_CAPABILITY_BY_INTENT_V1,
    PageEmphasisV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_page_content_django_port import (
    _capacity_status,
    _claim_cards,
    _typed_product_knowledge,
)
from growth_runtime.live_research_agent_contracts import LiveResearchAgentLineageV2
from growth_runtime.portfolio_django_port import mandate_content_hash
from market_research.models import EvidenceLevel, LegalEntityOperatingStatus
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRun,
    TeamRunStatus,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

from .controlled_private_page_services import (
    _assert_case_current,
    _case_queryset,
    _fixed_disclosure_ref,
    _unknown_gate_codes,
)
from .models import ControlledPrivatePageCase

CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1 = (
    "showra.growth.controlled-private-page-content-ledger.v1"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_USAGE_KEY_V1 = "controlled_page_content_input_v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_USAGE_KEY_V1 = "controlled_page_content_plan_v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1 = "CONTROLLED_PRIVATE_PAGE_CONTENT_RESEARCH"
CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1 = "CONTROLLED_PRIVATE_PAGE_SEMANTIC_PLAN"
CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1 = "showra.growth.controlled-page-plan.v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1 = (
    "CONTROLLED_PRIVATE_PAGE_SEMANTIC_PLAN_ACCEPTED"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_SERVICE_V1 = "controlled-page-plan-service-v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_V1 = "controlled-page-plan-policy-v1"


class ControlledPrivatePageContentError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise ControlledPrivatePageContentError(reason_code, message)


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageContentRunPreparationV1:
    run_input: ControlledPrivatePageContentRunInputV1
    created: bool


@dataclass(frozen=True, slots=True)
class AcceptedControlledPrivatePageContentPlanV1:
    proposal: ControlledPrivatePageSemanticProposalV1
    artifact: AgentArtifact
    application: ArtifactApplication
    application_content_hash: str


def _raw_hash(value: str, *, field: str) -> str:
    raw = value.removeprefix("sha256:") if isinstance(value, str) else ""
    if len(raw) != 64 or any(char not in "0123456789abcdef" for char in raw):
        _fail("CONTROLLED_PAGE_CONTENT_HASH_INVALID", f"{field} is not canonical")
    return raw


def _case_ref(case: ControlledPrivatePageCase) -> str:
    return f"controlled-private-page-case:{case.id}"


def _run_input(case: ControlledPrivatePageCase) -> ControlledPrivatePageContentRunInputV1:
    team = case.runtime_binding.team
    workflow_id = f"controlled-page-content:{case.organization_id}:{case.id}:v{case.case_version}"
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, workflow_id)
    work_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:content-specialist")
    projection_kind = (
        "canonical-research-review"
        if case.admission_class == "RESEARCH_REVIEW"
        else "canonical-evidence-review"
    )
    model_manifest = current_controlled_private_page_model_manifest_v1()
    model_manifest_hash = controlled_private_page_model_manifest_hash_v1(model_manifest)
    return ControlledPrivatePageContentRunInputV1(
        organization_id=f"organization:{case.organization_id}",
        team_id=f"company-growth-team:{team.id}",
        runtime_binding_id=f"runtime-binding:{case.runtime_binding_id}",
        team_run_id=f"team-run:{run_id}",
        work_item_ref=f"team-work-item:{work_item_id}",
        workflow_id=workflow_id,
        activation_epoch=case.activation_epoch,
        binding_generation=case.binding_generation,
        mandate_ref=f"growth-mandate:{case.mandate_id}:v{case.mandate_version}",
        mandate_version=case.mandate_version,
        mandate_content_hash=mandate_content_hash(case.mandate),
        page_case_ref=_case_ref(case),
        page_case_version=case.case_version,
        page_case_content_hash=_raw_hash(case.case_content_hash, field="case hash"),
        qualification_projection_ref=(f"{projection_kind}:{case.qualification_supplement_id}"),
        qualification_projection_hash=_raw_hash(
            case.qualification_projection_hash,
            field="qualification projection hash",
        ),
        admission_class=case.admission_class,
        product_snapshot_ref=f"product-snapshot:{case.product_snapshot_id}",
        product_snapshot_hash=_raw_hash(
            case.product_snapshot.content_hash,
            field="ProductSnapshot hash",
        ),
        prompt_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
        model_bundle_version=controlled_private_page_model_manifest_ref_v1(model_manifest_hash),
        model_manifest=model_manifest,
        model_manifest_hash=model_manifest_hash,
        toolset_version=CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
        policy_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    )


def _ids(run_input: ControlledPrivatePageContentRunInputV1) -> tuple[uuid.UUID, uuid.UUID]:
    try:
        run_id = uuid.UUID(run_input.team_run_id.removeprefix("team-run:"))
        work_item_id = uuid.UUID(run_input.work_item_ref.removeprefix("team-work-item:"))
    except (AttributeError, ValueError) as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_REFERENCE_INVALID",
            "run or WorkItem ref is invalid",
        ) from exc
    if (
        run_input.team_run_id != f"team-run:{run_id}"
        or run_input.work_item_ref != f"team-work-item:{work_item_id}"
    ):
        _fail("CONTROLLED_PAGE_CONTENT_REFERENCE_INVALID", "run refs are not canonical")
    return run_id, work_item_id


@transaction.atomic
def prepare_controlled_private_page_content_run(
    *,
    organization_id: uuid.UUID,
    case_id: uuid.UUID,
) -> ControlledPrivatePageContentRunPreparationV1:
    try:
        case = (
            _case_queryset()
            .select_for_update(of=("self",))
            .get(
                id=case_id,
                organization_id=organization_id,
            )
        )
    except ControlledPrivatePageCase.DoesNotExist as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_CASE_NOT_FOUND",
            "PageCase is unavailable in this organization",
        ) from exc
    _assert_case_current(case)
    run_input = _run_input(case)
    run_id, work_item_id = _ids(run_input)
    now = timezone.now()
    usage = {
        "schema_version": CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
        "run_input": run_input.model_dump(mode="json"),
    }
    team_run = TeamRun.objects.select_for_update().filter(id=run_id).first()
    created = team_run is None
    if team_run is None:
        team_run = TeamRun(
            id=run_id,
            organization=case.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=case.correlation_id,
            simulation=False,
            scenario_id=None,
            team=case.runtime_binding.team,
            runtime_binding=case.runtime_binding,
            trigger_type=TeamRunTriggerType.SCHEDULED,
            mandate=case.mandate,
            mandate_version=case.mandate_version,
            portfolio_snapshot_id=case.portfolio_snapshot_id,
            input_cursor=run_input.page_case_ref,
            limits={
                "model_request_limit": 1,
                "tool_call_limit": 0,
                "page_provider_call_limit": 4,
                "provider_send_limit": 0,
                "customer_side_effect_limit": 0,
            },
            status=TeamRunStatus.QUEUED,
            child_workflow_id=run_input.workflow_id,
            usage=usage,
            result_refs=[],
            deadline_at=min(case.expires_at, now + timedelta(minutes=10)),
        )
        team_run.full_clean()
        team_run.save()
    elif any(
        (
            team_run.organization_id != organization_id,
            team_run.runtime_binding_id != case.runtime_binding_id,
            team_run.mandate_id != case.mandate_id,
            team_run.mandate_version != case.mandate_version,
            team_run.input_cursor != run_input.page_case_ref,
            team_run.child_workflow_id != run_input.workflow_id,
            team_run.usage.get("run_input") != run_input.model_dump(mode="json"),
        )
    ):
        _fail("CONTROLLED_PAGE_CONTENT_RUN_CONFLICT", "persisted TeamRun drifted")
    expected_refs = [
        run_input.mandate_ref,
        run_input.page_case_ref,
        run_input.qualification_projection_ref,
        run_input.product_snapshot_ref,
        run_input.model_bundle_version,
    ]
    work_item = TeamWorkItem.objects.select_for_update().filter(id=work_item_id).first()
    if work_item is None:
        work_item = TeamWorkItem(
            id=work_item_id,
            organization=case.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=case.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=team_run,
            assigned_role=AgentRole.CONTENT_SPECIALIST,
            work_type=CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1,
            subject_type="CONTROLLED_PRIVATE_PAGE_CASE",
            subject_id=case.id,
            input_refs=expected_refs,
            required_artifact_schema={
                "schema_version": CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1
            },
            idempotency_key=f"controlled-page-content:{case.id}:v{case.case_version}",
            priority=1,
            status=TeamWorkItemStatus.QUEUED,
            attempt_count=0,
            max_attempts=1,
            not_before=now,
            deadline_at=team_run.deadline_at,
            agent_definition_version="controlled-page-content-specialist-v1",
            prompt_version=run_input.prompt_bundle_version,
            model_snapshot=run_input.model_bundle_version,
            toolset_version=run_input.toolset_version,
            output_artifact_ids=[],
        )
        work_item.full_clean()
        work_item.save()
    elif any(
        (
            work_item.team_run_id != team_run.id,
            work_item.assigned_role != AgentRole.CONTENT_SPECIALIST,
            work_item.work_type != CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1,
            work_item.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE",
            work_item.subject_id != case.id,
            work_item.input_refs != expected_refs,
            work_item.prompt_version != run_input.prompt_bundle_version,
            work_item.model_snapshot != run_input.model_bundle_version,
            work_item.toolset_version != run_input.toolset_version,
        )
    ):
        _fail("CONTROLLED_PAGE_CONTENT_RUN_CONFLICT", "persisted WorkItem drifted")
    if team_run.work_items.count() != 1:
        _fail("CONTROLLED_PAGE_CONTENT_WORK_ITEM_INVALID", "run must own one WorkItem")
    return ControlledPrivatePageContentRunPreparationV1(
        run_input=run_input,
        created=created,
    )


def _locked_graph(
    run_input: ControlledPrivatePageContentRunInputV1,
) -> tuple[ControlledPrivatePageCase, TeamRun, TeamWorkItem]:
    try:
        organization_id = uuid.UUID(run_input.organization_id.removeprefix("organization:"))
        case_id = uuid.UUID(run_input.page_case_ref.removeprefix("controlled-private-page-case:"))
    except (AttributeError, ValueError) as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_REFERENCE_INVALID",
            "organization or PageCase ref is invalid",
        ) from exc
    if (
        run_input.organization_id != f"organization:{organization_id}"
        or run_input.page_case_ref != f"controlled-private-page-case:{case_id}"
    ):
        _fail("CONTROLLED_PAGE_CONTENT_REFERENCE_INVALID", "scope refs are not canonical")
    run_id, work_item_id = _ids(run_input)
    try:
        case = (
            _case_queryset()
            .select_for_update(of=("self",))
            .get(
                id=case_id,
                organization_id=organization_id,
            )
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
    except (
        ControlledPrivatePageCase.DoesNotExist,
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
    ) as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_RUN_NOT_FOUND",
            "prepared ContentSpecialist graph is unavailable",
        ) from exc
    _assert_case_current(case)
    try:
        assert_controlled_private_page_model_manifest_current_v1(
            manifest=run_input.model_manifest,
            manifest_hash=run_input.model_manifest_hash,
        )
    except RuntimeError as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_MODEL_MANIFEST_DRIFT",
            "prepared model manifest is not the executing model configuration",
        ) from exc
    if (
        _run_input(case) != run_input
        or team_run.usage.get("schema_version") != CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1
        or team_run.usage.get("run_input") != run_input.model_dump(mode="json")
        or team_run.work_items.count() != 1
        or work_item.assigned_role != AgentRole.CONTENT_SPECIALIST
        or work_item.work_type != CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1
        or work_item.subject_id != case.id
        or work_item.prompt_version != run_input.prompt_bundle_version
        or work_item.model_snapshot != run_input.model_bundle_version
        or work_item.toolset_version != run_input.toolset_version
    ):
        _fail("CONTROLLED_PAGE_CONTENT_RUN_STALE", "ContentSpecialist graph drifted")
    return case, team_run, work_item


def _content_input(
    case: ControlledPrivatePageCase,
    run_input: ControlledPrivatePageContentRunInputV1,
) -> ControlledPrivatePageContentInputV1:
    product = case.product_snapshot
    entity = case.legal_entity
    evidence = entity.verification_evidence
    if (
        entity.operating_status != LegalEntityOperatingStatus.ACTIVE
        or evidence.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_IDENTITY_INVALID",
            "official registry identity is not current and active",
        )
    verified_facts, supported_facts = _typed_product_knowledge(product.facts, field="facts")
    verified_constraints, inferred_constraints = _typed_product_knowledge(
        product.technical_constraints,
        field="technical constraints",
    )
    claims = _claim_cards(product, account_evidence_budget=1)
    if not {item.claim_ref for item in claims}.issubset(set(case.approved_claim_refs)):
        _fail("CONTROLLED_PAGE_CONTENT_CLAIM_INVALID", "Claim cards escaped PageCase")
    lineage = LiveResearchAgentLineageV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        work_item_ref=run_input.work_item_ref,
        mandate_ref=run_input.mandate_ref,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.page_case_ref,
        subject_content_hash=run_input.page_case_content_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        toolset_version=run_input.toolset_version,
        policy_bundle_version=run_input.policy_bundle_version,
    )
    return ControlledPrivatePageContentInputV1(
        lineage=lineage,
        page_case_ref=run_input.page_case_ref,
        page_case_version=run_input.page_case_version,
        page_case_content_hash=run_input.page_case_content_hash,
        qualification_projection_ref=run_input.qualification_projection_ref,
        qualification_projection_hash=run_input.qualification_projection_hash,
        product_snapshot_ref=run_input.product_snapshot_ref,
        product_snapshot_hash=run_input.product_snapshot_hash,
        product_name=product.product_name,
        product_category=product.category or "UNSPECIFIED",
        account_region=case.account_region,
        account_type=case.account_type,
        verified_product_facts=verified_facts,
        supported_product_inferences=tuple(
            dict.fromkeys((*supported_facts, *inferred_constraints))
        )[:8],
        technical_constraint_facts=verified_constraints,
        capacity_status=_capacity_status(product),
        approved_claims=claims,
        account_evidence_refs=(f"source-evidence-snapshot:{evidence.id}",),
        admission_class=case.admission_class,
        unknown_codes=_unknown_gate_codes(case.admission_class),
        fixed_disclosure_ref=_fixed_disclosure_ref(case.admission_class),
    )


@transaction.atomic
def load_controlled_private_page_content_input(
    run_input: ControlledPrivatePageContentRunInputV1,
) -> ControlledPrivatePageContentInputV1:
    case, team_run, work_item = _locked_graph(run_input)
    content_input = _content_input(case, run_input)
    content_hash = canonical_live_page_content_hash(content_input)
    usage = dict(team_run.usage)
    stored = usage.get(CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_USAGE_KEY_V1)
    if stored is not None:
        if not isinstance(stored, Mapping) or stored.get("content_hash") != content_hash:
            _fail("CONTROLLED_PAGE_CONTENT_INPUT_DRIFT", "frozen input hash drifted")
        try:
            frozen = ControlledPrivatePageContentInputV1.model_validate(stored["input"])
        except (KeyError, PydanticValidationError, TypeError) as exc:
            raise ControlledPrivatePageContentError(
                "CONTROLLED_PAGE_CONTENT_INPUT_INVALID",
                "persisted input is invalid",
            ) from exc
        if frozen != content_input:
            _fail("CONTROLLED_PAGE_CONTENT_INPUT_DRIFT", "frozen input content drifted")
        return frozen
    usage[CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_USAGE_KEY_V1] = {
        "input": content_input.model_dump(mode="json"),
        "content_hash": content_hash,
    }
    team_run.usage = usage
    team_run.status = TeamRunStatus.RUNNING
    team_run.started_at = team_run.started_at or timezone.now()
    team_run.save(update_fields=["usage", "status", "started_at", "updated_at"])
    work_item.status = TeamWorkItemStatus.RUNNING
    work_item.attempt_count = 1
    work_item.save(update_fields=["status", "attempt_count", "updated_at"])
    return content_input


def _assert_proposal(
    proposal: ControlledPrivatePageSemanticProposalV1,
    content_input: ControlledPrivatePageContentInputV1,
) -> None:
    claims = {item.claim_ref: item for item in content_input.approved_claims}
    try:
        selected = tuple(claims[value] for value in proposal.selected_claim_refs)
    except KeyError as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_PLAN_INVALID",
            "plan selected a non-projected Claim",
        ) from exc
    expected_evidence = tuple(dict.fromkeys(ref for item in selected for ref in item.evidence_refs))
    if any(
        (
            proposal.content_input_hash != canonical_live_page_content_hash(content_input),
            proposal.lineage != content_input.lineage,
            proposal.selected_claim_content_hashes
            != tuple(item.claim_content_hash for item in selected),
            proposal.selected_claim_evidence_refs != expected_evidence,
            proposal.account_evidence_refs != content_input.account_evidence_refs,
            proposal.admission_class != content_input.admission_class,
            proposal.page_emphasis not in content_input.allowed_page_emphases,
            proposal.cta_intent not in content_input.allowed_cta_intents,
            proposal.selected_cta_capability_code
            != CTA_CAPABILITY_BY_INTENT_V1[proposal.cta_intent],
            proposal.unknown_disclosure not in content_input.allowed_unknown_disclosures,
            proposal.capacity_status != content_input.capacity_status,
            proposal.unknown_codes != content_input.unknown_codes,
            proposal.disclosure_code != "DRAWING_REVIEW_REQUIRED",
            proposal.fixed_disclosure_ref != content_input.fixed_disclosure_ref,
            proposal.buyer_label_authorization != "NONE",
            proposal.delivery_authorization != "NONE",
            proposal.interaction_authorization != "NONE",
            proposal.public_access,
        )
    ):
        _fail("CONTROLLED_PAGE_CONTENT_PLAN_INVALID", "semantic plan crossed frozen input")


def _application_hash(application: ArtifactApplication) -> str:
    return canonical_live_page_content_hash(
        {
            "artifact_ref": f"agent-artifact:{application.artifact_id}",
            "artifact_content_hash": application.artifact.content_hash,
            "application_ref": f"artifact-application:{application.id}",
            "application_type": application.application_type,
            "target_entity_type": application.target_entity_type,
            "target_entity_id": str(application.target_entity_id),
            "target_version": application.target_version,
            "application_service_version": application.application_service_version,
            "policy_version": application.policy_version,
        }
    )


@transaction.atomic
def persist_controlled_private_page_content_plan(
    write: ControlledPrivatePageProposalWriteV1,
) -> ControlledPrivatePageProposalReceiptV1:
    case, team_run, work_item = _locked_graph(write.run_input)
    content_input = _content_input(case, write.run_input)
    stored = team_run.usage.get(CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_USAGE_KEY_V1)
    if (
        not isinstance(stored, Mapping)
        or stored.get("content_hash") != canonical_live_page_content_hash(content_input)
        or stored.get("input") != content_input.model_dump(mode="json")
    ):
        _fail("CONTROLLED_PAGE_CONTENT_INPUT_REQUIRED", "persisted frozen input is required")
    _assert_proposal(write.proposal, content_input)
    artifact, artifact_created = AgentArtifact.objects.get_or_create(
        organization=case.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=case.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        work_item=work_item,
        producer_role=AgentRole.CONTENT_SPECIALIST,
        artifact_type=CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
        content_hash=write.proposal_hash,
        defaults={
            "schema_version": CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
            "structured_payload": write.proposal.model_dump(mode="json"),
            "source_refs": [
                write.run_input.page_case_ref,
                write.run_input.qualification_projection_ref,
                write.run_input.product_snapshot_ref,
                write.run_input.model_bundle_version,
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
            "reason_codes": list(write.proposal.unknown_codes),
        },
    )
    if not artifact_created and artifact.structured_payload != write.proposal.model_dump(
        mode="json"
    ):
        _fail("CONTROLLED_PAGE_CONTENT_ARTIFACT_CONFLICT", "Artifact content drifted")
    if artifact_created:
        artifact.full_clean()
    application, application_created = ArtifactApplication.objects.get_or_create(
        organization=case.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=case.correlation_id,
        simulation=False,
        scenario_id=None,
        artifact=artifact,
        application_type=CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
        target_entity_type="ControlledPrivatePageCase",
        target_entity_id=case.id,
        target_version=case.case_version,
        defaults={
            "application_service_version": (CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_SERVICE_V1),
            "policy_version": CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_V1,
        },
    )
    if application_created:
        application.full_clean()
    elif (
        application.application_service_version
        != CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_SERVICE_V1
        or application.policy_version != CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_V1
    ):
        _fail("CONTROLLED_PAGE_CONTENT_APPLICATION_CONFLICT", "Application drifted")
    application_content_hash = _application_hash(application)
    receipt = ControlledPrivatePageProposalReceiptV1(
        organization_id=write.run_input.organization_id,
        team_run_id=write.run_input.team_run_id,
        work_item_ref=write.run_input.work_item_ref,
        page_case_ref=write.run_input.page_case_ref,
        page_case_version=write.run_input.page_case_version,
        proposal_ref=write.proposal.proposal_ref,
        proposal_hash=write.proposal_hash,
        artifact_ref=f"agent-artifact:{artifact.id}",
        artifact_content_hash=artifact.content_hash,
        application_ref=f"artifact-application:{application.id}",
        application_content_hash=application_content_hash,
        created=artifact_created or application_created,
    )
    artifact.status = AgentArtifactStatus.ACCEPTED
    artifact.save(update_fields=["status", "updated_at"])
    work_item.status = TeamWorkItemStatus.SUCCEEDED
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.save(update_fields=["status", "output_artifact_ids", "updated_at"])
    usage = dict(team_run.usage)
    usage[CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_USAGE_KEY_V1] = {
        "proposal_hash": write.proposal_hash,
        "receipt": receipt.model_dump(mode="json"),
    }
    team_run.usage = usage
    team_run.result_refs = list(
        dict.fromkeys(
            (
                *team_run.result_refs,
                receipt.artifact_ref,
                receipt.application_ref,
            )
        )
    )
    team_run.save(update_fields=["usage", "result_refs", "updated_at"])
    return receipt


@transaction.atomic
def load_accepted_controlled_private_page_content_plan(
    *,
    case: ControlledPrivatePageCase,
) -> AcceptedControlledPrivatePageContentPlanV1:
    """Revalidate the sole accepted plan before any Catalog page call."""

    _assert_case_current(case)
    applications = list(
        ArtifactApplication.objects.select_for_update()
        .select_related("artifact__team_run", "artifact__work_item")
        .filter(
            organization_id=case.organization_id,
            application_type=CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
            target_entity_type="ControlledPrivatePageCase",
            target_entity_id=case.id,
            target_version=case.case_version,
        )
    )
    if len(applications) != 1:
        _fail(
            "CONTROLLED_PAGE_CONTENT_ACCEPTED_PLAN_REQUIRED",
            "Page materialization requires exactly one durable plan Application",
        )
    application = applications[0]
    artifact = application.artifact
    try:
        run_input = ControlledPrivatePageContentRunInputV1.model_validate(
            artifact.team_run.usage["run_input"]
        )
        content_input = ControlledPrivatePageContentInputV1.model_validate(
            artifact.team_run.usage[CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_USAGE_KEY_V1]["input"]
        )
        proposal = ControlledPrivatePageSemanticProposalV1.model_validate(
            artifact.structured_payload
        )
    except (KeyError, PydanticValidationError, TypeError) as exc:
        raise ControlledPrivatePageContentError(
            "CONTROLLED_PAGE_CONTENT_ACCEPTED_PLAN_INVALID",
            "accepted plan ledger is malformed",
        ) from exc
    current_input = _content_input(case, run_input)
    _assert_proposal(proposal, current_input)
    expected_sources = [
        run_input.page_case_ref,
        run_input.qualification_projection_ref,
        run_input.product_snapshot_ref,
        run_input.model_bundle_version,
    ]
    expected_evidence = list(
        dict.fromkeys((*proposal.account_evidence_refs, *proposal.selected_claim_evidence_refs))
    )
    if any(
        (
            content_input != current_input,
            artifact.status != AgentArtifactStatus.ACCEPTED,
            artifact.producer_role != AgentRole.CONTENT_SPECIALIST,
            artifact.artifact_type != CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
            artifact.schema_version != CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
            artifact.content_hash != canonical_live_page_content_hash(proposal),
            artifact.source_refs != expected_sources,
            artifact.evidence_refs != expected_evidence,
            artifact.reason_codes != list(proposal.unknown_codes),
            artifact.model_snapshot != run_input.model_bundle_version,
            artifact.prompt_version != run_input.prompt_bundle_version,
            artifact.toolset_version != run_input.toolset_version,
            artifact.policy_version != run_input.policy_bundle_version,
            artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED,
            artifact.work_item.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE",
            artifact.work_item.subject_id != case.id,
            application.application_service_version
            != CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_SERVICE_V1,
            application.policy_version != CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_V1,
            proposal.page_emphasis
            not in {
                PageEmphasisV1.DFM_REVIEW,
                PageEmphasisV1.EVIDENCE_TRACEABILITY,
            },
            proposal.unknown_disclosure != UnknownDisclosureV1.EXPLICIT_BOTH,
        )
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_ACCEPTED_PLAN_INVALID",
            "accepted plan crossed its Case/ProductSnapshot ledger",
        )
    return AcceptedControlledPrivatePageContentPlanV1(
        proposal=proposal,
        artifact=artifact,
        application=application,
        application_content_hash=_application_hash(application),
    )


__all__ = [
    "AcceptedControlledPrivatePageContentPlanV1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_SERVICE_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1",
    "ControlledPrivatePageContentError",
    "ControlledPrivatePageContentRunPreparationV1",
    "load_accepted_controlled_private_page_content_plan",
    "load_controlled_private_page_content_input",
    "persist_controlled_private_page_content_plan",
    "prepare_controlled_private_page_content_run",
]
