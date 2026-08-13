"""Django preparation and persistence for canonical direct-review verification.

This lane creates a fresh receipt-bound LIVE TeamRun.  Its AccountResearcher
row is a deterministic application of the committed target-discovery receipt,
not a model-authored fact.  The child SourceVerifier WorkItem is executed only
by the dedicated Temporal Workflow and owns exactly one approved model request
with zero tools and zero provider/customer-side operations.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, NoReturn

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CanonicalSourceFetchRelatedReceiptBindingV1,
    JiangsuRegistryIdentityReceiptBindingV1,
    canonical_direct_review_source_refs_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_model_binding import (
    assert_canonical_direct_review_model_manifest_v1,
    canonical_direct_review_model_manifest_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1,
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1,
    CanonicalDirectReviewAgentInputV1,
    CanonicalDirectReviewFailureReceiptV1,
    CanonicalDirectReviewFailureRequestV1,
    CanonicalDirectReviewFinalizeReceiptV1,
    CanonicalDirectReviewFinalizeRequestV1,
    CanonicalDirectReviewProposalReceiptV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    CanonicalRelatedTargetDiscoveryApplicationArtifactV1,
    build_canonical_direct_review_agent_input_v1,
    canonical_direct_review_predicate_evidence_v1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.portfolio_django_port import mandate_content_hash
from growth_runtime.source_verifier_contracts import REFETCH_AND_VERIFY_ACCOUNT_SOURCES
from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.jiangsu_registry_identity_application import (
    load_applied_jiangsu_registry_identity_evidence_v1,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    LegalEntityOperatingStatus,
    RelatedEntityObservationAttempt,
    RelatedEntityRelationType,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    SourceEvidenceSnapshot,
)
from market_research.related_entity_observation_exact_operation import (
    load_committed_related_entity_observation_v1,
)
from market_research.related_target_discovery_exact_operation import (
    load_committed_related_target_discovery_v1,
)
from market_research.services import _assert_live_shadow_preflight
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-team-run-ledger.v1"
)
CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1 = (
    "CANONICAL_RELATED_TARGET_DIRECT_REVIEW_SOURCE_VERIFICATION"
)
CANONICAL_DIRECT_REVIEW_ACCOUNT_WORK_TYPE_V1 = "APPLY_CANONICAL_RELATED_TARGET_DISCOVERY"
CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1 = "canonical_direct_review_result_v1"
CANONICAL_DIRECT_REVIEW_FAILURE_USAGE_KEY_V1 = "canonical_direct_review_failure_v1"


class CanonicalDirectReviewDjangoPortError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> NoReturn:
    raise CanonicalDirectReviewDjangoPortError(reason_code, message)


def _uuid(value: uuid.UUID | str, *, field: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewDjangoPortError(
            "CANONICAL_DIRECT_REVIEW_REFERENCE_INVALID",
            f"{field} is not a UUID",
        ) from exc


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(marker):
        _fail("CANONICAL_DIRECT_REVIEW_REFERENCE_INVALID", f"{field} is not canonical")
    parsed = _uuid(value.removeprefix(marker), field=field)
    if value != f"{marker}{parsed}":
        _fail("CANONICAL_DIRECT_REVIEW_REFERENCE_INVALID", f"{field} is not canonical")
    return parsed


@dataclass(frozen=True, slots=True)
class _ExactGraph:
    target_run: SearchRun
    target_candidate: SearchCandidateObservation
    entity: LegalEntityIdentity
    registry_snapshot: SourceEvidenceSnapshot
    identity_bundle: LegalEntityIdentityEvidenceBundle
    source_run: SearchRun
    source_candidate: SearchCandidateObservation
    source_snapshot: SourceEvidenceSnapshot
    source_fetch_attempt: Any
    authority_pin: CanonicalSourceFetchV2AuthorityPin
    related: RelatedEntityObservationAttempt
    applied_identity: Any
    registry: Any
    profile: Any
    committed_related: Any
    target_discovery: Any
    span_document: dict[str, object]
    relation_context: str


def _load_exact_graph(
    *,
    organization_id: uuid.UUID,
    target_run_id: uuid.UUID,
    target_candidate_id: uuid.UUID,
    registry_attempt_id: uuid.UUID,
    profile_attempt_id: uuid.UUID,
    identity_bundle_id: uuid.UUID,
    registry_snapshot_id: uuid.UUID,
    entity_id: uuid.UUID,
    source_run_id: uuid.UUID,
    source_candidate_id: uuid.UUID,
    source_fetch_attempt_id: uuid.UUID,
    source_fetch_pin_id: uuid.UUID,
    source_snapshot_id: uuid.UUID,
    related_observation_id: uuid.UUID,
    target_discovery_id: uuid.UUID,
) -> _ExactGraph:
    try:
        target_run = (
            SearchRun.objects.select_for_update()
            .select_related(
                "study__product_snapshot__portfolio_snapshot",
                "runtime_binding__team",
                "runtime_binding__mandate",
                "mandate",
            )
            .get(
                id=target_run_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        target_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=target_candidate_id,
            organization_id=organization_id,
            search_run=target_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        entity = LegalEntityIdentity.objects.select_for_update().get(
            id=entity_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        registry_snapshot = SourceEvidenceSnapshot.objects.select_for_update().get(
            id=registry_snapshot_id,
            organization_id=organization_id,
            candidate_observation=target_candidate,
            official_registry_attempt_id=registry_attempt_id,
            source_fetch_attempt__isnull=True,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        identity_bundle = LegalEntityIdentityEvidenceBundle.objects.select_for_update().get(
            id=identity_bundle_id,
            organization_id=organization_id,
            candidate_observation=target_candidate,
            legal_entity=entity,
            registry_snapshot=registry_snapshot,
            registry_attempt_id=registry_attempt_id,
            issuer_profile_attempt_id=profile_attempt_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_run = (
            SearchRun.objects.select_for_update()
            .select_related("study")
            .get(
                id=source_run_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=source_candidate_id,
            organization_id=organization_id,
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update()
            .select_related("source_fetch_attempt")
            .get(
                id=source_snapshot_id,
                organization_id=organization_id,
                candidate_observation=source_candidate,
                source_fetch_attempt_id=source_fetch_attempt_id,
                official_registry_attempt__isnull=True,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.select_for_update().get(
            id=source_fetch_pin_id,
            organization_id=organization_id,
            source_fetch_attempt_id=source_fetch_attempt_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        related = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=related_observation_id,
            organization_id=organization_id,
            source_candidate_observation=source_candidate,
            source_evidence_snapshot=source_snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        LegalEntityIdentity.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        LegalEntityIdentityEvidenceBundle.DoesNotExist,
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewDjangoPortError(
            "CANONICAL_DIRECT_REVIEW_EXACT_GRAPH_NOT_FOUND",
            "one explicit receipt row is absent or outside the organization",
        ) from exc
    source_fetch_attempt = source_snapshot.source_fetch_attempt
    if source_fetch_attempt is None:
        _fail(
            "CANONICAL_DIRECT_REVIEW_SOURCE_FETCH_REQUIRED",
            "source snapshot lost its canonical fetch attempt",
        )
    try:
        applied_identity = load_applied_jiangsu_registry_identity_evidence_v1(
            organization_id=organization_id,
            registry_attempt_id=registry_attempt_id,
            source_evidence_snapshot_id=registry_snapshot.id,
            legal_entity_id=entity.id,
        )
        registry = load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=organization_id,
            registry_attempt_id=registry_attempt_id,
        )
        profile = load_committed_cninfo_issuer_profile_evidence_v1(
            organization_id=organization_id,
            profile_attempt_id=profile_attempt_id,
            candidate_observation_id=target_candidate.id,
        )
        committed_related = load_committed_related_entity_observation_v1(
            organization_id=organization_id,
            observation_attempt_id=related.id,
        )
        target_discovery = load_committed_related_target_discovery_v1(
            organization_id=organization_id,
            related_target_discovery_attempt_id=target_discovery_id,
            target_candidate_observation_id=target_candidate.id,
        )
    except ValueError as exc:
        raise CanonicalDirectReviewDjangoPortError(
            "CANONICAL_DIRECT_REVIEW_EXACT_CONSUMER_REJECTED",
            "an owner exact-consumer rejected the explicit receipt graph",
        ) from exc
    spans = tuple(
        item
        for item in source_snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == related.span_ref
    )
    if len(spans) != 1:
        _fail(
            "CANONICAL_DIRECT_REVIEW_SOURCE_SPAN_INVALID",
            "related evidence span is not unique",
        )
    context = source_snapshot.sanitized_content[
        related.relation_context_start_char_offset : related.relation_context_end_char_offset
    ].strip()
    binding = target_run.runtime_binding
    mandate = target_run.mandate
    now = timezone.now()
    _assert_live_shadow_preflight(target_run.study, checked_at=now)
    if (
        target_run.status != SearchRunStatus.COMPLETED
        or source_run.status != SearchRunStatus.COMPLETED
        or source_run.study_id != target_run.study_id
        or source_run.id == target_run.id
        or source_candidate.id == target_candidate.id
        or target_candidate.resolved_identity_id != entity.id
        or entity.operating_status != LegalEntityOperatingStatus.ACTIVE
        or applied_identity.identity_bundle_id != identity_bundle.id
        or applied_identity.identity_bundle_hash != identity_bundle.application_hash
        or applied_identity.candidate_observation_id != target_candidate.id
        or applied_identity.legal_entity_id != entity.id
        or target_discovery.related_target_discovery_attempt_id != target_discovery_id
        or target_discovery.related_entity_observation_id != related.id
        or target_discovery.related_entity_observation_result_hash != related.result_hash
        or target_discovery.source_study_id != source_run.study_id
        or target_discovery.source_search_run_id != source_run.id
        or target_discovery.source_candidate_observation_id != source_candidate.id
        or target_discovery.source_evidence_snapshot_id != source_snapshot.id
        or target_discovery.source_span_ref != related.span_ref
        or target_discovery.source_span_text_hash != spans[0].get("text_hash")
        or target_discovery.target_search_run_id != target_run.id
        or target_discovery.target_candidate_observation_id != target_candidate.id
        or target_discovery.target_profile_attempt_id != profile.profile_attempt_id
        or target_discovery.target_profile_result_hash != profile.profile_result_hash
        or target_discovery.target_profile_allowlist_hash != profile.result.allowlisted_profile_hash
        or target_discovery.legal_name != entity.legal_name
        or target_discovery.geographic_region != entity.jurisdiction
        or target_discovery.official_domain_hint != entity.official_domain
        or target_discovery.customer_side_effect_count
        or target_discovery.external_write_count
        or related.status != SearchAttemptStatus.SUCCEEDED
        or related.relation_type != RelatedEntityRelationType.DIRECT_CUSTOMER
        or committed_related.observation_result_hash != related.result_hash
        or source_fetch_attempt.status != SearchAttemptStatus.SUCCEEDED
        or source_snapshot.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or source_snapshot.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
        or not source_snapshot.fetch_receipt_verified
        or source_snapshot.personal_data_present
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.simulation
        or binding.activation_epoch != target_run.runtime_activation_epoch
        or binding.generation != target_run.runtime_generation
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.status != MandateStatus.ACTIVE
        or mandate.company_growth_team.status != TeamStatus.ACTIVE
        or target_run.correlation_id != binding.correlation_id
        or len(context) < 2
        or len(context) > 680
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_EXACT_GRAPH_MISMATCH",
            "committed source/target/identity/runtime lineage is not one exact graph",
        )
    return _ExactGraph(
        target_run=target_run,
        target_candidate=target_candidate,
        entity=entity,
        registry_snapshot=registry_snapshot,
        identity_bundle=identity_bundle,
        source_run=source_run,
        source_candidate=source_candidate,
        source_snapshot=source_snapshot,
        source_fetch_attempt=source_fetch_attempt,
        authority_pin=authority_pin,
        related=related,
        applied_identity=applied_identity,
        registry=registry,
        profile=profile,
        committed_related=committed_related,
        target_discovery=target_discovery,
        span_document=spans[0],
        relation_context=context,
    )


def _receipt_bindings(
    graph: _ExactGraph,
) -> tuple[JiangsuRegistryIdentityReceiptBindingV1, CanonicalSourceFetchRelatedReceiptBindingV1]:
    registry = graph.registry
    profile = graph.profile
    registry_snapshot = graph.registry_snapshot
    source_attempt = graph.source_fetch_attempt
    source_snapshot = graph.source_snapshot
    related = graph.related
    target_discovery = graph.target_discovery
    identity = JiangsuRegistryIdentityReceiptBindingV1(
        registry_attempt_ref=f"jiangsu-official-registry-attempt:{registry.registry_attempt_id}",
        registry_result_hash=registry.registry_result_hash,
        registry_document_hash=registry.registry_document_hash,
        registry_provider_receipt_hash=registry.result.provider_receipt_payload_hash,
        registry_request_hash=registry.result.request_hash,
        registry_authority_ref=registry.authority_ref,
        registry_authority_hash=registry.authority_hash,
        registry_source_id=registry_snapshot.source_id,
        registry_source_policy_hash=registry_snapshot.source_policy_hash,
        issuer_profile_attempt_ref=f"cninfo-issuer-profile-attempt:{profile.profile_attempt_id}",
        issuer_profile_result_hash=profile.profile_result_hash,
        issuer_profile_request_hash=profile.result.request_hash,
        issuer_profile_allowlist_hash=profile.result.allowlisted_profile_hash,
        identity_bundle_ref=f"legal-entity-identity-evidence-bundle:{graph.identity_bundle.id}",
        identity_bundle_hash=graph.identity_bundle.application_hash,
        legal_entity_ref=f"legal-entity-identity:{graph.entity.id}",
        legal_entity_hash=graph.entity.identity_hash,
        evidence_snapshot_ref=f"source-evidence-snapshot:{registry_snapshot.id}",
        evidence_snapshot_hash=registry_snapshot.snapshot_hash,
        evidence_content_hash=registry_snapshot.source_content_hash,
    )
    direct = CanonicalSourceFetchRelatedReceiptBindingV1(
        source_search_run_ref=f"search-run:{graph.source_run.id}",
        source_search_run_query_hash=graph.source_run.query_hash,
        source_search_run_study_scope_hash=graph.source_run.study.research_scope_hash,
        source_candidate_observation_ref=(
            f"search-candidate-observation:{graph.source_candidate.id}"
        ),
        source_candidate_observation_hash=graph.source_candidate.observation_hash,
        source_candidate_ref_set_hash=graph.source_candidate.source_ref_set_hash,
        source_fetch_attempt_ref=f"source-fetch-attempt:{source_attempt.id}",
        source_fetch_reservation_hash=source_attempt.reservation_hash,
        source_fetch_execution_request_hash=source_attempt.execution_request_hash,
        source_fetch_staged_result_hash=source_attempt.staged_result_hash,
        source_fetch_receipt_hash=source_attempt.provider_receipt_payload_hash,
        source_fetch_authority_pin_ref=(
            f"canonical-source-fetch-v2-authority-pin:{graph.authority_pin.id}"
        ),
        source_fetch_authority_pin_hash=graph.authority_pin.authority_pin_hash,
        evidence_snapshot_ref=f"source-evidence-snapshot:{source_snapshot.id}",
        evidence_snapshot_hash=source_snapshot.snapshot_hash,
        evidence_content_hash=source_snapshot.source_content_hash,
        sanitized_content_hash=source_snapshot.sanitized_content_hash,
        text_span_set_hash=source_snapshot.text_span_set_hash,
        span_ref=related.span_ref,
        span_text_hash=str(graph.span_document["text_hash"]),
        related_entity_observation_ref=(f"related-entity-observation-attempt:{related.id}"),
        related_entity_selector_hash=related.selector_hash,
        related_entity_result_hash=related.result_hash,
        related_entity_target_mention_hash=related.target_mention_hash,
        related_entity_context_hash=related.relation_context_hash,
        related_target_discovery_attempt_ref=(
            "related-target-discovery-attempt:"
            f"{target_discovery.related_target_discovery_attempt_id}"
        ),
        related_target_discovery_result_hash=target_discovery.result_hash,
        related_target_discovery_authority_hash=target_discovery.authority_hash,
        related_target_discovery_lineage_hash=target_discovery.lineage_hash,
    )
    return identity, direct


def _agent_input(
    *,
    graph: _ExactGraph,
    team_run_id: uuid.UUID,
    source_item_id: uuid.UUID,
    evidence_index_ref: str,
    prompt_bundle_version: str,
    model_bundle_version: str,
) -> CanonicalDirectReviewAgentInputV1:
    predicates = canonical_direct_review_predicate_evidence_v1(
        registry_evidence_snapshot_ref=(f"source-evidence-snapshot:{graph.registry_snapshot.id}"),
        registry_evidence_snapshot_hash=graph.registry_snapshot.snapshot_hash,
        identity_bundle_ref=(f"legal-entity-identity-evidence-bundle:{graph.identity_bundle.id}"),
        identity_bundle_hash=graph.identity_bundle.application_hash,
        registry_status_label=graph.registry.result.registry_status_label,
        registry_legal_name=graph.registry.result.legal_name,
        issuer_profile_legal_name=graph.profile.result.legal_name,
        issuer_profile_domain=graph.profile.result.official_domain_hint,
        identity_domain=graph.entity.official_domain,
        related_entity_observation_ref=(f"related-entity-observation-attempt:{graph.related.id}"),
        related_entity_result_hash=graph.related.result_hash,
        source_span_ref=graph.related.span_ref,
        relation_context=graph.relation_context,
    )
    return build_canonical_direct_review_agent_input_v1(
        organization_id=f"organization:{graph.target_run.organization_id}",
        team_run_id=f"team-run:{team_run_id}",
        source_verifier_work_item_ref=f"team-work-item:{source_item_id}",
        candidate_observation_ref=(f"search-candidate-observation:{graph.target_candidate.id}"),
        search_run_ref=f"search-run:{graph.target_run.id}",
        evidence_index_ref=evidence_index_ref,
        prompt_bundle_version=prompt_bundle_version,
        model_bundle_version=model_bundle_version,
        predicate_evidence=predicates,
    )


def _run_input(
    *,
    graph: _ExactGraph,
    team_run_id: uuid.UUID,
    account_item_id: uuid.UUID,
    source_item_id: uuid.UUID,
    workflow_id: str,
) -> CanonicalDirectReviewSourceVerifierRunInputV1:
    evidence_index_ref = (
        "canonical-direct-review-evidence-index:"
        f"{graph.target_discovery.related_target_discovery_attempt_id}"
    )
    model_manifest = canonical_direct_review_model_manifest_v1(require_approved_live_model=False)
    prompt_version = model_manifest.prompt_bundle_version
    model_version = model_manifest.bundle_ref
    agent_input = _agent_input(
        graph=graph,
        team_run_id=team_run_id,
        source_item_id=source_item_id,
        evidence_index_ref=evidence_index_ref,
        prompt_bundle_version=prompt_version,
        model_bundle_version=model_version,
    )
    binding = graph.target_run.runtime_binding
    mandate = graph.target_run.mandate
    return CanonicalDirectReviewSourceVerifierRunInputV1(
        organization_id=f"organization:{graph.target_run.organization_id}",
        team_id=f"company-growth-team:{binding.team_id}",
        runtime_binding_id=f"runtime-binding:{binding.id}",
        team_run_id=f"team-run:{team_run_id}",
        account_researcher_work_item_ref=f"team-work-item:{account_item_id}",
        source_verifier_work_item_ref=f"team-work-item:{source_item_id}",
        workflow_id=workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        mandate_ref=f"growth-mandate:{mandate.id}:v{mandate.version}",
        mandate_version=mandate.version,
        mandate_content_hash=mandate_content_hash(mandate),
        study_ref=f"live-shadow-study:{graph.target_run.study_id}",
        search_run_ref=f"search-run:{graph.target_run.id}",
        search_run_query_hash=graph.target_run.query_hash,
        candidate_observation_ref=(f"search-candidate-observation:{graph.target_candidate.id}"),
        candidate_observation_hash=graph.target_candidate.observation_hash,
        registry_attempt_ref=(
            f"jiangsu-official-registry-attempt:{graph.registry.registry_attempt_id}"
        ),
        issuer_profile_attempt_ref=(
            f"cninfo-issuer-profile-attempt:{graph.profile.profile_attempt_id}"
        ),
        identity_bundle_ref=(f"legal-entity-identity-evidence-bundle:{graph.identity_bundle.id}"),
        identity_bundle_hash=graph.identity_bundle.application_hash,
        registry_evidence_snapshot_ref=(f"source-evidence-snapshot:{graph.registry_snapshot.id}"),
        legal_entity_ref=f"legal-entity-identity:{graph.entity.id}",
        source_search_run_ref=f"search-run:{graph.source_run.id}",
        source_candidate_observation_ref=(
            f"search-candidate-observation:{graph.source_candidate.id}"
        ),
        source_fetch_attempt_ref=(f"source-fetch-attempt:{graph.source_fetch_attempt.id}"),
        source_fetch_authority_pin_ref=(
            f"canonical-source-fetch-v2-authority-pin:{graph.authority_pin.id}"
        ),
        source_evidence_snapshot_ref=f"source-evidence-snapshot:{graph.source_snapshot.id}",
        related_entity_observation_ref=(f"related-entity-observation-attempt:{graph.related.id}"),
        related_target_discovery_attempt_ref=(
            "related-target-discovery-attempt:"
            f"{graph.target_discovery.related_target_discovery_attempt_id}"
        ),
        related_target_discovery_result_hash=graph.target_discovery.result_hash,
        related_target_discovery_authority_hash=graph.target_discovery.authority_hash,
        related_target_discovery_lineage_hash=graph.target_discovery.lineage_hash,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=agent_input.evidence_index_hash,
        prompt_bundle_version=prompt_version,
        model_bundle_version=model_version,
        model_manifest=model_manifest,
    )


@dataclass(frozen=True, slots=True)
class CanonicalDirectReviewPreparationV1:
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1
    created: bool
    account_application_artifact_ref: str
    account_application_artifact_hash: str
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


@transaction.atomic
def prepare_canonical_direct_review_source_verifier_run_v1(
    *,
    organization_id: uuid.UUID | str,
    search_run_id: uuid.UUID | str,
    candidate_observation_id: uuid.UUID | str,
    registry_attempt_id: uuid.UUID | str,
    issuer_profile_attempt_id: uuid.UUID | str,
    identity_bundle_id: uuid.UUID | str,
    registry_evidence_snapshot_id: uuid.UUID | str,
    legal_entity_id: uuid.UUID | str,
    source_search_run_id: uuid.UUID | str,
    source_candidate_observation_id: uuid.UUID | str,
    source_fetch_attempt_id: uuid.UUID | str,
    source_fetch_authority_pin_id: uuid.UUID | str,
    source_evidence_snapshot_id: uuid.UUID | str,
    related_entity_observation_id: uuid.UUID | str,
    related_target_discovery_attempt_id: uuid.UUID | str,
) -> CanonicalDirectReviewPreparationV1:
    values = {
        key: _uuid(value, field=key)
        for key, value in {
            "organization_id": organization_id,
            "target_run_id": search_run_id,
            "target_candidate_id": candidate_observation_id,
            "registry_attempt_id": registry_attempt_id,
            "profile_attempt_id": issuer_profile_attempt_id,
            "identity_bundle_id": identity_bundle_id,
            "registry_snapshot_id": registry_evidence_snapshot_id,
            "entity_id": legal_entity_id,
            "source_run_id": source_search_run_id,
            "source_candidate_id": source_candidate_observation_id,
            "source_fetch_attempt_id": source_fetch_attempt_id,
            "source_fetch_pin_id": source_fetch_authority_pin_id,
            "source_snapshot_id": source_evidence_snapshot_id,
            "related_observation_id": related_entity_observation_id,
            "target_discovery_id": related_target_discovery_attempt_id,
        }.items()
    }
    graph = _load_exact_graph(**values)
    operation_suffix = str(values["target_discovery_id"])
    workflow_id = f"canonical-direct-review:{values['organization_id']}:{operation_suffix}"
    event_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:trigger")
    team_run_id = uuid.uuid5(uuid.NAMESPACE_URL, workflow_id)
    account_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:account-application")
    source_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:source-verifier")
    account_artifact_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:account-artifact")
    run_input = _run_input(
        graph=graph,
        team_run_id=team_run_id,
        account_item_id=account_item_id,
        source_item_id=source_item_id,
        workflow_id=workflow_id,
    )
    now = timezone.now()
    binding = graph.target_run.runtime_binding
    mandate = graph.target_run.mandate
    expected_trigger = {
        "event_ref": f"team-event:{event_id}",
        "related_target_discovery_attempt_ref": (run_input.related_target_discovery_attempt_ref),
        "related_target_discovery_result_hash": (run_input.related_target_discovery_result_hash),
        "related_target_discovery_authority_hash": (
            run_input.related_target_discovery_authority_hash
        ),
        "related_target_discovery_lineage_hash": (run_input.related_target_discovery_lineage_hash),
    }
    event = TeamEvent.objects.select_for_update().filter(id=event_id).first()
    if event is None:
        event = TeamEvent(
            id=event_id,
            organization_id=values["organization_id"],
            execution_mode=ExecutionMode.LIVE,
            correlation_id=binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team_id=binding.team_id,
            source_system="CANONICAL_RELATED_TARGET_DISCOVERY",
            source_event_id=graph.target_discovery.receipt_ref,
            event_type="CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_REQUESTED",
            subject_type="SEARCH_CANDIDATE_OBSERVATION",
            subject_id=graph.target_candidate.id,
            payload_ref=graph.target_discovery.receipt_ref,
            target_runtime_binding=binding,
            target_generation=binding.generation,
            occurred_at=now,
            status=TeamEventStatus.ACCEPTED,
        )
        event.full_clean()
        event.save()
    team_run = TeamRun.objects.select_for_update().filter(id=team_run_id).first()
    created = team_run is None
    if team_run is None:
        team_run = TeamRun(
            id=team_run_id,
            organization_id=values["organization_id"],
            execution_mode=ExecutionMode.LIVE,
            correlation_id=binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team_id=binding.team_id,
            runtime_binding=binding,
            trigger_type=TeamRunTriggerType.TEAM_EVENT,
            trigger_event=event,
            mandate=mandate,
            mandate_version=mandate.version,
            portfolio_snapshot_id=graph.target_run.study.product_snapshot.portfolio_snapshot_id,
            input_cursor=graph.target_discovery.receipt_ref,
            limits=run_input.limits.model_dump(mode="json"),
            status=TeamRunStatus.QUEUED,
            child_workflow_id=workflow_id,
            usage={
                "schema_version": CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1,
                "purpose": CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1,
                "trigger": expected_trigger,
                "run_input": run_input.model_dump(mode="json"),
            },
            result_refs=[],
            deadline_at=now + timedelta(seconds=run_input.limits.deadline_seconds),
        )
        team_run.full_clean()
        team_run.save()
        event.status = TeamEventStatus.PROCESSED
        event.processed_by_team_run = team_run
        event.full_clean()
        event.save(update_fields=["status", "processed_by_team_run", "updated_at"])
    elif (
        team_run.organization_id != values["organization_id"]
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
        or team_run.team_id != binding.team_id
        or team_run.runtime_binding_id != binding.id
        or team_run.trigger_type != TeamRunTriggerType.TEAM_EVENT
        or team_run.trigger_event_id != event.id
        or team_run.mandate_id != mandate.id
        or team_run.mandate_version != mandate.version
        or team_run.input_cursor != graph.target_discovery.receipt_ref
        or team_run.child_workflow_id != workflow_id
        or team_run.limits != run_input.limits.model_dump(mode="json")
        or team_run.usage.get("schema_version") != CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1
        or team_run.usage.get("purpose") != CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1
        or team_run.usage.get("trigger") != expected_trigger
        or team_run.usage.get("run_input") != run_input.model_dump(mode="json")
        or team_run.status
        not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_TEAM_RUN_DRIFT",
            "receipt-bound TeamRun differs from its deterministic replay",
        )
    if (
        event.organization_id != values["organization_id"]
        or event.execution_mode != ExecutionMode.LIVE
        or event.simulation
        or event.scenario_id is not None
        or event.team_id != binding.team_id
        or event.source_system != "CANONICAL_RELATED_TARGET_DISCOVERY"
        or event.source_event_id != graph.target_discovery.receipt_ref
        or event.event_type != "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_REQUESTED"
        or event.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or event.subject_id != graph.target_candidate.id
        or event.payload_ref != graph.target_discovery.receipt_ref
        or event.target_runtime_binding_id != binding.id
        or event.target_generation != binding.generation
        or event.status != TeamEventStatus.PROCESSED
        or event.processed_by_team_run_id != team_run.id
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_TRIGGER_EVENT_DRIFT",
            "receipt-bound TeamEvent differs from its deterministic replay",
        )

    account_payload = CanonicalRelatedTargetDiscoveryApplicationArtifactV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        account_researcher_work_item_ref=run_input.account_researcher_work_item_ref,
        study_ref=run_input.study_ref,
        source_search_run_ref=run_input.source_search_run_ref,
        source_candidate_observation_ref=run_input.source_candidate_observation_ref,
        target_search_run_ref=run_input.search_run_ref,
        target_candidate_observation_ref=run_input.candidate_observation_ref,
        related_entity_observation_ref=run_input.related_entity_observation_ref,
        related_entity_observation_result_hash=graph.related.result_hash,
        related_target_discovery_attempt_ref=run_input.related_target_discovery_attempt_ref,
        related_target_discovery_result_hash=run_input.related_target_discovery_result_hash,
        related_target_discovery_authority_hash=run_input.related_target_discovery_authority_hash,
        related_target_discovery_lineage_hash=run_input.related_target_discovery_lineage_hash,
        target_profile_attempt_ref=run_input.issuer_profile_attempt_ref,
        target_profile_result_hash=graph.profile.profile_result_hash,
        target_profile_allowlist_hash=graph.profile.result.allowlisted_profile_hash,
        target_identity_bundle_ref=run_input.identity_bundle_ref,
        target_identity_bundle_hash=run_input.identity_bundle_hash,
        target_legal_entity_ref=run_input.legal_entity_ref,
        target_legal_entity_hash=graph.entity.identity_hash,
    )
    account_hash = canonical_payload_hash(account_payload)
    account_item, account_created = TeamWorkItem.objects.get_or_create(
        id=account_item_id,
        defaults={
            "organization_id": values["organization_id"],
            "execution_mode": ExecutionMode.LIVE,
            "correlation_id": binding.correlation_id,
            "simulation": False,
            "scenario_id": None,
            "team_run": team_run,
            "assigned_role": AgentRole.ACCOUNT_RESEARCHER,
            "work_type": CANONICAL_DIRECT_REVIEW_ACCOUNT_WORK_TYPE_V1,
            "subject_type": "SEARCH_CANDIDATE_OBSERVATION",
            "subject_id": graph.target_candidate.id,
            "input_refs": list(account_payload.source_refs()),
            "required_artifact_schema": {
                "schema_version": (
                    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1
                )
            },
            "idempotency_key": f"{workflow_id}:account-application",
            "priority": 1,
            "status": TeamWorkItemStatus.SUCCEEDED,
            "attempt_count": 0,
            "max_attempts": 1,
            "not_before": now,
            "deadline_at": team_run.deadline_at,
            "agent_definition_version": "deterministic-target-discovery-application-v1",
            "prompt_version": "deterministic-target-discovery-application-v1",
            "model_snapshot": "no-model-request-v1",
            "toolset_version": "no-tools-v1",
            "output_artifact_ids": [str(account_artifact_id)],
        },
    )
    if account_created:
        account_item.full_clean()
        account_item.save()
    account_artifact, artifact_created = AgentArtifact.objects.get_or_create(
        id=account_artifact_id,
        defaults={
            "organization_id": values["organization_id"],
            "execution_mode": ExecutionMode.LIVE,
            "correlation_id": binding.correlation_id,
            "simulation": False,
            "scenario_id": None,
            "team_run": team_run,
            "work_item": account_item,
            "producer_role": AgentRole.ACCOUNT_RESEARCHER,
            "artifact_type": (CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1),
            "schema_version": (CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1),
            "structured_payload": account_payload.model_dump(mode="json"),
            "source_refs": list(account_payload.source_refs()),
            "evidence_refs": [],
            "epistemic_classification": EpistemicClassification.VERIFIED_FACT,
            "model_snapshot": "no-model-request-v1",
            "prompt_version": "deterministic-target-discovery-application-v1",
            "toolset_version": "no-tools-v1",
            "policy_version": "canonical-related-target-discovery-application-v1",
            "status": AgentArtifactStatus.ACCEPTED,
            "reason_codes": list(account_payload.reason_codes),
            "content_hash": account_hash,
        },
    )
    if artifact_created:
        account_artifact.full_clean()
        account_artifact.save()
    identity_binding, direct_binding = _receipt_bindings(graph)
    expected_source_refs = list(
        ref
        for ref in canonical_direct_review_source_refs_v1(
            study_ref=run_input.study_ref,
            search_run_ref=run_input.search_run_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            account_researcher_work_item_ref=(run_input.account_researcher_work_item_ref),
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            identity_input=identity_binding,
            direct_relation_input=direct_binding,
        )
        if ref != run_input.source_verifier_work_item_ref
    )
    source_item, source_created = TeamWorkItem.objects.get_or_create(
        id=source_item_id,
        defaults={
            "organization_id": values["organization_id"],
            "execution_mode": ExecutionMode.LIVE,
            "correlation_id": binding.correlation_id,
            "simulation": False,
            "scenario_id": None,
            "team_run": team_run,
            "parent_work_item": account_item,
            "assigned_role": AgentRole.SOURCE_VERIFIER,
            "work_type": REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
            "subject_type": "SEARCH_CANDIDATE_OBSERVATION",
            "subject_id": graph.target_candidate.id,
            "input_refs": expected_source_refs,
            "required_artifact_schema": {
                "schema_version": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
            },
            "idempotency_key": f"{workflow_id}:source-verifier",
            "priority": 2,
            "status": TeamWorkItemStatus.QUEUED,
            "attempt_count": 0,
            "max_attempts": 1,
            "not_before": now,
            "deadline_at": team_run.deadline_at,
            "agent_definition_version": "canonical-direct-review-source-verifier-v1",
            "prompt_version": run_input.prompt_bundle_version,
            "model_snapshot": run_input.model_bundle_version,
            "toolset_version": run_input.toolset_version,
            "output_artifact_ids": [],
        },
    )
    if source_created:
        source_item.full_clean()
        source_item.save()
    if (
        (
            not account_created
            and (
                account_item.team_run_id != team_run.id
                or account_item.output_artifact_ids != [str(account_artifact_id)]
                or account_item.status != TeamWorkItemStatus.SUCCEEDED
            )
        )
        or (
            not artifact_created
            and (
                account_artifact.content_hash != account_hash
                or account_artifact.structured_payload != account_payload.model_dump(mode="json")
            )
        )
        or (
            not source_created
            and (
                source_item.team_run_id != team_run.id
                or source_item.parent_work_item_id != account_item.id
                or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
                or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
                or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
                or source_item.subject_id != graph.target_candidate.id
                or source_item.input_refs != expected_source_refs
                or source_item.required_artifact_schema
                != {"schema_version": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1}
                or source_item.idempotency_key != f"{workflow_id}:source-verifier"
                or source_item.agent_definition_version
                != "canonical-direct-review-source-verifier-v1"
                or source_item.prompt_version != run_input.prompt_bundle_version
                or source_item.model_snapshot != run_input.model_bundle_version
                or source_item.toolset_version != run_input.toolset_version
                or source_item.max_attempts != 1
                or source_item.status
                not in {
                    TeamWorkItemStatus.QUEUED,
                    TeamWorkItemStatus.RUNNING,
                    TeamWorkItemStatus.SUCCEEDED,
                }
            )
        )
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_RUNTIME_GRAPH_DRIFT",
            "receipt-bound Account/SourceVerifier runtime rows drifted",
        )
    if team_run.work_items.count() != 2:
        _fail(
            "CANONICAL_DIRECT_REVIEW_WORK_ITEM_COUNT_INVALID",
            "direct-review TeamRun must own exactly two WorkItems",
        )
    return CanonicalDirectReviewPreparationV1(
        run_input=run_input,
        created=created,
        account_application_artifact_ref=f"agent-artifact:{account_artifact.id}",
        account_application_artifact_hash=f"sha256:{account_hash}",
    )


def _ids_from_run_input(
    run: CanonicalDirectReviewSourceVerifierRunInputV1,
) -> dict[str, uuid.UUID]:
    return {
        "organization_id": _uuid_ref(run.organization_id, prefix="organization", field="org"),
        "target_run_id": _uuid_ref(run.search_run_ref, prefix="search-run", field="run"),
        "target_candidate_id": _uuid_ref(
            run.candidate_observation_ref,
            prefix="search-candidate-observation",
            field="candidate",
        ),
        "registry_attempt_id": _uuid_ref(
            run.registry_attempt_ref,
            prefix="jiangsu-official-registry-attempt",
            field="registry",
        ),
        "profile_attempt_id": _uuid_ref(
            run.issuer_profile_attempt_ref,
            prefix="cninfo-issuer-profile-attempt",
            field="profile",
        ),
        "identity_bundle_id": _uuid_ref(
            run.identity_bundle_ref,
            prefix="legal-entity-identity-evidence-bundle",
            field="bundle",
        ),
        "registry_snapshot_id": _uuid_ref(
            run.registry_evidence_snapshot_ref,
            prefix="source-evidence-snapshot",
            field="registry snapshot",
        ),
        "entity_id": _uuid_ref(
            run.legal_entity_ref,
            prefix="legal-entity-identity",
            field="entity",
        ),
        "source_run_id": _uuid_ref(
            run.source_search_run_ref,
            prefix="search-run",
            field="source run",
        ),
        "source_candidate_id": _uuid_ref(
            run.source_candidate_observation_ref,
            prefix="search-candidate-observation",
            field="source candidate",
        ),
        "source_fetch_attempt_id": _uuid_ref(
            run.source_fetch_attempt_ref,
            prefix="source-fetch-attempt",
            field="fetch",
        ),
        "source_fetch_pin_id": _uuid_ref(
            run.source_fetch_authority_pin_ref,
            prefix="canonical-source-fetch-v2-authority-pin",
            field="pin",
        ),
        "source_snapshot_id": _uuid_ref(
            run.source_evidence_snapshot_ref,
            prefix="source-evidence-snapshot",
            field="source snapshot",
        ),
        "related_observation_id": _uuid_ref(
            run.related_entity_observation_ref,
            prefix="related-entity-observation-attempt",
            field="related observation",
        ),
        "target_discovery_id": _uuid_ref(
            run.related_target_discovery_attempt_ref,
            prefix="related-target-discovery-attempt",
            field="target discovery",
        ),
    }


@transaction.atomic
def load_canonical_direct_review_agent_input_v1(
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
) -> CanonicalDirectReviewAgentInputV1:
    try:
        assert_canonical_direct_review_model_manifest_v1(
            run_input.model_manifest,
            require_approved_live_model=(run_input.model_manifest.provider != "offline"),
        )
    except RuntimeError as exc:
        raise CanonicalDirectReviewDjangoPortError(
            "CANONICAL_DIRECT_REVIEW_MODEL_MANIFEST_DRIFT",
            "prepared model manifest differs from this Worker environment",
        ) from exc
    ids = _ids_from_run_input(run_input)
    graph = _load_exact_graph(**ids)
    team_run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team run")
    source_item_id = _uuid_ref(
        run_input.source_verifier_work_item_ref,
        prefix="team-work-item",
        field="source item",
    )
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=team_run_id,
            organization_id=ids["organization_id"],
        )
        source_item = TeamWorkItem.objects.select_for_update().get(
            id=source_item_id,
            organization_id=ids["organization_id"],
            team_run=team_run,
        )
    except (TeamRun.DoesNotExist, TeamWorkItem.DoesNotExist) as exc:
        raise CanonicalDirectReviewDjangoPortError(
            "CANONICAL_DIRECT_REVIEW_PREPARED_RUNTIME_NOT_FOUND",
            "prepared TeamRun or SourceVerifier WorkItem is absent",
        ) from exc
    expected = _run_input(
        graph=graph,
        team_run_id=team_run.id,
        account_item_id=_uuid_ref(
            run_input.account_researcher_work_item_ref,
            prefix="team-work-item",
            field="account item",
        ),
        source_item_id=source_item.id,
        workflow_id=team_run.child_workflow_id,
    )
    if (
        expected != run_input
        or team_run.usage.get("run_input") != run_input.model_dump(mode="json")
        or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
        or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or source_item.subject_id != graph.target_candidate.id
        or source_item.prompt_version != run_input.prompt_bundle_version
        or source_item.model_snapshot != run_input.model_bundle_version
        or source_item.toolset_version != run_input.toolset_version
        or source_item.max_attempts != 1
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_PREPARED_RUNTIME_STALE",
            "prepared run no longer matches exact receipts",
        )
    if team_run.status == TeamRunStatus.QUEUED and source_item.status == TeamWorkItemStatus.QUEUED:
        started = timezone.now()
        team_run.status = TeamRunStatus.RUNNING
        team_run.started_at = started
        team_run.full_clean()
        team_run.save(update_fields=["status", "started_at", "updated_at"])
        source_item.status = TeamWorkItemStatus.RUNNING
        source_item.attempt_count = 1
        source_item.full_clean()
        source_item.save(update_fields=["status", "attempt_count", "updated_at"])
    elif not (
        team_run.status == TeamRunStatus.RUNNING
        and source_item.status == TeamWorkItemStatus.RUNNING
        and source_item.attempt_count == 1
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_RUNTIME_NOT_EXECUTABLE",
            "prepared TeamRun/WorkItem is not in its one-shot executable state",
        )
    return _agent_input(
        graph=graph,
        team_run_id=team_run.id,
        source_item_id=source_item.id,
        evidence_index_ref=run_input.evidence_index_ref,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
    )


@transaction.atomic
def persist_canonical_direct_review_proposal_v1(
    write: CanonicalDirectReviewProposalWriteV1,
) -> CanonicalDirectReviewProposalReceiptV1:
    run = write.run_input
    ids = _ids_from_run_input(run)
    from growth_runtime.canonical_direct_review_source_verifier_production import (
        produce_canonical_direct_review_source_verifier_v1,
    )
    from journeys.canonical_direct_review_application import (
        canonical_artifact_application_fence_hash,
    )

    production = produce_canonical_direct_review_source_verifier_v1(
        organization_id=ids["organization_id"],
        search_run_id=ids["target_run_id"],
        candidate_observation_id=ids["target_candidate_id"],
        registry_attempt_id=ids["registry_attempt_id"],
        issuer_profile_attempt_id=ids["profile_attempt_id"],
        identity_bundle_id=ids["identity_bundle_id"],
        registry_evidence_snapshot_id=ids["registry_snapshot_id"],
        legal_entity_id=ids["entity_id"],
        source_search_run_id=ids["source_run_id"],
        source_candidate_observation_id=ids["source_candidate_id"],
        source_fetch_attempt_id=ids["source_fetch_attempt_id"],
        source_fetch_authority_pin_id=ids["source_fetch_pin_id"],
        source_evidence_snapshot_id=ids["source_snapshot_id"],
        related_entity_observation_id=ids["related_observation_id"],
        related_target_discovery_attempt_id=ids["target_discovery_id"],
        team_run_id=_uuid_ref(run.team_run_id, prefix="team-run", field="team run"),
        account_researcher_work_item_id=_uuid_ref(
            run.account_researcher_work_item_ref,
            prefix="team-work-item",
            field="account item",
        ),
        source_verifier_work_item_id=_uuid_ref(
            run.source_verifier_work_item_ref,
            prefix="team-work-item",
            field="source item",
        ),
        proposal_write=write,
    )
    artifact = AgentArtifact.objects.get(
        id=production.artifact_id,
        organization_id=ids["organization_id"],
    )
    application = ArtifactApplication.objects.get(
        id=production.proposal_application_id,
        organization_id=ids["organization_id"],
    )
    return CanonicalDirectReviewProposalReceiptV1(
        organization_id=run.organization_id,
        team_run_id=run.team_run_id,
        source_verifier_work_item_ref=run.source_verifier_work_item_ref,
        candidate_observation_ref=run.candidate_observation_ref,
        artifact_ref=f"agent-artifact:{artifact.id}",
        artifact_content_hash=f"sha256:{artifact.content_hash}",
        application_ref=f"artifact-application:{application.id}",
        application_hash=canonical_artifact_application_fence_hash(application),
        write_hash=write.write_hash,
        replayed=production.replayed,
    )


@transaction.atomic
def finalize_canonical_direct_review_run_v1(
    request: CanonicalDirectReviewFinalizeRequestV1,
) -> CanonicalDirectReviewFinalizeReceiptV1:
    run_input = request.result.run_input
    organization_id = _uuid_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization",
    )
    team_run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team run")
    team_run = TeamRun.objects.select_for_update().get(
        id=team_run_id,
        organization_id=organization_id,
    )
    expected_usage = {
        "result": request.result.model_dump(mode="json"),
        "result_hash": request.result_hash,
    }
    if team_run.status == TeamRunStatus.COMPLETED:
        if team_run.usage.get(CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1) != expected_usage:
            _fail(
                "CANONICAL_DIRECT_REVIEW_FINALIZE_REPLAY_DRIFT",
                "completed TeamRun differs from finalization replay",
            )
    elif team_run.status == TeamRunStatus.RUNNING:
        team_run.status = TeamRunStatus.COMPLETED
        team_run.outcome = TeamRunOutcome.PROGRESSED
        team_run.completed_at = timezone.now()
        team_run.result_refs = [
            request.result.proposal_receipt.artifact_ref,
            request.result.proposal_receipt.application_ref,
        ]
        usage = dict(team_run.usage)
        usage[CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1] = expected_usage
        team_run.usage = usage
        team_run.error_code = ""
        team_run.full_clean()
        team_run.save(
            update_fields=[
                "status",
                "outcome",
                "completed_at",
                "result_refs",
                "usage",
                "error_code",
                "updated_at",
            ]
        )
    else:
        _fail(
            "CANONICAL_DIRECT_REVIEW_FINALIZE_STATE_INVALID",
            "TeamRun is not RUNNING or an exact completed replay",
        )
    return CanonicalDirectReviewFinalizeReceiptV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        result_hash=request.result_hash,
    )


@transaction.atomic
def fail_canonical_direct_review_run_v1(
    request: CanonicalDirectReviewFailureRequestV1,
) -> CanonicalDirectReviewFailureReceiptV1:
    run = request.run_input
    organization_id = _uuid_ref(run.organization_id, prefix="organization", field="organization")
    team_run_id = _uuid_ref(run.team_run_id, prefix="team-run", field="team run")
    source_item_id = _uuid_ref(
        run.source_verifier_work_item_ref,
        prefix="team-work-item",
        field="source item",
    )
    team_run = TeamRun.objects.select_for_update().get(
        id=team_run_id,
        organization_id=organization_id,
    )
    source_item = TeamWorkItem.objects.select_for_update().get(
        id=source_item_id,
        organization_id=organization_id,
        team_run=team_run,
    )
    failure = {
        "stage": request.stage.value,
        "error_code": request.error_code,
        "failure_hash": request.failure_hash,
        "terminal_status": request.terminal_status,
    }
    existing = team_run.usage.get(CANONICAL_DIRECT_REVIEW_FAILURE_USAGE_KEY_V1)
    expected_team_status = (
        TeamRunStatus.CANCELLED if request.terminal_status == "CANCELLED" else TeamRunStatus.FAILED
    )
    expected_item_status = (
        TeamWorkItemStatus.CANCELLED
        if request.terminal_status == "CANCELLED"
        else TeamWorkItemStatus.FAILED
    )
    if team_run.status == expected_team_status:
        if existing != failure or source_item.status != expected_item_status:
            _fail(
                "CANONICAL_DIRECT_REVIEW_FAILURE_REPLAY_DRIFT",
                "failed TeamRun differs from failure replay",
            )
    elif team_run.status in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        now = timezone.now()
        if source_item.status in {
            TeamWorkItemStatus.QUEUED,
            TeamWorkItemStatus.RUNNING,
            TeamWorkItemStatus.RETRY_WAIT,
        }:
            source_item.status = expected_item_status
            source_item.error_code = request.error_code
            source_item.full_clean()
            source_item.save(update_fields=["status", "error_code", "updated_at"])
        team_run.status = expected_team_status
        team_run.outcome = (
            TeamRunOutcome.NOOP
            if request.terminal_status == "CANCELLED"
            else TeamRunOutcome.BLOCKED
        )
        team_run.error_code = request.error_code
        team_run.completed_at = now
        usage = dict(team_run.usage)
        usage[CANONICAL_DIRECT_REVIEW_FAILURE_USAGE_KEY_V1] = failure
        team_run.usage = usage
        team_run.full_clean()
        team_run.save(
            update_fields=[
                "status",
                "outcome",
                "error_code",
                "completed_at",
                "usage",
                "updated_at",
            ]
        )
    else:
        _fail(
            "CANONICAL_DIRECT_REVIEW_FAILURE_STATE_INVALID",
            "terminal non-failed TeamRun cannot be rewritten as failure",
        )
    return CanonicalDirectReviewFailureReceiptV1(
        organization_id=run.organization_id,
        team_run_id=run.team_run_id,
        source_verifier_work_item_ref=run.source_verifier_work_item_ref,
        stage=request.stage,
        error_code=request.error_code,
        failure_hash=request.failure_hash,
        status=request.terminal_status,
    )


class DjangoCanonicalDirectReviewRuntimePortV1:
    async def load_agent_input(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewAgentInputV1:
        return await sync_to_async(load_canonical_direct_review_agent_input_v1)(run_input)

    async def persist_proposal(
        self,
        write: CanonicalDirectReviewProposalWriteV1,
    ) -> CanonicalDirectReviewProposalReceiptV1:
        return await sync_to_async(persist_canonical_direct_review_proposal_v1)(write)

    async def finalize_run(
        self,
        request: CanonicalDirectReviewFinalizeRequestV1,
    ) -> CanonicalDirectReviewFinalizeReceiptV1:
        return await sync_to_async(finalize_canonical_direct_review_run_v1)(request)

    async def fail_run(
        self,
        request: CanonicalDirectReviewFailureRequestV1,
    ) -> CanonicalDirectReviewFailureReceiptV1:
        return await sync_to_async(fail_canonical_direct_review_run_v1)(request)


__all__ = [
    "CANONICAL_DIRECT_REVIEW_ACCOUNT_WORK_TYPE_V1",
    "CANONICAL_DIRECT_REVIEW_FAILURE_USAGE_KEY_V1",
    "CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1",
    "CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1",
    "CanonicalDirectReviewDjangoPortError",
    "CanonicalDirectReviewPreparationV1",
    "DjangoCanonicalDirectReviewRuntimePortV1",
    "fail_canonical_direct_review_run_v1",
    "finalize_canonical_direct_review_run_v1",
    "load_canonical_direct_review_agent_input_v1",
    "persist_canonical_direct_review_proposal_v1",
    "prepare_canonical_direct_review_source_verifier_run_v1",
]
