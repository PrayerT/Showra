from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.source_verifier_activities import InMemorySourceVerifierRuntimePortV3
from growth_runtime.source_verifier_agents import (
    SOURCE_VERIFIER_AGENT_ACTIVITY_CONFIG_V3,
)
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceRefV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierOfficialEvidenceExcerptV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierRunInputV3,
    source_verifier_evidence_index_hash_v3,
    source_verifier_receipt_bound_excerpt_hash_v3,
)
from growth_runtime.source_verifier_names import (
    ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
    APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
    PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
    SOURCE_VERIFIER_MODEL_ACTIVITY_V3,
)
from growth_runtime.source_verifier_runtime import (
    build_source_verifier_worker_v3,
    source_verifier_pydantic_ai_plugin,
)
from growth_runtime.source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3

TASK_QUEUE = "showra-growth-source-verifier-live-tests-v3"
pytestmark = pytest.mark.asyncio

_CANDIDATE_REF = "search-candidate-observation:00000000-0000-4000-8000-000000000001"
_SEARCH_RUN_REF = "search-run:00000000-0000-4000-8000-000000000002"
_ACCOUNT_WORK_ITEM_REF = "team-work-item:00000000-0000-4000-8000-000000000003"
_VERIFIER_WORK_ITEM_REF = "team-work-item:00000000-0000-4000-8000-000000000004"
_ATTEMPT_REF = "source-fetch-attempt:00000000-0000-4000-8000-000000000005"
_SNAPSHOT_REF = "source-evidence-snapshot:00000000-0000-4000-8000-000000000006"
_EVIDENCE_HASH = "a" * 64
_PROVIDER_CONFIG_HASH = "d" * 64
_PROVIDER_RECEIPT_HASH = "e" * 64
_RECEIPT_VERIFICATION_HASH = "f" * 64
_OFFICIAL_SOURCE_VERIFICATION_HASH = "9" * 64
_SOURCE_POLICY_SET_REF = "source-policy-set:source-verifier-tests"
_SOURCE_POLICY_SET_HASH = "c" * 64


async def test_source_verifier_model_activity_is_one_shot() -> None:
    retry_policy = SOURCE_VERIFIER_AGENT_ACTIVITY_CONFIG_V3["retry_policy"]
    assert retry_policy.maximum_attempts == 1
    assert SOURCE_VERIFIER_AGENT_ACTIVITY_CONFIG_V3["start_to_close_timeout"].total_seconds() == 60


def _official_evidence_ref() -> SourceVerifierEvidenceRefV3:
    evidence_fields: dict[str, Any] = {
        "source_fetch_attempt_ref": _ATTEMPT_REF,
        "evidence_snapshot_ref": _SNAPSHOT_REF,
        "evidence_content_hash": _EVIDENCE_HASH,
        "provider_binding_ref": "source-fetch-provider-binding:test",
        "provider_config_hash": _PROVIDER_CONFIG_HASH,
        "source_policy_hash": _SOURCE_POLICY_SET_HASH,
        "provider_receipt_ref": "source-fetch-provider-receipt:test",
        "provider_receipt_payload_hash": _PROVIDER_RECEIPT_HASH,
        "receipt_verification_ref": "source-fetch-receipt-verification:test",
        "receipt_verification_hash": _RECEIPT_VERIFICATION_HASH,
        "receipt_verifier_version": "source-fetch-receipt-verifier-v1",
        "receipt_verified_at": datetime(2026, 8, 10, tzinfo=UTC),
    }
    excerpt = SourceVerifierOfficialEvidenceExcerptV3(
        excerpt_ref="official-evidence-excerpt:meihu-half-year-report-pages-9-21",
        excerpt_location="PDF pages 9 and 21",
        excerpt_text=(
            "第9页：月牙形摆线齿轮式变速箱油泵。第21页：公司采购的主要原材料包括内外转子。"
        ),
        official_source_verification_ref="official-source-verification:cninfo-meihu-2025-h1",
        official_source_verification_hash=_OFFICIAL_SOURCE_VERIFICATION_HASH,
        official_source_verifier_version="official-source-verifier-v1",
        receipt_bound_excerpt_hash="0" * 64,
    )
    excerpt = excerpt.model_copy(
        update={
            "receipt_bound_excerpt_hash": source_verifier_receipt_bound_excerpt_hash_v3(
                source_fetch_attempt_ref=_ATTEMPT_REF,
                evidence_snapshot_ref=_SNAPSHOT_REF,
                evidence_content_hash=_EVIDENCE_HASH,
                provider_receipt_payload_hash=_PROVIDER_RECEIPT_HASH,
                receipt_verification_hash=_RECEIPT_VERIFICATION_HASH,
                excerpt=excerpt,
            )
        }
    )
    return SourceVerifierEvidenceRefV3(**evidence_fields, official_excerpt=excerpt)


def _evidence_index(*, with_verified_evidence: bool) -> SourceVerifierEvidenceIndexV3:
    evidence_ref = _official_evidence_ref()
    entries = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=(
                SourceVerifierEvidenceStatusV3.REFUTES
                if with_verified_evidence
                and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else SourceVerifierEvidenceStatusV3.UNKNOWN
            ),
            evidence=(evidence_ref,)
            if with_verified_evidence
            and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else (),
            reason_codes=(
                "FETCH_VERIFIED_EVIDENCE_REFUTES"
                if with_verified_evidence
                and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
            ),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    suffix = "with-evidence" if with_verified_evidence else "without-evidence"
    evidence_index_ref = f"source-verifier-evidence-index:{suffix}"
    reason_codes = ("EVIDENCE_INDEX_READY",)
    evidence_index_hash = source_verifier_evidence_index_hash_v3(
        organization_id="organization:source-verifier-tests",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=_SOURCE_POLICY_SET_REF,
        source_policy_set_hash=_SOURCE_POLICY_SET_HASH,
        predicate_evidence=entries,
        reason_codes=reason_codes,
    )
    return SourceVerifierEvidenceIndexV3(
        organization_id="organization:source-verifier-tests",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        source_policy_set_ref=_SOURCE_POLICY_SET_REF,
        source_policy_set_hash=_SOURCE_POLICY_SET_HASH,
        predicate_evidence=entries,
        reason_codes=reason_codes,
    )


def _run_input(
    evidence_index: SourceVerifierEvidenceIndexV3,
    *,
    team_run_id: str,
) -> SourceVerifierRunInputV3:
    return SourceVerifierRunInputV3(
        organization_id=evidence_index.organization_id,
        team_id="company-growth-team:source-verifier-tests",
        runtime_binding_id="runtime-binding:source-verifier-tests",
        team_run_id=team_run_id,
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:source-verifier-tests",
        mandate_version=4,
        mandate_content_hash="b" * 64,
        study_ref="live-shadow-study:source-verifier-tests",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        account_researcher_work_item_ref=_ACCOUNT_WORK_ITEM_REF,
        source_verifier_work_item_ref=_VERIFIER_WORK_ITEM_REF,
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        source_policy_set_ref=_SOURCE_POLICY_SET_REF,
        source_policy_set_hash=_SOURCE_POLICY_SET_HASH,
        model_bundle_version="source-verifier-regression-model-v3",
    )


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run_once(
    *,
    workflow_id: str,
    port: InMemorySourceVerifierRuntimePortV3,
    run_input: SourceVerifierRunInputV3,
) -> tuple[Any, Any]:
    plugin = source_verifier_pydantic_ai_plugin()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        build_source_verifier_worker_v3(
            environment.client,
            port=port,
            task_queue=TASK_QUEUE,
            build_id="source-verifier-tests-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            SourceVerifierLiveTeamRunWorkflowV3.run,
            run_input,
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


async def test_official_excerpt_semantics_own_proposal_instead_of_upstream_status() -> None:
    evidence_index = _evidence_index(with_verified_evidence=True)
    port = InMemorySourceVerifierRuntimePortV3(evidence_indexes=(evidence_index,))
    result, history = await _run_once(
        workflow_id="source-verifier-live-evidence-v3",
        port=port,
        run_input=_run_input(evidence_index, team_run_id="team-run:source-verifier-evidence-v3"),
    )

    assert result.admission.admitted is True
    assert result.artifact_ref is not None
    assert result.application_receipt is not None
    assert result.application_receipt.status == SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
    assert result.application_receipt.proposal_application_recorded is True
    assert result.application_receipt.qualification_grant_count == 0
    assert result.application_receipt.domain_write_count == 0
    assert result.external_side_effect_count == 0
    assert len(port.artifact_writes) == 1
    proposals = port.artifact_writes[0].structured_output.predicate_proposals
    assert len(proposals) == 8
    make_or_buy = next(
        item
        for item in proposals
        if item.predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    indexed_make_or_buy = next(
        item
        for item in evidence_index.predicate_evidence
        if item.predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    assert indexed_make_or_buy.evidence_status == SourceVerifierEvidenceStatusV3.REFUTES
    assert make_or_buy.status == SourceVerifierProposalStatusV3.SUPPORTED
    assert make_or_buy.evidence_snapshot_refs == (_SNAPSHOT_REF,)
    assert all(
        item.status == SourceVerifierProposalStatusV3.UNKNOWN
        for item in proposals
        if item.predicate != SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0
    assert _scheduled_activity_names(history) == [
        ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
        LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
        SOURCE_VERIFIER_MODEL_ACTIVITY_V3,
        PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
        APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    ]

    replay = await Replayer(
        workflows=[SourceVerifierLiveTeamRunWorkflowV3],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_zero_fetch_verified_evidence_fails_closed_with_all_predicates_unknown() -> None:
    evidence_index = _evidence_index(with_verified_evidence=False)
    port = InMemorySourceVerifierRuntimePortV3(evidence_indexes=(evidence_index,))
    result, history = await _run_once(
        workflow_id="source-verifier-live-no-evidence-v3",
        port=port,
        run_input=_run_input(evidence_index, team_run_id="team-run:source-verifier-no-evidence-v3"),
    )

    assert result.application_receipt is not None
    assert (
        result.application_receipt.status
        == SourceVerifierApplicationStatusV3.REJECTED_NO_FETCH_VERIFIED_EVIDENCE
    )
    assert result.application_receipt.proposal_application_recorded is False
    assert result.application_receipt.qualification_grant_count == 0
    assert result.application_receipt.domain_write_count == 0
    proposals = port.artifact_writes[0].structured_output.predicate_proposals
    assert len(proposals) == 8
    assert all(item.status == SourceVerifierProposalStatusV3.UNKNOWN for item in proposals)
    assert all(item.evidence_snapshot_refs == () for item in proposals)
    assert _scheduled_activity_names(history)[-1] == APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3


async def test_deterministic_boundary_rejects_evidence_not_in_official_excerpt_input() -> None:
    evidence_index = _evidence_index(with_verified_evidence=True)
    run_input = _run_input(
        evidence_index,
        team_run_id="team-run:source-verifier-forged-citation-v3",
    )
    forged_attempt_ref = "source-fetch-attempt:00000000-0000-4000-8000-000000000007"
    forged_snapshot_ref = "source-evidence-snapshot:00000000-0000-4000-8000-000000000008"
    proposals = tuple(
        SourceVerifierPredicateProposalV3(
            predicate=predicate,
            status=(
                SourceVerifierProposalStatusV3.SUPPORTED
                if predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else SourceVerifierProposalStatusV3.UNKNOWN
            ),
            source_fetch_attempt_refs=(forged_attempt_ref,)
            if predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else (),
            evidence_snapshot_refs=(forged_snapshot_ref,)
            if predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else (),
            evidence_content_hashes=(_EVIDENCE_HASH,)
            if predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else (),
            reason_codes=(
                "FETCH_VERIFIED_EVIDENCE_SUPPORTS"
                if predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
            ),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    artifact = SourceVerificationArtifactV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        source_fetch_attempt_refs=(forged_attempt_ref,),
        evidence_snapshot_refs=(forged_snapshot_ref,),
        evidence_content_hashes=(_EVIDENCE_HASH,),
        predicate_proposals=proposals,
        reason_codes=(
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )

    with pytest.raises(ApplicationError) as exc_info:
        SourceVerifierLiveTeamRunWorkflowV3._assert_agent_output(
            run_input,
            evidence_index,
            artifact,
        )

    assert exc_info.value.type == "SourceVerifierAgentEvidenceLineageRejected"


async def test_admission_block_stops_before_evidence_load_and_agent() -> None:
    evidence_index = _evidence_index(with_verified_evidence=True)
    port = InMemorySourceVerifierRuntimePortV3(
        evidence_indexes=(evidence_index,),
        admitted=False,
        admission_reason_codes=("SOURCE_VERIFIER_POLICY_BLOCKED",),
    )
    result, history = await _run_once(
        workflow_id="source-verifier-live-admission-block-v3",
        port=port,
        run_input=_run_input(evidence_index, team_run_id="team-run:source-verifier-block-v3"),
    )

    assert result.admission.admitted is False
    assert result.artifact_ref is None
    assert result.application_receipt is None
    assert result.usage is None
    assert port.evidence_load_calls == []
    assert port.artifact_writes == []
    assert port.application_requests == []
    assert _scheduled_activity_names(history) == [ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3]


async def test_same_team_run_cannot_reuse_admission_after_mandate_fence_drift() -> None:
    evidence_index = _evidence_index(with_verified_evidence=True)
    port = InMemorySourceVerifierRuntimePortV3(evidence_indexes=(evidence_index,))
    run_input = _run_input(
        evidence_index,
        team_run_id="team-run:source-verifier-admission-drift-v3",
    )

    first = await port.admit_run(run_input)
    assert first.admitted is True

    drifted = run_input.model_copy(update={"mandate_version": run_input.mandate_version + 1})
    with pytest.raises(RuntimeError, match="different fence"):
        await port.admit_run(drifted)
