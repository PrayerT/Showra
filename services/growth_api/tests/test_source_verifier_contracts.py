"""Contract tests for the roster v2 SourceVerifier lane.

The SourceVerifier WorkItem boundary stays ref-only until an independently
verified SourceFetch snapshot exists.  V3 may then expose only bounded,
receipt-bound official excerpts to the Agent; contact data, full documents and
VERIFIED_* grants remain forbidden.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from growth_runtime.source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SOURCE_VERIFICATION,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactV2,
    SourceVerificationArtifactV3,
    SourceVerifierAgentInputV3,
    SourceVerifierAgentUsageV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceRefV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierOfficialEvidenceExcerptV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierPredicateProposalV2,
    SourceVerifierPredicateProposalV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunLimitsV3,
    SourceVerifierSemanticDecisionSetV3,
    SourceVerifierSemanticPredicateDecisionV3,
    SourceVerifierWorkItemInputV2,
    materialize_source_verification_artifact_v3,
    source_verifier_agent_evidence_index_v3,
    source_verifier_evidence_index_hash_v3,
    source_verifier_receipt_bound_excerpt_hash_v3,
)
from team_runtime.models import AgentRole
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

_CANDIDATE_REF = f"search-candidate-observation:{uuid.uuid4()}"
_SEARCH_RUN_REF = f"search-run:{uuid.uuid4()}"
_WORK_ITEM_REF = f"team-work-item:{uuid.uuid4()}"
_ATTEMPT_REF = f"source-fetch-attempt:{uuid.uuid4()}"
_SNAPSHOT_REF = f"source-evidence-snapshot:{uuid.uuid4()}"
_SHA = "a" * 64


def _v3_official_evidence() -> SourceVerifierEvidenceRefV3:
    excerpt = SourceVerifierOfficialEvidenceExcerptV3(
        excerpt_ref="official-evidence-excerpt:meihu-h1-pages-9-21",
        excerpt_location="PDF pages 9 and 21",
        excerpt_text=(
            "第9页：月牙形摆线齿轮式变速箱油泵。第21页：公司采购的主要原材料包括内外转子。"
        ),
        official_source_verification_ref="official-source-verification:cninfo-meihu-h1",
        official_source_verification_hash="b" * 64,
        official_source_verifier_version="official-source-verifier-v1",
        receipt_bound_excerpt_hash="0" * 64,
    )
    excerpt = excerpt.model_copy(
        update={
            "receipt_bound_excerpt_hash": source_verifier_receipt_bound_excerpt_hash_v3(
                source_fetch_attempt_ref=_ATTEMPT_REF,
                evidence_snapshot_ref=_SNAPSHOT_REF,
                evidence_content_hash=_SHA,
                provider_receipt_payload_hash="c" * 64,
                receipt_verification_hash="d" * 64,
                excerpt=excerpt,
            )
        }
    )
    return SourceVerifierEvidenceRefV3(
        source_fetch_attempt_ref=_ATTEMPT_REF,
        evidence_snapshot_ref=_SNAPSHOT_REF,
        evidence_content_hash=_SHA,
        provider_binding_ref="source-fetch-provider-binding:test",
        provider_config_hash="e" * 64,
        source_policy_hash="f" * 64,
        provider_receipt_ref="source-fetch-provider-receipt:test",
        provider_receipt_payload_hash="c" * 64,
        receipt_verification_ref="source-fetch-receipt-verification:test",
        receipt_verification_hash="d" * 64,
        receipt_verifier_version="source-fetch-receipt-verifier-v1",
        receipt_verified_at=datetime(2026, 8, 10, tzinfo=UTC),
        official_excerpt=excerpt,
    )


def _work_item_input() -> SourceVerifierWorkItemInputV2:
    return SourceVerifierWorkItemInputV2(
        organization_id="org-sintera-001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        account_researcher_work_item_ref=_WORK_ITEM_REF,
        source_locator_refs=("provider-locator:registry-cn-001",),
        source_policy_version="dashscope-web-search-source-policy-v1",
    )


def test_source_verifier_work_item_input_accepts_refs_only() -> None:
    contract = _work_item_input()
    assert contract.schema_version == "showra.growth.source-verifier-work-item.v2"
    assert contract.max_attempts == 3


def test_source_verifier_work_item_rejects_candidate_text_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(
            **_work_item_input().model_dump(),
            legal_name="江苏恒立液压股份有限公司",
        )


def test_work_item_rejects_arbitrary_extra_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(
            **_work_item_input().model_dump(),
            contact_email="sales@example.com",
        )


def test_locator_refs_are_opaque_and_limited() -> None:
    payload = _work_item_input().model_dump()
    payload["source_locator_refs"] = ("not-an-opaque-locator with spaces",)
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(**payload)


def test_verification_artifact_holds_only_refs_hashes_and_proposals() -> None:
    artifact = SourceVerificationArtifactV2(
        organization_id="org-sintera-001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        source_fetch_attempt_refs=(_ATTEMPT_REF,),
        evidence_snapshot_refs=(_SNAPSHOT_REF,),
        evidence_content_hashes=(_SHA,),
        predicate_proposals=(
            SourceVerifierPredicateProposalV2(
                predicate="LEGAL_ENTITY_IDENTITY",
                status="SUPPORTED",
                reason_codes=("OFFICIAL_REGISTRY_RECORD",),
            ),
        ),
    )
    assert artifact.schema_version == "showra.growth.source-verification-artifact.v2"
    assert artifact.predicate_proposals[0].predicate == "LEGAL_ENTITY_IDENTITY"


def test_artifact_rejects_raw_source_document_payload() -> None:
    with pytest.raises(ValidationError):
        SourceVerificationArtifactV2(
            organization_id="org-sintera-001",
            candidate_observation_ref=_CANDIDATE_REF,
            search_run_ref=_SEARCH_RUN_REF,
            source_fetch_attempt_refs=(_ATTEMPT_REF,),
            evidence_snapshot_refs=(),
            evidence_content_hashes=(),
            predicate_proposals=(),
            raw_snippet="Company registered on registry.cn",
        )


def test_artifact_rejects_verification_grant_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerificationArtifactV2(
            organization_id="org-sintera-001",
            candidate_observation_ref=_CANDIDATE_REF,
            search_run_ref=_SEARCH_RUN_REF,
            source_fetch_attempt_refs=(),
            evidence_snapshot_refs=(),
            evidence_content_hashes=(),
            predicate_proposals=(),
            verified_legal_entity="TRUE",
        )


def test_roster_v2_constants_are_frozen() -> None:
    assert COMPANY_GROWTH_ROSTER_VERSION_V2 == "company-growth-roster-v2"
    assert REFETCH_AND_VERIFY_ACCOUNT_SOURCES == "REFETCH_AND_VERIFY_ACCOUNT_SOURCES"
    assert SOURCE_VERIFICATION == "SOURCE_VERIFICATION"


def test_source_verifier_role_is_in_agent_role_choices() -> None:
    assert AgentRole.SOURCE_VERIFIER.value == "SOURCE_VERIFIER"


def test_predicate_proposal_rejects_unknown_predicates() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierPredicateProposalV2(
            predicate="BUYER_INTENT",
            status="SUPPORTED",
        )


def _v3_predicate_evidence() -> tuple[SourceVerifierPredicateEvidenceIndexV3, ...]:
    return tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )


def _v3_run_input() -> SourceVerifierRunInputV3:
    predicate_evidence = _v3_predicate_evidence()
    evidence_index_ref = "source-verifier-evidence-index:001"
    source_policy_set_ref = "source-policy-set:001"
    source_policy_set_hash = "2" * 64
    evidence_reason_codes = ("EVIDENCE_INDEX_READY",)
    evidence_hash = source_verifier_evidence_index_hash_v3(
        organization_id="org-sintera-001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=evidence_reason_codes,
    )
    return SourceVerifierRunInputV3(
        organization_id="org-sintera-001",
        team_id="company-growth-team:001",
        runtime_binding_id="runtime-binding:001",
        team_run_id="team-run:source-verifier-001",
        activation_epoch=1,
        binding_generation=1,
        mandate_ref="growth-mandate:001",
        mandate_version=1,
        mandate_content_hash="1" * 64,
        study_ref="live-shadow-study:001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        account_researcher_work_item_ref=_WORK_ITEM_REF,
        source_verifier_work_item_ref=f"team-work-item:{uuid.uuid4()}",
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_hash,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        model_bundle_version="source-verifier-regression-model-v3",
    )


def test_v3_live_input_is_ref_only_and_separates_discovery_from_verification() -> None:
    run_input = _v3_run_input()
    assert run_input.execution_mode == "LIVE"
    assert run_input.execution_profile == "LIVE_SOURCE_VERIFICATION"
    assert run_input.account_researcher_work_item_ref != run_input.source_verifier_work_item_ref

    with pytest.raises(ValidationError):
        SourceVerifierRunInputV3(
            **run_input.model_dump(),
            legal_name="湖南美湖智造股份有限公司",
        )

    payload = run_input.model_dump()
    payload["source_verifier_work_item_ref"] = payload["account_researcher_work_item_ref"]
    with pytest.raises(ValidationError):
        SourceVerifierRunInputV3(**payload)


def test_v3_model_and_history_token_budgets_are_explicitly_bounded() -> None:
    limits = SourceVerifierRunLimitsV3()
    assert limits.per_agent_input_tokens == 8192
    assert limits.per_agent_output_tokens == 4096
    assert limits.per_agent_total_tokens == 12288
    assert limits.activity_attempts == 1

    usage = SourceVerifierAgentUsageV3(
        input_tokens=3993,
        output_tokens=226,
        total_tokens=4219,
    )
    assert usage.total_tokens == usage.input_tokens + usage.output_tokens

    with pytest.raises(ValidationError):
        SourceVerifierRunLimitsV3(per_agent_input_tokens=8193)
    with pytest.raises(ValidationError):
        SourceVerifierRunLimitsV3(per_agent_total_tokens=4096)
    with pytest.raises(ValidationError):
        SourceVerifierAgentUsageV3(
            input_tokens=3993,
            output_tokens=226,
            total_tokens=4000,
        )


def test_v3_evidence_index_requires_all_eight_predicates_in_order_and_matching_hash() -> None:
    run_input = _v3_run_input()
    predicate_evidence = _v3_predicate_evidence()
    index = SourceVerifierEvidenceIndexV3(
        organization_id=run_input.organization_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        evidence_index_hash=run_input.evidence_index_hash,
        source_policy_set_ref=run_input.source_policy_set_ref,
        source_policy_set_hash=run_input.source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=("EVIDENCE_INDEX_READY",),
    )
    assert tuple(item.predicate for item in index.predicate_evidence) == (
        SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )

    with pytest.raises(ValidationError):
        SourceVerifierEvidenceIndexV3(
            **index.model_dump(exclude={"predicate_evidence"}),
            predicate_evidence=tuple(reversed(predicate_evidence)),
        )

    with pytest.raises(ValidationError):
        SourceVerifierEvidenceIndexV3(
            **index.model_dump(exclude={"evidence_index_hash"}),
            evidence_index_hash="f" * 64,
        )


def test_v3_non_unknown_evidence_status_requires_fetch_verified_snapshot_refs() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierPredicateEvidenceIndexV3(
            predicate="LEGAL_ENTITY_STATUS",
            evidence_status="SUPPORTS",
            evidence=(),
            reason_codes=("FETCH_VERIFIED_EVIDENCE_SUPPORTS",),
        )


def test_v3_input_rejects_raw_source_and_contact_fields() -> None:
    run_input = _v3_run_input()
    for field_name, value in (
        ("raw_source_document", "annual report body"),
        ("contact_email", "buyer@example.com"),
        ("verified_legal_entity", True),
    ):
        with pytest.raises(ValidationError):
            SourceVerifierRunInputV3(**run_input.model_dump(), **{field_name: value})


def test_v3_agent_evidence_view_hides_upstream_status_and_reason_hints() -> None:
    evidence = _v3_official_evidence()
    predicate_evidence = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=(
                SourceVerifierEvidenceStatusV3.REFUTES
                if predicate.value == "MAKE_OR_BUY"
                else SourceVerifierEvidenceStatusV3.UNKNOWN
            ),
            evidence=(evidence,) if predicate.value == "MAKE_OR_BUY" else (),
            reason_codes=(
                "FETCH_VERIFIED_EVIDENCE_REFUTES"
                if predicate.value == "MAKE_OR_BUY"
                else "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
            ),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    run_input = _v3_run_input()
    evidence_hash = source_verifier_evidence_index_hash_v3(
        organization_id=run_input.organization_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        source_policy_set_ref=run_input.source_policy_set_ref,
        source_policy_set_hash=run_input.source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=("EVIDENCE_INDEX_READY",),
    )
    index = SourceVerifierEvidenceIndexV3(
        organization_id=run_input.organization_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        evidence_index_hash=evidence_hash,
        source_policy_set_ref=run_input.source_policy_set_ref,
        source_policy_set_hash=run_input.source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=("EVIDENCE_INDEX_READY",),
    )

    agent_view = source_verifier_agent_evidence_index_v3(index)
    serialized = agent_view.model_dump_json()

    assert "公司采购的主要原材料包括内外转子" in serialized
    assert "evidence_status" not in serialized
    assert "FETCH_VERIFIED_EVIDENCE_REFUTES" not in serialized


def test_v3_semantic_output_materializes_only_same_predicate_receipt_lineage() -> None:
    evidence = _v3_official_evidence()
    predicate_evidence = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
            evidence=(evidence,) if predicate.value == "MAKE_OR_BUY" else (),
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    run_input = _v3_run_input()
    evidence_hash = source_verifier_evidence_index_hash_v3(
        organization_id=run_input.organization_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        source_policy_set_ref=run_input.source_policy_set_ref,
        source_policy_set_hash=run_input.source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=("EVIDENCE_INDEX_READY",),
    )
    index = SourceVerifierEvidenceIndexV3(
        organization_id=run_input.organization_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        evidence_index_hash=evidence_hash,
        source_policy_set_ref=run_input.source_policy_set_ref,
        source_policy_set_hash=run_input.source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=("EVIDENCE_INDEX_READY",),
    )
    agent_input = SourceVerifierAgentInputV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        evidence_index=source_verifier_agent_evidence_index_v3(index),
        allowed_reason_codes=(
            "FETCH_VERIFIED_EVIDENCE_SUPPORTS",
            "FETCH_VERIFIED_EVIDENCE_REFUTES",
            "FETCH_VERIFIED_EVIDENCE_CONFLICTED",
            "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )
    semantic = SourceVerifierSemanticDecisionSetV3(
        decisions=tuple(
            SourceVerifierSemanticPredicateDecisionV3(
                predicate=predicate,
                status=("SUPPORTED" if predicate.value == "MAKE_OR_BUY" else "UNKNOWN"),
                evidence_ordinals=((0,) if predicate.value == "MAKE_OR_BUY" else ()),
            )
            for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        )
    )

    artifact = materialize_source_verification_artifact_v3(
        agent_input=agent_input,
        semantic_decisions=semantic,
    )

    assert artifact.source_fetch_attempt_refs == (_ATTEMPT_REF,)
    assert artifact.evidence_snapshot_refs == (_SNAPSHOT_REF,)
    assert artifact.evidence_content_hashes == (_SHA,)
    assert artifact.reason_codes == (
        "SOURCE_VERIFIER_PROPOSAL_ONLY",
        "DETERMINISTIC_APPLICATION_REQUIRED",
    )
    assert all(
        proposal.evidence_snapshot_refs == ()
        for proposal in artifact.predicate_proposals
        if proposal.predicate.value != "MAKE_OR_BUY"
    )

    forged = semantic.model_copy(
        update={
            "decisions": tuple(
                decision.model_copy(update={"evidence_ordinals": (1,)})
                if decision.predicate.value == "MAKE_OR_BUY"
                else decision
                for decision in semantic.decisions
            )
        }
    )
    with pytest.raises(ValueError, match="outside its predicate input"):
        materialize_source_verification_artifact_v3(
            agent_input=agent_input,
            semantic_decisions=forged,
        )


def test_v3_semantic_output_rejects_refs_and_invalid_status_ordinal_pairs() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierSemanticPredicateDecisionV3(
            predicate="MAKE_OR_BUY",
            status="SUPPORTED",
            evidence_ordinals=(),
        )
    with pytest.raises(ValidationError):
        SourceVerifierSemanticPredicateDecisionV3(
            predicate="MAKE_OR_BUY",
            status="UNKNOWN",
            evidence_ordinals=(0,),
        )
    with pytest.raises(ValidationError):
        SourceVerifierSemanticPredicateDecisionV3(
            predicate="MAKE_OR_BUY",
            status="SUPPORTED",
            evidence_ordinals=(0,),
            evidence_snapshot_ref=_SNAPSHOT_REF,
        )


def test_v3_official_excerpt_hash_cannot_be_reused_after_text_tampering() -> None:
    evidence = _v3_official_evidence()
    assert evidence.official_excerpt is not None
    tampered_excerpt = evidence.official_excerpt.model_copy(
        update={"excerpt_text": "公司不采购该部件。"}
    )

    with pytest.raises(ValidationError, match="not bound to its verified receipt"):
        SourceVerifierEvidenceRefV3(
            **evidence.model_dump(exclude={"official_excerpt"}),
            official_excerpt=tampered_excerpt,
        )


@pytest.mark.parametrize(
    "missing_field",
    (
        "source_fetch_attempt_refs",
        "evidence_snapshot_refs",
        "evidence_content_hashes",
    ),
)
def test_v3_model_output_requires_all_aggregate_lineage_arrays(
    missing_field: str,
) -> None:
    proposals = tuple(
        SourceVerifierPredicateProposalV3(
            predicate=predicate,
            status="UNKNOWN",
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    artifact = SourceVerificationArtifactV3(
        organization_id="org-sintera-001",
        team_run_id="team-run:source-verifier-001",
        source_verifier_work_item_ref=_WORK_ITEM_REF,
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref="source-verifier-evidence-index:001",
        evidence_index_hash="b" * 64,
        prompt_bundle_version="source-verifier-prompts-v3",
        model_bundle_version="source-verifier-approved-model:qwen-plus",
        source_fetch_attempt_refs=(),
        evidence_snapshot_refs=(),
        evidence_content_hashes=(),
        predicate_proposals=proposals,
        reason_codes=(
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )
    payload = artifact.model_dump(mode="json")
    payload.pop(missing_field)

    with pytest.raises(ValidationError, match=missing_field):
        SourceVerificationArtifactV3.model_validate(payload)
