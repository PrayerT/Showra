"""Deterministic producer for the receipt-typed direct-review SourceVerifier.

The persistence boundary accepts explicit durable IDs plus the complete,
hash-closed proposal write emitted by the one-request/no-tool Temporal Agent
Workflow.  It rehydrates
every hash via frozen consumer boundaries, binds the semantic output to exact
receipts, persists one proposal-only Artifact and generic ArtifactApplication,
and performs the additive strict DB validation before the transaction may
commit.  It performs no model, Provider, network, page, Journey, buyer-signal,
or customer-side operation itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1,
    CanonicalSourceFetchRelatedReceiptBindingV1,
    JiangsuRegistryIdentityReceiptBindingV1,
    build_canonical_direct_review_source_verifier_application_v1,
    materialize_canonical_direct_review_source_verification_artifact_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewAgentInputV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    build_canonical_direct_review_agent_input_v1,
    canonical_direct_review_predicate_evidence_v1,
    canonical_direct_review_runtime_hash_v1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
)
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
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    RelatedEntityObservationAttempt,
    SearchCandidateObservation,
    SearchRun,
    SourceEvidenceSnapshot,
)
from market_research.related_entity_observation_exact_operation import (
    load_committed_related_entity_observation_v1,
)
from providers.contracts import canonical_sha256
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

PRODUCTION_RECEIPT_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-source-verifier-production-receipt.v1"
)


class CanonicalDirectReviewSourceVerifierProductionError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise CanonicalDirectReviewSourceVerifierProductionError(reason_code, message)


def _uuid(value: UUID | str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_PRODUCTION_REF_INVALID",
            "an explicit production receipt ID is not a UUID",
        ) from exc


def _assert_exact_proposal_write(
    *,
    proposal_write: CanonicalDirectReviewProposalWriteV1,
    expected_run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    expected_agent_input: CanonicalDirectReviewAgentInputV1,
) -> None:
    """Reject any model-visible or server receipt drift before domain writes."""

    if (
        not isinstance(proposal_write, CanonicalDirectReviewProposalWriteV1)
        or proposal_write.write_hash
        != canonical_direct_review_runtime_hash_v1(
            proposal_write.model_dump(mode="json", exclude={"write_hash"})
        )
        or proposal_write.run_input != expected_run_input
        or proposal_write.agent_input != expected_agent_input
        or tuple(item.predicate for item in proposal_write.semantic_decisions.decisions)
        != SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_AGENT_INPUT_MISMATCH",
            "model-visible input, semantic output, or proposal write hash drifted",
        )


def _load_target_discovery(*, organization_id: UUID, attempt_id: UUID, candidate_id: UUID):
    try:
        from market_research.related_target_discovery_exact_operation import (
            load_committed_related_target_discovery_v1,
        )
    except ImportError as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_TARGET_DISCOVERY_RECEIPT_REQUIRED",
            "observation-bound target discovery exact operation is not installed",
        ) from exc
    try:
        return load_committed_related_target_discovery_v1(
            organization_id=organization_id,
            related_target_discovery_attempt_id=attempt_id,
            target_candidate_observation_id=candidate_id,
        )
    except ValueError as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_TARGET_DISCOVERY_RECEIPT_INVALID",
            "observation-bound target discovery receipt failed revalidation",
        ) from exc


@dataclass(frozen=True, slots=True)
class CanonicalDirectReviewSourceVerifierProductionReceiptV1:
    organization_id: UUID
    team_run_id: UUID
    source_verifier_work_item_id: UUID
    candidate_observation_id: UUID
    artifact_id: UUID
    artifact_content_hash: str
    proposal_application_id: UUID
    proposal_application_request_hash: str
    replayed: bool
    receipt_hash: str

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": PRODUCTION_RECEIPT_SCHEMA_V1,
            "organization_id": str(self.organization_id),
            "team_run_id": str(self.team_run_id),
            "source_verifier_work_item_id": str(self.source_verifier_work_item_id),
            "candidate_observation_id": str(self.candidate_observation_id),
            "artifact_id": str(self.artifact_id),
            "artifact_content_hash": self.artifact_content_hash,
            "proposal_application_id": str(self.proposal_application_id),
            "proposal_application_request_hash": (self.proposal_application_request_hash),
            "replayed": self.replayed,
            "qualification_grant": False,
            "buyer_signal_authorization": "NONE",
            "page_authorization": "NONE",
            "interaction_authorization": "NONE",
            "journey_authorization": "NONE",
            "delivery_authorization": "NONE",
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
            "receipt_hash": self.receipt_hash,
        }


def _receipt(
    *,
    artifact: AgentArtifact,
    application: ArtifactApplication,
    application_request_hash: str,
    replayed: bool,
) -> CanonicalDirectReviewSourceVerifierProductionReceiptV1:
    document = {
        "schema_version": PRODUCTION_RECEIPT_SCHEMA_V1,
        "organization_id": str(artifact.organization_id),
        "team_run_id": str(artifact.team_run_id),
        "source_verifier_work_item_id": str(artifact.work_item_id),
        "candidate_observation_id": str(application.target_entity_id),
        "artifact_id": str(artifact.id),
        "artifact_content_hash": artifact.content_hash,
        "proposal_application_id": str(application.id),
        "proposal_application_request_hash": application_request_hash,
        "qualification_grant": False,
        "buyer_signal_authorization": "NONE",
        "page_authorization": "NONE",
        "interaction_authorization": "NONE",
        "journey_authorization": "NONE",
        "delivery_authorization": "NONE",
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return CanonicalDirectReviewSourceVerifierProductionReceiptV1(
        organization_id=artifact.organization_id,
        team_run_id=artifact.team_run_id,
        source_verifier_work_item_id=artifact.work_item_id,
        candidate_observation_id=application.target_entity_id,
        artifact_id=artifact.id,
        artifact_content_hash=artifact.content_hash,
        proposal_application_id=application.id,
        proposal_application_request_hash=application_request_hash,
        replayed=replayed,
        receipt_hash=canonical_sha256(document),
    )


@transaction.atomic
def produce_canonical_direct_review_source_verifier_v1(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    registry_attempt_id: UUID | str,
    issuer_profile_attempt_id: UUID | str,
    identity_bundle_id: UUID | str,
    registry_evidence_snapshot_id: UUID | str,
    legal_entity_id: UUID | str,
    source_search_run_id: UUID | str,
    source_candidate_observation_id: UUID | str,
    source_fetch_attempt_id: UUID | str,
    source_fetch_authority_pin_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    related_entity_observation_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    team_run_id: UUID | str,
    account_researcher_work_item_id: UUID | str,
    source_verifier_work_item_id: UUID | str,
    proposal_write: CanonicalDirectReviewProposalWriteV1,
) -> CanonicalDirectReviewSourceVerifierProductionReceiptV1:
    """Persist/replay one exact proposal after the dedicated Agent request."""

    if not isinstance(proposal_write, CanonicalDirectReviewProposalWriteV1):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_AGENT_WRITE_REQUIRED",
            "the complete typed Temporal Agent proposal write is required",
        )
    if tuple(item.predicate for item in proposal_write.semantic_decisions.decisions) != (
        SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    ) or proposal_write.write_hash != canonical_direct_review_runtime_hash_v1(
        proposal_write.model_dump(mode="json", exclude={"write_hash"})
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_AGENT_WRITE_INVALID",
            "Agent proposal order or write hash is invalid",
        )

    ids = {
        key: _uuid(value)
        for key, value in {
            "organization": organization_id,
            "target_run": search_run_id,
            "target_candidate": candidate_observation_id,
            "registry_attempt": registry_attempt_id,
            "profile_attempt": issuer_profile_attempt_id,
            "identity_bundle": identity_bundle_id,
            "registry_snapshot": registry_evidence_snapshot_id,
            "entity": legal_entity_id,
            "source_run": source_search_run_id,
            "source_candidate": source_candidate_observation_id,
            "source_fetch_attempt": source_fetch_attempt_id,
            "source_fetch_pin": source_fetch_authority_pin_id,
            "source_snapshot": source_evidence_snapshot_id,
            "related_observation": related_entity_observation_id,
            "target_discovery": related_target_discovery_attempt_id,
            "team_run": team_run_id,
            "account_item": account_researcher_work_item_id,
            "source_item": source_verifier_work_item_id,
        }.items()
    }
    try:
        target_run = (
            SearchRun.objects.select_for_update()
            .select_related("study")
            .get(
                id=ids["target_run"],
                organization_id=ids["organization"],
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        target_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=ids["target_candidate"],
            organization_id=ids["organization"],
            search_run=target_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        entity = LegalEntityIdentity.objects.select_for_update().get(
            id=ids["entity"],
            organization_id=ids["organization"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        registry_snapshot = SourceEvidenceSnapshot.objects.select_for_update().get(
            id=ids["registry_snapshot"],
            organization_id=ids["organization"],
            candidate_observation=target_candidate,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        identity_bundle = LegalEntityIdentityEvidenceBundle.objects.select_for_update().get(
            id=ids["identity_bundle"],
            organization_id=ids["organization"],
            candidate_observation=target_candidate,
            legal_entity=entity,
            registry_attempt_id=ids["registry_attempt"],
            issuer_profile_attempt_id=ids["profile_attempt"],
            registry_snapshot=registry_snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_run = (
            SearchRun.objects.select_for_update()
            .select_related("study")
            .get(
                id=ids["source_run"],
                organization_id=ids["organization"],
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=ids["source_candidate"],
            organization_id=ids["organization"],
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update()
            .select_related("source_fetch_attempt")
            .get(
                id=ids["source_snapshot"],
                organization_id=ids["organization"],
                candidate_observation=source_candidate,
                source_fetch_attempt_id=ids["source_fetch_attempt"],
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.select_for_update().get(
            id=ids["source_fetch_pin"],
            organization_id=ids["organization"],
            source_fetch_attempt_id=ids["source_fetch_attempt"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        related = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=ids["related_observation"],
            organization_id=ids["organization"],
            source_candidate_observation=source_candidate,
            source_evidence_snapshot=source_snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=ids["team_run"],
            organization_id=ids["organization"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        account_item = TeamWorkItem.objects.select_for_update().get(
            id=ids["account_item"],
            organization_id=ids["organization"],
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_item = TeamWorkItem.objects.select_for_update().get(
            id=ids["source_item"],
            organization_id=ids["organization"],
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        LegalEntityIdentity.DoesNotExist,
        LegalEntityIdentityEvidenceBundle.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_PRODUCTION_GRAPH_NOT_FOUND",
            "an explicit receipt row is absent or outside the organization",
        ) from exc
    source_fetch_attempt = source_snapshot.source_fetch_attempt
    if source_fetch_attempt is None:
        _fail(
            "DIRECT_REVIEW_PRODUCTION_SOURCE_FETCH_REQUIRED",
            "source snapshot lost its canonical fetch attempt",
        )
    identity = load_applied_jiangsu_registry_identity_evidence_v1(
        organization_id=ids["organization"],
        registry_attempt_id=ids["registry_attempt"],
        source_evidence_snapshot_id=registry_snapshot.id,
        legal_entity_id=entity.id,
    )
    registry = load_committed_jiangsu_official_registry_evidence_v1(
        organization_id=ids["organization"],
        registry_attempt_id=ids["registry_attempt"],
    )
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=ids["organization"],
        profile_attempt_id=ids["profile_attempt"],
        candidate_observation_id=target_candidate.id,
    )
    committed_related = load_committed_related_entity_observation_v1(
        organization_id=ids["organization"],
        observation_attempt_id=related.id,
    )
    target_discovery = _load_target_discovery(
        organization_id=ids["organization"],
        attempt_id=ids["target_discovery"],
        candidate_id=target_candidate.id,
    )
    span_matches = tuple(
        item
        for item in source_snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == related.span_ref
    )
    relation_context = source_snapshot.sanitized_content[
        related.relation_context_start_char_offset : related.relation_context_end_char_offset
    ].strip()
    if (
        identity.identity_bundle_id != identity_bundle.id
        or target_candidate.resolved_identity_id != entity.id
        or source_candidate.id == target_candidate.id
        or source_run.study_id != target_run.study_id
        or target_discovery.related_entity_observation_id != related.id
        or target_discovery.related_entity_observation_result_hash
        != committed_related.observation_result_hash
        or target_discovery.source_search_run_id != source_run.id
        or target_discovery.source_search_run_query_hash != source_run.query_hash
        or target_discovery.source_candidate_observation_id != source_candidate.id
        or target_discovery.source_evidence_snapshot_id != source_snapshot.id
        or target_discovery.source_evidence_snapshot_hash != source_snapshot.snapshot_hash
        or target_discovery.source_text_span_set_hash != source_snapshot.text_span_set_hash
        or target_discovery.source_span_ref != related.span_ref
        or len(span_matches) != 1
        or target_discovery.source_span_text_hash != span_matches[0]["text_hash"]
        or target_discovery.target_search_run_id != target_run.id
        or target_discovery.target_search_run_query_hash != target_run.query_hash
        or target_discovery.target_candidate_observation_id != target_candidate.id
        or target_discovery.target_profile_attempt_id != profile.profile_attempt_id
        or not relation_context
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_EXACT_LINEAGE_MISMATCH",
            "source/target/identity discovery receipts do not form one exact graph",
        )
    identity_binding = JiangsuRegistryIdentityReceiptBindingV1(
        registry_attempt_ref=f"jiangsu-official-registry-attempt:{registry.registry_attempt_id}",
        registry_result_hash=registry.registry_result_hash,
        registry_document_hash=registry.registry_document_hash,
        registry_provider_receipt_hash=registry.result.provider_receipt_payload_hash,
        registry_request_hash=registry.result.request_hash,
        registry_authority_ref=registry.authority_ref,
        registry_authority_hash=registry.authority_hash,
        registry_source_id=registry_snapshot.source_id,
        registry_source_policy_hash=registry_snapshot.source_policy_hash,
        issuer_profile_attempt_ref=(f"cninfo-issuer-profile-attempt:{profile.profile_attempt_id}"),
        issuer_profile_result_hash=profile.profile_result_hash,
        issuer_profile_request_hash=profile.result.request_hash,
        issuer_profile_allowlist_hash=profile.result.allowlisted_profile_hash,
        identity_bundle_ref=(f"legal-entity-identity-evidence-bundle:{identity_bundle.id}"),
        identity_bundle_hash=identity_bundle.application_hash,
        legal_entity_ref=f"legal-entity-identity:{entity.id}",
        legal_entity_hash=entity.identity_hash,
        evidence_snapshot_ref=f"source-evidence-snapshot:{registry_snapshot.id}",
        evidence_snapshot_hash=registry_snapshot.snapshot_hash,
        evidence_content_hash=registry_snapshot.source_content_hash,
    )
    direct_binding = CanonicalSourceFetchRelatedReceiptBindingV1(
        source_search_run_ref=f"search-run:{source_run.id}",
        source_search_run_query_hash=source_run.query_hash,
        source_search_run_study_scope_hash=source_run.study.research_scope_hash,
        source_candidate_observation_ref=(f"search-candidate-observation:{source_candidate.id}"),
        source_candidate_observation_hash=source_candidate.observation_hash,
        source_candidate_ref_set_hash=source_candidate.source_ref_set_hash,
        source_fetch_attempt_ref=f"source-fetch-attempt:{source_fetch_attempt.id}",
        source_fetch_reservation_hash=source_fetch_attempt.reservation_hash,
        source_fetch_execution_request_hash=(source_fetch_attempt.execution_request_hash),
        source_fetch_staged_result_hash=source_fetch_attempt.staged_result_hash,
        source_fetch_receipt_hash=(source_fetch_attempt.provider_receipt_payload_hash),
        source_fetch_authority_pin_ref=(
            f"canonical-source-fetch-v2-authority-pin:{authority_pin.id}"
        ),
        source_fetch_authority_pin_hash=authority_pin.authority_pin_hash,
        evidence_snapshot_ref=f"source-evidence-snapshot:{source_snapshot.id}",
        evidence_snapshot_hash=source_snapshot.snapshot_hash,
        evidence_content_hash=source_snapshot.source_content_hash,
        sanitized_content_hash=source_snapshot.sanitized_content_hash,
        text_span_set_hash=source_snapshot.text_span_set_hash,
        span_ref=related.span_ref,
        span_text_hash=span_matches[0]["text_hash"],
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
    try:
        stored_run_input = CanonicalDirectReviewSourceVerifierRunInputV1.model_validate(
            team_run.usage.get("run_input")
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_PRODUCTION_RUN_INPUT_INVALID",
            "TeamRun lost its hash-closed direct-review input",
        ) from exc
    predicate_evidence = canonical_direct_review_predicate_evidence_v1(
        registry_evidence_snapshot_ref=identity_binding.evidence_snapshot_ref,
        registry_evidence_snapshot_hash=identity_binding.evidence_snapshot_hash,
        identity_bundle_ref=identity_binding.identity_bundle_ref,
        identity_bundle_hash=identity_binding.identity_bundle_hash,
        registry_status_label=registry.result.registry_status_label,
        registry_legal_name=registry.result.legal_name,
        issuer_profile_legal_name=profile.result.legal_name,
        issuer_profile_domain=profile.result.official_domain_hint,
        identity_domain=entity.official_domain,
        related_entity_observation_ref=direct_binding.related_entity_observation_ref,
        related_entity_result_hash=direct_binding.related_entity_result_hash,
        source_span_ref=direct_binding.span_ref,
        relation_context=relation_context,
    )
    expected_agent_input = build_canonical_direct_review_agent_input_v1(
        organization_id=f"organization:{ids['organization']}",
        team_run_id=f"team-run:{team_run.id}",
        source_verifier_work_item_ref=f"team-work-item:{source_item.id}",
        candidate_observation_ref=f"search-candidate-observation:{target_candidate.id}",
        search_run_ref=f"search-run:{target_run.id}",
        evidence_index_ref=stored_run_input.evidence_index_ref,
        prompt_bundle_version=source_item.prompt_version,
        model_bundle_version=source_item.model_snapshot,
        predicate_evidence=predicate_evidence,
    )
    _assert_exact_proposal_write(
        proposal_write=proposal_write,
        expected_run_input=stored_run_input,
        expected_agent_input=expected_agent_input,
    )
    if (
        stored_run_input.workflow_id != team_run.child_workflow_id
        or stored_run_input.organization_id != f"organization:{ids['organization']}"
        or stored_run_input.team_run_id != f"team-run:{team_run.id}"
        or stored_run_input.account_researcher_work_item_ref != f"team-work-item:{account_item.id}"
        or stored_run_input.source_verifier_work_item_ref != f"team-work-item:{source_item.id}"
        or stored_run_input.search_run_ref != f"search-run:{target_run.id}"
        or stored_run_input.search_run_query_hash != target_run.query_hash
        or stored_run_input.candidate_observation_ref
        != f"search-candidate-observation:{target_candidate.id}"
        or stored_run_input.candidate_observation_hash != target_candidate.observation_hash
        or stored_run_input.registry_attempt_ref != identity_binding.registry_attempt_ref
        or stored_run_input.issuer_profile_attempt_ref
        != identity_binding.issuer_profile_attempt_ref
        or stored_run_input.identity_bundle_ref != identity_binding.identity_bundle_ref
        or stored_run_input.identity_bundle_hash != identity_binding.identity_bundle_hash
        or stored_run_input.registry_evidence_snapshot_ref != identity_binding.evidence_snapshot_ref
        or stored_run_input.legal_entity_ref != identity_binding.legal_entity_ref
        or stored_run_input.source_search_run_ref != f"search-run:{source_run.id}"
        or stored_run_input.source_candidate_observation_ref
        != f"search-candidate-observation:{source_candidate.id}"
        or stored_run_input.source_fetch_attempt_ref != direct_binding.source_fetch_attempt_ref
        or stored_run_input.source_fetch_authority_pin_ref
        != direct_binding.source_fetch_authority_pin_ref
        or stored_run_input.source_evidence_snapshot_ref != direct_binding.evidence_snapshot_ref
        or stored_run_input.related_entity_observation_ref
        != direct_binding.related_entity_observation_ref
        or stored_run_input.related_target_discovery_attempt_ref
        != direct_binding.related_target_discovery_attempt_ref
        or stored_run_input.related_target_discovery_result_hash
        != direct_binding.related_target_discovery_result_hash
        or stored_run_input.related_target_discovery_authority_hash
        != direct_binding.related_target_discovery_authority_hash
        or stored_run_input.related_target_discovery_lineage_hash
        != direct_binding.related_target_discovery_lineage_hash
        or stored_run_input.evidence_index_hash != expected_agent_input.evidence_index_hash
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_AGENT_INPUT_MISMATCH",
            "model-visible evidence index or receipt-bound run input drifted",
        )
    artifact_payload = materialize_canonical_direct_review_source_verification_artifact_v1(
        organization_id=str(ids["organization"]),
        team_run_id=str(team_run.id),
        account_researcher_work_item_ref=f"team-work-item:{account_item.id}",
        source_verifier_work_item_ref=f"team-work-item:{source_item.id}",
        study_ref=f"live-shadow-study:{target_run.study_id}",
        candidate_observation_ref=(f"search-candidate-observation:{target_candidate.id}"),
        search_run_ref=f"search-run:{target_run.id}",
        evidence_index_ref=expected_agent_input.evidence_index_ref,
        evidence_index_hash=expected_agent_input.evidence_index_hash,
        prompt_bundle_version=source_item.prompt_version,
        model_bundle_version=source_item.model_snapshot,
        semantic_decisions=proposal_write.semantic_decisions,
        identity_evidence=identity_binding,
        direct_relation_evidence=direct_binding,
    )
    expected_input_refs = [
        ref
        for ref in artifact_payload.all_source_refs()
        if ref != artifact_payload.source_verifier_work_item_ref
    ]
    account_artifacts = AgentArtifact.objects.select_for_update().filter(
        id__in=account_item.output_artifact_ids,
        organization_id=ids["organization"],
        team_run=team_run,
        work_item=account_item,
        producer_role=AgentRole.ACCOUNT_RESEARCHER,
        status=AgentArtifactStatus.ACCEPTED,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    )
    if (
        team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or team_run.runtime_binding_id != target_run.runtime_binding_id
        or team_run.mandate_id != target_run.mandate_id
        or team_run.mandate_version != target_run.mandate_version
        or team_run.correlation_id != target_run.correlation_id
        or account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
        or account_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or account_item.subject_id != target_candidate.id
        or account_item.status != TeamWorkItemStatus.SUCCEEDED
        or account_artifacts.count() != 1
        or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
        or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or source_item.subject_id != target_candidate.id
        or source_item.parent_work_item_id != account_item.id
        or source_item.required_artifact_schema
        != {"schema_version": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1}
        or source_item.input_refs != expected_input_refs
        or source_item.status not in {TeamWorkItemStatus.RUNNING, TeamWorkItemStatus.SUCCEEDED}
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_RUNTIME_LINEAGE_INVALID",
            "TeamRun/WorkItems were not explicitly prepared for this receipt graph",
        )
    content_hash = canonical_payload_hash(artifact_payload)
    existing = (
        AgentArtifact.objects.select_for_update()
        .filter(
            organization_id=ids["organization"],
            work_item=source_item,
            artifact_type=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
            content_hash=content_hash,
        )
        .first()
    )
    replayed = existing is not None
    if existing is None:
        if source_item.status != TeamWorkItemStatus.RUNNING or source_item.output_artifact_ids:
            _fail(
                "DIRECT_REVIEW_PRODUCTION_WORK_ITEM_ALREADY_CONSUMED",
                "SourceVerifier WorkItem cannot accept a new Artifact",
            )
        artifact = AgentArtifact(
            organization_id=ids["organization"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            correlation_id=team_run.correlation_id,
            team_run=team_run,
            work_item=source_item,
            producer_role=AgentRole.SOURCE_VERIFIER,
            artifact_type=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
            schema_version=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
            structured_payload=artifact_payload.model_dump(mode="json"),
            source_refs=list(artifact_payload.all_source_refs()),
            evidence_refs=list(artifact_payload.evidence_snapshot_refs),
            epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
            model_snapshot=source_item.model_snapshot,
            prompt_version=source_item.prompt_version,
            toolset_version=source_item.toolset_version,
            policy_version=(CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1),
            status=AgentArtifactStatus.ACCEPTED,
            reason_codes=list(artifact_payload.reason_codes),
            content_hash=content_hash,
        )
        artifact.full_clean()
        artifact.save()
        source_item.status = TeamWorkItemStatus.SUCCEEDED
        source_item.output_artifact_ids = [str(artifact.id)]
        source_item.error_code = ""
        source_item.full_clean()
        source_item.save(
            update_fields=["status", "output_artifact_ids", "error_code", "updated_at"]
        )
    else:
        artifact = existing
        if (
            artifact.status != AgentArtifactStatus.ACCEPTED
            or artifact.structured_payload != artifact_payload.model_dump(mode="json")
            or artifact.source_refs != list(artifact_payload.all_source_refs())
            or artifact.evidence_refs != list(artifact_payload.evidence_snapshot_refs)
            or source_item.status != TeamWorkItemStatus.SUCCEEDED
            or source_item.output_artifact_ids != [str(artifact.id)]
        ):
            _fail(
                "DIRECT_REVIEW_PRODUCTION_REPLAY_DRIFT",
                "persisted Artifact/WorkItem differs from the exact replay",
            )
    application_request = build_canonical_direct_review_source_verifier_application_v1(
        organization_id=str(ids["organization"]),
        team_run_id=str(team_run.id),
        source_verifier_work_item_ref=f"team-work-item:{source_item.id}",
        candidate_observation_ref=(f"search-candidate-observation:{target_candidate.id}"),
        artifact_ref=f"agent-artifact:{artifact.id}",
        artifact_content_hash=artifact.content_hash,
    )
    application, created = ArtifactApplication.objects.get_or_create(
        organization_id=ids["organization"],
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        correlation_id=team_run.correlation_id,
        artifact=artifact,
        application_type=(CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1),
        target_entity_type=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1,
        target_entity_id=target_candidate.id,
        target_version=1,
        defaults={
            "application_service_version": (
                CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1
            ),
            "policy_version": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1),
        },
    )
    if not created and (
        application.application_service_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1
        or application.policy_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1
    ):
        _fail(
            "DIRECT_REVIEW_PRODUCTION_APPLICATION_DRIFT",
            "proposal ArtifactApplication policy differs from the exact request",
        )
    try:
        application.full_clean()
        from market_research.canonical_direct_review_source_verification import (
            validate_canonical_direct_review_source_verification_artifact_v1,
        )

        validate_canonical_direct_review_source_verification_artifact_v1(
            organization_id=ids["organization"],
            run=target_run,
            entity=entity,
            artifact=artifact,
            evaluated_at=timezone.now(),
        )
    except (ValidationError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerifierProductionError(
            "DIRECT_REVIEW_PRODUCTION_STRICT_VALIDATION_FAILED",
            "persisted proposal failed its additive strict validator",
        ) from exc
    return _receipt(
        artifact=artifact,
        application=application,
        application_request_hash=application_request.application_hash,
        replayed=replayed and not created,
    )


__all__ = [
    "PRODUCTION_RECEIPT_SCHEMA_V1",
    "CanonicalDirectReviewSourceVerifierProductionError",
    "CanonicalDirectReviewSourceVerifierProductionReceiptV1",
    "_assert_exact_proposal_write",
    "produce_canonical_direct_review_source_verifier_v1",
]
