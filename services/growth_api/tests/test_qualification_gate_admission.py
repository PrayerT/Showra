"""P2-4: deterministic qualification gate and LIVE Journey admission.

The downstream gate chain is exercised with fetch-verified evidence only:
a ``REGISTRY_RECORD`` fetch commit sinks the legal-group facts, an
``ORIGIN_FETCH_RECEIPT`` commit supplies evidence for an accepted independent
SourceVerifier WorkItem/Artifact, the deterministic service creates its
``ArtifactApplication`` to the eight-predicate decision, and
``admit_qualified_prospect_journey``
materialises CANARY_CANDIDATE entities as idempotent LIVE ``ProspectJourney``
records under the
``(campaign, normalized_account_key)`` unique key.

The legacy derivation path is tested separately and must not infer direct
account, one-hop or make-or-buy facts from the existence of a buyer signal.

No browser or public API ever sees candidates, evidence bodies or
qualification state here: admission is a pure server-side ledger path.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from experiments.services import create_live_shadow_campaign
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_shadow_encrypted_transfer import (
    ImmutableEncryptedTransferStoreV1,
)
from growth_runtime.source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SOURCE_VERIFICATION,
    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierProposalStatusV3,
)
from journeys.models import (
    DeliveryReadiness,
    EpistemicType,
    EvidenceScope,
    GateOutcome,
    JourneyStatus,
    ProspectJourney,
)
from journeys.services import (
    JourneyApplicationError,
    admit_qualified_prospect_journey,
)
from market_research.models import (
    BuyerSignalType,
    EvidenceLevel,
    LegalEntityOperatingStatus,
    PredicateOutcome,
    QualificationPredicate,
    ShadowRecommendation,
    SourceEvidenceSnapshot,
    canonical_sha256,
)
from market_research.services import (
    SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3,
    MarketResearchQualificationError,
    MarketResearchScopeError,
    _reserve_production_source_fetch_attempt,
    complete_search_run,
    derive_shadow_qualification,
    evaluate_shadow_qualification,
    record_buyer_signal,
    record_candidate_observation,
    record_source_evidence_snapshot,
    resolve_legal_entity,
)
from providers.live_search_contracts import LiveEvidenceLevel
from providers.live_source_fetch_contracts import (
    SourceFetchSnapshotV1,
)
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
from tests.test_live_shadow_production_ledger import _admission
from tests.test_market_research_ledger import (
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    _binding,
    _candidate_dto,
    _commit_page,
    _organization,
    _source_document,
    _source_ref,
    _start_search,
    _study,
)
from tests.test_source_fetch_ledger import (
    _begin_fetch,
    _commit_fetch,
    _fetch_intent,
    _fetch_snapshot_payload,
    _FetchVerifier,
    _frozen_ref_document,
    _stage_snapshot,
)

pytestmark = pytest.mark.django_db

NOTICE_REF = "source-ref-1"
REGISTRY_REF = "source-ref-registry-1"
RULE_VERSION = "shadow-qualification-v1"


def _reserve_fetch_ref(
    *,
    organization,
    run,
    candidate,
    binding,
    source_ref,
    attempt_ordinal: int = 1,
):
    frozen = _frozen_ref_document(candidate, source_ref)
    intent = _fetch_intent(run=run, candidate=candidate, source_ref=source_ref)
    return _reserve_production_source_fetch_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        fetch_provider_binding_id=binding.id,
        source_fetch_intent_ref=intent["source_fetch_intent_ref"],
        attempt_ordinal=attempt_ordinal,
        source_ref=source_ref,
        source_locator_capability_ref=intent["source_locator_capability_ref"],
        source_locator_capability_hash=canonical_sha256(frozen),
    )


def _commit_fetched_evidence(
    *,
    organization,
    run,
    candidate,
    binding,
    study,
    source_ref,
    evidence_level,
    tmp_path,
    now,
    attempt_ordinal: int = 1,
):
    attempt = _reserve_fetch_ref(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
        source_ref=source_ref,
        attempt_ordinal=attempt_ordinal,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt, started_at=now)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
                captured_at=now,
                overrides={"evidence_level": evidence_level},
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)
    evidence = _commit_fetch(
        organization=organization,
        attempt=attempt,
        store=store,
        verifier=verifier,
        staged_result=staged_result,
    )
    assert evidence.fetch_receipt_verified is True
    return evidence


def _qualification_graph(
    slug: str,
    tmp_path,
    *,
    operating_status=LegalEntityOperatingStatus.ACTIVE,
    fetch_registry: bool = True,
    with_signal: bool = True,
    controlled_private_page: bool = False,
):
    organization = _organization(slug)
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(
        organization,
        now=now,
        controlled_private_page=controlled_private_page,
    )
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    notice_ref = _source_ref(suffix="1", now=now)
    registry_ref = _source_ref(suffix="registry-1", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-1",
        source_refs=(notice_ref, registry_ref),
        published_at=notice_ref.published_at,
    )
    page = _commit_page(
        run=run,
        now=now,
        observations=(observation,),
        reserved_cost_micros=(0 if controlled_private_page else 100),
        actual_cost_micros=(0 if controlled_private_page else 80),
    )
    candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-1",
        source_id="official-procurement",
        legal_name_hint="苏州示例电动工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint=None,
        notice_identifier="notice-1",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint="PUBLIC_RFQ",
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref, registry_ref),
    )
    _admission(
        organization,
        binding,
        max_cost_micros_per_request=(0 if controlled_private_page else 1_000),
    )
    _admission(
        organization,
        binding,
        max_cost_micros_per_request=(0 if controlled_private_page else 1_000),
        max_source_fetches=5,
    )
    origin_evidence = _commit_fetched_evidence(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
        study=study,
        source_ref=NOTICE_REF,
        evidence_level="ORIGIN_FETCH_RECEIPT",
        tmp_path=tmp_path,
        now=now,
    )
    if fetch_registry:
        verification_evidence = _commit_fetched_evidence(
            organization=organization,
            run=run,
            candidate=candidate,
            binding=binding,
            study=study,
            source_ref=REGISTRY_REF,
            evidence_level="REGISTRY_RECORD",
            tmp_path=tmp_path,
            attempt_ordinal=2,
            now=now,
        )
    else:
        verification_evidence = record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=_source_document(
                registry_ref,
                evidence_level=LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
                content="苏州示例电动工具有限公司，登记状态存续",
            ),
        )
    entity = resolve_legal_entity(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        verification_evidence_id=verification_evidence.id,
        legal_name="苏州示例电动工具有限公司",
        jurisdiction="CN-JS",
        registration_identifier="91310000677833266F",
        official_domain="https://example-tools.test/",
        operating_status=operating_status,
        verified_at=now,
        aliases=(("TRADE_NAME", "示例工具"),),
    )
    if with_signal:
        record_buyer_signal(
            organization_id=organization.id,
            legal_entity_id=entity.id,
            candidate_observation_id=candidate.id,
            source_evidence_id=origin_evidence.id,
            signal_type=BuyerSignalType.PUBLIC_RFQ,
            signal_identifier="rfq-current",
            published_at=notice_ref.published_at,
            expires_at=now + timedelta(days=5),
            captured_at=now,
            observation_document={"notice_id": "notice-1", "intent": "gear-procurement"},
        )
    return organization, binding, study, run, entity, now


def _qualification_inputs(*, entity):
    signal = entity.buyer_signal_observations.select_related("source_evidence").get()
    registry_evidence = entity.verification_evidence
    outcomes = {code: "PASS" for code in QualificationPredicate.values}
    evidence_by_predicate = {
        QualificationPredicate.LEGAL_ENTITY_STATUS: (registry_evidence.id,),
        QualificationPredicate.REGISTRATION_IDENTITY: (registry_evidence.id,),
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: (registry_evidence.id,),
        QualificationPredicate.DIRECT_ACCOUNT_ROLE: (signal.source_evidence_id,),
        QualificationPredicate.ONE_HOP_DOWNSTREAM: (signal.source_evidence_id,),
        QualificationPredicate.MAKE_OR_BUY: (signal.source_evidence_id,),
        QualificationPredicate.ACTIVE_BUYER_SIGNAL: (signal.source_evidence_id,),
        QualificationPredicate.SIGNAL_FRESHNESS: (signal.source_evidence_id,),
    }
    return signal, outcomes, evidence_by_predicate


def _source_verification_artifact(*, organization, run, entity, now):
    """Persist the accepted LIVE SourceVerifier lineage consumed by the gate."""

    signal, _, evidence_by_predicate = _qualification_inputs(entity=entity)
    candidate = run.candidate_observations.get(resolved_identity=entity)
    existing = (
        AgentArtifact.objects.filter(
            organization=organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            work_item__work_type=REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
            work_item__subject_id=candidate.id,
            team_run__runtime_binding=run.runtime_binding,
            status=AgentArtifactStatus.ACCEPTED,
        )
        .order_by("created_at", "id")
        .first()
    )
    if existing is not None:
        return existing
    team_run = TeamRun.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team=run.runtime_binding.team,
        runtime_binding=run.runtime_binding,
        trigger_type=TeamRunTriggerType.MANUAL_WAKE,
        mandate=run.mandate,
        mandate_version=run.mandate_version,
        portfolio_snapshot_id=run.study.portfolio_snapshot_id,
        limits={"max_work_items": 2, "max_agent_turns": 1},
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"source-verifier-qualification:{run.id}",
        deadline_at=now + timedelta(minutes=5),
    )
    candidate_ref = f"search-candidate-observation:{candidate.id}"
    run_ref = f"search-run:{run.id}"
    evidence_index_ref = f"source-verifier-evidence-index:{candidate.id}"
    account_item = TeamWorkItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        assigned_role=AgentRole.ACCOUNT_RESEARCHER,
        work_type="DISCOVER_AND_SCREEN_ACCOUNTS",
        subject_type="SEARCH_CANDIDATE_OBSERVATION",
        subject_id=candidate.id,
        input_refs=[run_ref, candidate_ref],
        required_artifact_schema={"schema_version": "account-discovery-artifact.v1"},
        idempotency_key=f"account-discovery:{run.id}:{candidate.id}",
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=now,
        deadline_at=now + timedelta(minutes=4),
        agent_definition_version="account-researcher-v1",
        prompt_version="account-researcher-prompts-v1",
        model_snapshot="account-researcher-model-v1",
        toolset_version="account-discovery-tools-v1",
    )
    account_item_ref = f"team-work-item:{account_item.id}"
    verifier_item = TeamWorkItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        parent_work_item=account_item,
        assigned_role=AgentRole.SOURCE_VERIFIER,
        work_type=REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
        subject_type="SEARCH_CANDIDATE_OBSERVATION",
        subject_id=candidate.id,
        input_refs=[run_ref, candidate_ref, account_item_ref, evidence_index_ref],
        required_artifact_schema={"schema_version": SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3},
        idempotency_key=f"source-verification:{run.id}:{candidate.id}",
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=now,
        deadline_at=now + timedelta(minutes=4),
        agent_definition_version="source-verifier-v3",
        prompt_version="source-verifier-prompts-v3",
        model_snapshot="source-verifier-model-v3",
        toolset_version="source-fetch-tools-v3",
    )
    verifier_item_ref = f"team-work-item:{verifier_item.id}"
    proposals: list[SourceVerifierPredicateProposalV3] = []
    for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
        evidence = SourceEvidenceSnapshot.objects.get(id=evidence_by_predicate[predicate.value][0])
        proposals.append(
            SourceVerifierPredicateProposalV3(
                predicate=predicate,
                status=SourceVerifierProposalStatusV3.SUPPORTED,
                source_fetch_attempt_refs=(
                    f"source-fetch-attempt:{evidence.source_fetch_attempt_id}",
                ),
                evidence_snapshot_refs=(f"source-evidence-snapshot:{evidence.id}",),
                evidence_content_hashes=(evidence.source_content_hash.removeprefix("sha256:"),),
                reason_codes=(
                    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[
                        SourceVerifierProposalStatusV3.SUPPORTED
                    ],
                ),
            )
        )
    aggregate_attempt_refs = tuple(
        value for proposal in proposals for value in proposal.source_fetch_attempt_refs
    )
    aggregate_evidence_refs = tuple(
        value for proposal in proposals for value in proposal.evidence_snapshot_refs
    )
    aggregate_content_hashes = tuple(
        value for proposal in proposals for value in proposal.evidence_content_hashes
    )
    payload = SourceVerificationArtifactV3(
        organization_id=str(organization.id),
        team_run_id=str(team_run.id),
        source_verifier_work_item_ref=verifier_item_ref,
        candidate_observation_ref=candidate_ref,
        search_run_ref=run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash="a" * 64,
        prompt_bundle_version=verifier_item.prompt_version,
        model_bundle_version=verifier_item.model_snapshot,
        source_fetch_attempt_refs=aggregate_attempt_refs,
        evidence_snapshot_refs=aggregate_evidence_refs,
        evidence_content_hashes=aggregate_content_hashes,
        predicate_proposals=tuple(proposals),
        reason_codes=(
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )
    source_refs = [
        run_ref,
        candidate_ref,
        account_item_ref,
        verifier_item_ref,
        evidence_index_ref,
        *dict.fromkeys(aggregate_attempt_refs),
    ]
    artifact = AgentArtifact(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        work_item=verifier_item,
        producer_role=AgentRole.SOURCE_VERIFIER,
        artifact_type=SOURCE_VERIFICATION,
        schema_version=SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3,
        structured_payload=payload.model_dump(mode="json"),
        source_refs=source_refs,
        evidence_refs=list(aggregate_evidence_refs),
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot=verifier_item.model_snapshot,
        prompt_version=verifier_item.prompt_version,
        toolset_version=verifier_item.toolset_version,
        policy_version="source-verifier-policy-v3",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=list(payload.reason_codes),
        content_hash=canonical_payload_hash(payload),
    )
    artifact.full_clean()
    artifact.save()
    verifier_item.output_artifact_ids = [str(artifact.id)]
    verifier_item.save(update_fields=["output_artifact_ids", "updated_at"])
    assert (
        signal.source_evidence_id
        in evidence_by_predicate[QualificationPredicate.ACTIVE_BUYER_SIGNAL]
    )
    return artifact


def _qualify(*, organization, run, entity, now, rule_version: str = RULE_VERSION):
    """Apply the SourceVerifier proposal through the deterministic gate."""

    signal, outcomes, evidence_by_predicate = _qualification_inputs(entity=entity)
    artifact = _source_verification_artifact(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    return evaluate_shadow_qualification(
        organization_id=organization.id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
        predicate_outcomes=outcomes,
        evidence_by_predicate=evidence_by_predicate,
        rule_version=rule_version,
        evaluated_at=now,
        buyer_signal_id=signal.id,
        source_verification_artifact_id=artifact.id,
    )


def _derive(*, organization, run, entity, now, rule_version: str = RULE_VERSION):
    return derive_shadow_qualification(
        organization_id=organization.id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
        rule_version=rule_version,
        evaluated_at=now,
    )


def _live_campaign(*, organization, study, target_count: int = 5):
    mandate = study.mandate
    mandate.experiment_budget_cap = "15.00"
    mandate.daily_delivery_limit = 10
    mandate.save()
    return create_live_shadow_campaign(
        organization_id=organization.id,
        study_id=study.id,
        target_count=target_count,
        daily_delivery_limit=5,
    )


def _admit(*, organization, campaign_id, run, entity, request_id: str = ""):
    return admit_qualified_prospect_journey(
        organization_id=organization.id,
        campaign_id=campaign_id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
        request_id=request_id,
    )


def test_full_pass_chain_admits_one_journey_and_replays_idempotently(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-full-pass", tmp_path
    )
    decision = _qualify(organization=organization, run=run, entity=entity, now=now)
    assert decision.qualification_level == "ACTIVE_BUYER_SIGNAL"
    assert decision.recommendation == ShadowRecommendation.CANARY_CANDIDATE
    assert decision.shadow_only is True
    assert decision.customer_side_effects is False
    assert decision.buyer_signal is not None
    assert decision.evidence_links.count() == 8
    application = ArtifactApplication.objects.get(
        target_entity_type="ShadowQualificationDecision",
        target_entity_id=decision.id,
        target_version=decision.decision_version,
    )
    assert application.artifact.producer_role == AgentRole.SOURCE_VERIFIER
    assert application.artifact.work_item.assigned_role == AgentRole.SOURCE_VERIFIER

    registry_evidence = SourceEvidenceSnapshot.objects.get(
        organization_id=organization.id,
        evidence_level=EvidenceLevel.OFFICIAL_REGISTRY_RECORD,
    )
    assert registry_evidence.fetch_receipt_verified is True

    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)

    result = _admit(
        organization=organization,
        campaign_id=campaign.campaign_id,
        run=run,
        entity=entity,
        request_id="admission-test-1",
    )
    assert result.created is True
    assert result.evidence_count == 8
    assert result.gate_count == 8
    assert result.score_component_count == 0
    assert result.handoff_id is None

    journey = ProspectJourney.objects.get(id=result.journey_id)
    assert journey.execution_mode == ExecutionMode.LIVE
    assert journey.simulation is False
    assert journey.scenario_id is None
    assert journey.status == JourneyStatus.DISCOVERED
    assert journey.version == 1
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert journey.account_gate_status == GateOutcome.PASS
    assert journey.account_match_score == Decimal("100.000")
    assert journey.priority_band == "A"
    assert journey.account_type == "LEGAL_ENTITY"
    assert journey.handoff_id is None
    assert journey.normalized_account_key == "legal-entity:CN-JS:91310000677833266F"
    assert journey.campaign_id == campaign.campaign_id
    assert journey.runtime_binding_id == study.runtime_binding_id
    # evidence_objects 无 ORDER BY：PostgreSQL 返回顺序不稳定，全量顺序下
    # 偶发不一致；按集合比较内容（顺序由服务层写入的 evidence_refs 决定）。
    assert len(journey.evidence_refs) == journey.evidence_objects.count()
    assert {str(row.id) for row in journey.evidence_objects.all()} == set(journey.evidence_refs)

    legal_rows = journey.evidence_objects.filter(scope=EvidenceScope.ENTITY_IDENTITY)
    assert legal_rows.count() == 3
    assert {row.evidence_ref for row in legal_rows} == {
        f"shadow-evidence:{registry_evidence.id}:{code}"
        for code in ("LEGAL_ENTITY_STATUS", "REGISTRATION_IDENTITY", "OFFICIAL_DOMAIN_OWNERSHIP")
    }
    assert all(row.epistemic_type == EpistemicType.VERIFIED_FACT for row in legal_rows)
    assert {row.predicate for row in legal_rows} == {
        "LEGAL_ENTITY_STATUS",
        "REGISTRATION_IDENTITY",
        "OFFICIAL_DOMAIN_OWNERSHIP",
    }
    direct_rows = journey.evidence_objects.filter(
        scope__in=(EvidenceScope.DIRECT_CHAIN, EvidenceScope.MAKE_BUY, EvidenceScope.DEMAND)
    )
    assert direct_rows.count() == 5
    assert {row.predicate for row in direct_rows} == {
        "DIRECT_ACCOUNT_ROLE",
        "ONE_HOP_DOWNSTREAM",
        "MAKE_OR_BUY",
        "ACTIVE_BUYER_SIGNAL",
        "SIGNAL_FRESHNESS",
    }

    gates = journey.gate_results.all()
    assert gates.count() == 8
    for gate in gates:
        assert gate.input_hash == decision.decision_input_hash
        assert gate.rule_version == decision.rule_version
        assert gate.evaluated_at == decision.evaluated_at
        assert gate.critical is True
        assert gate.outcome == GateOutcome(decision.predicate_outcomes[gate.gate_code])
        assert gate.reason_codes == [f"{gate.gate_code}_{gate.outcome}"]
    assert (
        AuditEvent.objects.filter(
            organization_id=organization.id,
            action="prospect_journey.admitted",
        ).count()
        == 1
    )

    replay = _admit(
        organization=organization,
        campaign_id=campaign.campaign_id,
        run=run,
        entity=entity,
    )
    assert replay.created is False
    assert replay.journey_id == journey.id
    assert replay.evidence_count == 8
    assert replay.gate_count == 8
    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 1
    assert (
        AuditEvent.objects.filter(
            organization_id=organization.id,
            action="prospect_journey.admitted",
        ).count()
        == 1
    )


def test_direct_and_domain_pass_cannot_be_self_asserted_without_verifier_artifact(
    tmp_path,
) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-no-verifier-artifact", tmp_path
    )
    signal, outcomes, evidence_by_predicate = _qualification_inputs(entity=entity)

    with pytest.raises(
        MarketResearchQualificationError,
        match="SOURCE_VERIFICATION_ARTIFACT_REQUIRED",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=outcomes,
            evidence_by_predicate=evidence_by_predicate,
            rule_version=RULE_VERSION,
            evaluated_at=now,
            buyer_signal_id=signal.id,
        )

    assert run.qualification_decisions.count() == 0
    assert ArtifactApplication.objects.count() == 0


def test_caller_cannot_override_source_verifier_predicate_proposal(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-verifier-proposal-mismatch", tmp_path
    )
    signal, outcomes, evidence_by_predicate = _qualification_inputs(entity=entity)
    artifact = _source_verification_artifact(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    outcomes[QualificationPredicate.DIRECT_ACCOUNT_ROLE] = PredicateOutcome.UNKNOWN

    with pytest.raises(
        MarketResearchQualificationError,
        match="SOURCE_VERIFICATION_PREDICATE_OUTCOME_MISMATCH",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=outcomes,
            evidence_by_predicate=evidence_by_predicate,
            rule_version=RULE_VERSION,
            evaluated_at=now,
            buyer_signal_id=signal.id,
            source_verification_artifact_id=artifact.id,
        )

    assert run.qualification_decisions.count() == 0


def test_artifact_evidence_hash_must_match_the_fetch_verified_snapshot(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-verifier-evidence-hash-mismatch", tmp_path
    )
    signal, outcomes, evidence_by_predicate = _qualification_inputs(entity=entity)
    artifact = _source_verification_artifact(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    payload = SourceVerificationArtifactV3.model_validate(artifact.structured_payload)
    proposals = list(payload.predicate_proposals)
    first = proposals[0]
    proposals[0] = SourceVerifierPredicateProposalV3(
        **{
            **first.model_dump(mode="json"),
            "evidence_content_hashes": ("b" * 64,),
        }
    )
    tampered_hashes = tuple(
        value for proposal in proposals for value in proposal.evidence_content_hashes
    )
    tampered = SourceVerificationArtifactV3(
        **{
            **payload.model_dump(mode="json"),
            "predicate_proposals": tuple(proposals),
            "evidence_content_hashes": tampered_hashes,
        }
    )
    AgentArtifact.objects.filter(id=artifact.id).update(
        structured_payload=tampered.model_dump(mode="json"),
        content_hash=canonical_payload_hash(tampered),
    )

    with pytest.raises(
        MarketResearchQualificationError,
        match="SOURCE_VERIFICATION_PREDICATE_EVIDENCE_INVALID:LEGAL_ENTITY_STATUS",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=outcomes,
            evidence_by_predicate=evidence_by_predicate,
            rule_version=RULE_VERSION,
            evaluated_at=now,
            buyer_signal_id=signal.id,
            source_verification_artifact_id=artifact.id,
        )

    assert run.qualification_decisions.count() == 0


def test_admission_requires_the_source_verifier_application_to_still_exist(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-application-required", tmp_path
    )
    decision = _qualify(organization=organization, run=run, entity=entity, now=now)
    ArtifactApplication.objects.filter(target_entity_id=decision.id).delete()
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)

    with pytest.raises(
        JourneyApplicationError,
        match="ADMISSION_SOURCE_VERIFICATION_APPLICATION_REQUIRED",
    ):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)

    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 0


def test_admission_rechecks_the_applied_artifact_acceptance_state(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-application-artifact-drift", tmp_path
    )
    decision = _qualify(organization=organization, run=run, entity=entity, now=now)
    application = ArtifactApplication.objects.get(target_entity_id=decision.id)
    AgentArtifact.objects.filter(id=application.artifact_id).update(
        status=AgentArtifactStatus.REJECTED
    )
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)

    with pytest.raises(
        JourneyApplicationError,
        match="ADMISSION_SOURCE_VERIFICATION_APPLICATION_INVALID",
    ):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)

    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 0


def test_replay_with_different_decision_inputs_fails_closed(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-replay-conflict", tmp_path
    )
    first = _qualify(organization=organization, run=run, entity=entity, now=now)
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)
    _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)

    second = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
        rule_version="shadow-qualification-v2",
    )
    assert second.decision_version == first.decision_version + 1
    assert second.decision_input_hash != first.decision_input_hash
    with pytest.raises(JourneyApplicationError, match="JOURNEY_ADMISSION_KEY_REUSED"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)
    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 1


def test_missing_fetch_verified_signal_derives_review_and_cannot_admit(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-no-signal", tmp_path, with_signal=False
    )
    decision = _derive(organization=organization, run=run, entity=entity, now=now)
    assert decision.qualification_level == "UNVERIFIED"
    assert decision.recommendation == ShadowRecommendation.REVIEW
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)
    with pytest.raises(JourneyApplicationError, match="ADMISSION_CANARY_GATE_NOT_MET"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)
    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 0


def test_buyer_signal_does_not_imply_direct_account_or_make_buy(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-signal-is-not-direct-proof", tmp_path
    )

    decision = _derive(organization=organization, run=run, entity=entity, now=now)

    assert decision.qualification_level == "UNVERIFIED"
    assert decision.recommendation == ShadowRecommendation.REVIEW
    assert (
        decision.predicate_outcomes[QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP] == "UNKNOWN"
    )
    assert decision.predicate_outcomes[QualificationPredicate.DIRECT_ACCOUNT_ROLE] == "UNKNOWN"
    assert decision.predicate_outcomes[QualificationPredicate.ONE_HOP_DOWNSTREAM] == "UNKNOWN"
    assert decision.predicate_outcomes[QualificationPredicate.MAKE_OR_BUY] == "UNKNOWN"
    assert decision.predicate_outcomes[QualificationPredicate.ACTIVE_BUYER_SIGNAL] == "PASS"
    assert decision.predicate_outcomes[QualificationPredicate.SIGNAL_FRESHNESS] == "PASS"
    assert {link.predicate_code for link in decision.evidence_links.all()} == {
        QualificationPredicate.LEGAL_ENTITY_STATUS,
        QualificationPredicate.REGISTRATION_IDENTITY,
        QualificationPredicate.ACTIVE_BUYER_SIGNAL,
        QualificationPredicate.SIGNAL_FRESHNESS,
    }


def test_unverified_registry_record_cannot_pass_the_legal_group(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-unverified-registry", tmp_path, fetch_registry=False
    )
    decision = _derive(organization=organization, run=run, entity=entity, now=now)
    assert decision.qualification_level == "UNVERIFIED"
    assert decision.recommendation == ShadowRecommendation.REVIEW
    assert decision.predicate_outcomes[QualificationPredicate.LEGAL_ENTITY_STATUS] == "UNKNOWN"
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)
    with pytest.raises(JourneyApplicationError, match="ADMISSION_CANARY_GATE_NOT_MET"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)


def test_inactive_entity_derives_block_and_cannot_admit(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-inactive-entity",
        tmp_path,
        operating_status=LegalEntityOperatingStatus.INACTIVE,
    )
    decision = _derive(organization=organization, run=run, entity=entity, now=now)
    assert decision.qualification_level == "UNVERIFIED"
    assert decision.recommendation == ShadowRecommendation.BLOCK
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)
    with pytest.raises(JourneyApplicationError, match="ADMISSION_CANARY_GATE_NOT_MET"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)


def test_admission_requires_a_completed_run(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-run-running", tmp_path
    )
    _qualify(organization=organization, run=run, entity=entity, now=now)
    campaign = _live_campaign(organization=organization, study=study)
    with pytest.raises(JourneyApplicationError, match="ADMISSION_RUN_NOT_COMPLETED"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)


def test_admission_rejects_unrelated_study_lineage(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-lineage-mismatch", tmp_path
    )
    _qualify(organization=organization, run=run, entity=entity, now=now)
    complete_search_run(organization_id=organization.id, search_run_id=run.id, completed_at=now)
    campaign = _live_campaign(organization=organization, study=study)

    # Re-pointing the campaign's hypothesis away from the study lineage (a
    # second VALIDATED hypothesis row: the (team, execution_mode) unique
    # constraint only pins SELECTED/TESTING) must fail closed instead of
    # accepting it.  The fence still passes: VALIDATED is testable.
    from experiments.models import AutopilotCampaign
    from portfolio.contracts import canonical_sha256 as portfolio_canonical_sha256
    from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus

    orig = study.product_market_hypothesis
    hypothesis2 = ProductMarketHypothesis.objects.create(
        organization=orig.organization,
        execution_mode=orig.execution_mode,
        simulation=False,
        correlation_id=orig.correlation_id,
        team=orig.team,
        mandate=orig.mandate,
        mandate_version=orig.mandate_version,
        portfolio_snapshot=orig.portfolio_snapshot,
        product_snapshot=orig.product_snapshot,
        product_promotion_assessment=orig.product_promotion_assessment,
        application_scenario=orig.application_scenario,
        downstream_industry=orig.downstream_industry,
        target_account_type=orig.target_account_type,
        geographic_region=orig.geographic_region,
        preferred_channel=orig.preferred_channel,
        value_proposition=orig.value_proposition,
        conversion_action=orig.conversion_action,
        supporting_evidence=orig.supporting_evidence,
        assumptions=orig.assumptions,
        unknowns=orig.unknowns,
        risks=orig.risks,
        product_market_gates=orig.product_market_gates,
        product_market_score=orig.product_market_score,
        score_version=orig.score_version,
        selection_rationale=orig.selection_rationale,
        confidence=orig.confidence,
        status=ProductMarketHypothesisStatus.VALIDATED,
        version=orig.version + 1,
        stale_reason_codes=[],
        source_artifact_ids=[],
        content_hash=portfolio_canonical_sha256(
            {**orig.selection_rationale, "lineage": "admission-lineage-mismatch-test"}
        ),
    )
    # PG trigger growth_enforce_autopilot_campaign_scope keeps the invariant
    # campaign.experiment.hypothesis == campaign.hypothesis, so re-point both
    # together; the admit lineage check still sees the study mismatch.
    from experiments.models import MarketExperiment

    MarketExperiment.objects.filter(id=campaign.experiment_id).update(hypothesis=hypothesis2)
    AutopilotCampaign.objects.filter(id=campaign.campaign_id).update(hypothesis=hypothesis2)
    with pytest.raises(JourneyApplicationError, match="ADMISSION_CAMPAIGN_LINEAGE_MISMATCH"):
        _admit(organization=organization, campaign_id=campaign.campaign_id, run=run, entity=entity)


def test_derive_rejects_entity_outside_the_run(tmp_path) -> None:
    organization, binding, study, run, entity, now = _qualification_graph(
        "gate-entity-outside-run", tmp_path
    )
    # Round 2 has no candidate observations for the entity; materialise the
    # run row directly (round-schedule/prior-decision machinery is not the
    # subject here) and derive must refuse the entity as outside the run.
    from market_research.models import SearchRun, SearchRunStatus

    second_run = SearchRun.objects.create(
        organization=run.organization,
        study=run.study,
        round_number=2,
        scheduled_for=run.scheduled_for + timedelta(days=1),
        product_snapshot=run.product_snapshot,
        product_snapshot_hash=run.product_snapshot_hash,
        mandate=run.mandate,
        mandate_version=run.mandate_version,
        runtime_binding=run.runtime_binding,
        runtime_activation_epoch=run.runtime_activation_epoch,
        runtime_generation=run.runtime_generation,
        query_strategy_hash=run.query_strategy_hash,
        provider_binding=run.provider_binding,
        run_key=f"{run.run_key}-round-2",
        query_contract_version=run.query_contract_version,
        query_document=run.query_document,
        query_hash=run.query_hash,
        initial_cursor=run.initial_cursor,
        provider_id=run.provider_id,
        provider_version=run.provider_version,
        binding_version=run.binding_version,
        source_id=run.source_id,
        source_policy_version=run.source_policy_version,
        source_policy_hash=run.source_policy_hash,
        source_policy_expires_at=run.source_policy_expires_at,
        authorization_basis=run.authorization_basis,
        access_method=run.access_method,
        started_at=run.started_at + timedelta(days=1),
        status=SearchRunStatus.RUNNING,
    )
    with pytest.raises(MarketResearchScopeError, match="QUALIFICATION_ENTITY_OUTSIDE_RUN"):
        _derive(organization=organization, run=second_run, entity=entity, now=now)
