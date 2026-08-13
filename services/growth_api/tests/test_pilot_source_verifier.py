from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

import growth_runtime.pilot_source_verifier as pilot_source_verifier
from growth_runtime.pilot_source_verifier import (
    PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
    PILOT_RECEIPT_VERIFIER_VERSION_V1,
    PILOT_SOURCE_VERIFIER_INPUT_TOKEN_LIMIT_V1,
    PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1,
    PILOT_SOURCE_VERIFIER_OUTPUT_TOKEN_LIMIT_V1,
    PILOT_SOURCE_VERIFIER_TOTAL_TOKEN_LIMIT_V1,
    PilotSourceVerifierCitationV1,
    PilotSourceVerifierError,
    PilotSourceVerifierModelResultV1,
    build_pilot_source_verifier_context_v1,
    pilot_official_route_verification_hash_v1,
    pilot_receipt_verification_hash_v1,
    run_pilot_source_verifier,
)
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceRefV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierOfficialEvidenceExcerptV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierSemanticDecisionSetV3,
    SourceVerifierSemanticPredicateDecisionV3,
    source_verifier_evidence_index_hash_v3,
    source_verifier_receipt_bound_excerpt_hash_v3,
)
from providers.contracts import canonical_sha256

pytestmark = pytest.mark.asyncio


async def test_real_model_budget_is_bounded_and_large_enough_for_the_strict_schema() -> None:
    assert PILOT_SOURCE_VERIFIER_INPUT_TOKEN_LIMIT_V1 == 8192
    assert PILOT_SOURCE_VERIFIER_OUTPUT_TOKEN_LIMIT_V1 == 4096
    assert PILOT_SOURCE_VERIFIER_TOTAL_TOKEN_LIMIT_V1 == 12288
    assert PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1 == 64_000


_CANDIDATE_REF = "search-candidate-observation:00000000-0000-4000-8000-000000000001"
_SEARCH_RUN_REF = "search-run:00000000-0000-4000-8000-000000000002"
_ATTEMPT_REF = "source-fetch-attempt:00000000-0000-4000-8000-000000000003"
_SNAPSHOT_REF = "source-evidence-snapshot:00000000-0000-4000-8000-000000000004"
_EVIDENCE_HASH = "a" * 64
_PROVIDER_RECEIPT_HASH = "b" * 64
_SOURCE_POLICY_HASH = "e" * 64
_PROVIDER_CONFIG_HASH = "f" * 64
_SNAPSHOT_HASH = f"sha256:{'6' * 64}"
_VERIFIED_AT = datetime(2026, 8, 10, tzinfo=UTC)
_OFFICIAL_URL = "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"
_SOURCE_LOCATOR_HASH = canonical_sha256(
    {
        "schema_version": "showra.growth.pilot-source-locator.v1",
        "source_uri": _OFFICIAL_URL,
    }
)
_SOURCE_DOCUMENT_HASH = f"sha256:{'3' * 64}"
_DISCOVERY_CANDIDATE_REF = "dashcandidate:" + "7" * 64
_DISCOVERY_PROVIDER_ID = "dashscope-web-search-v1"
_DISCOVERY_PROVIDER_VERSION = "dashscope-web-search-provider-v1"
_DISCOVERY_PROVIDER_KIND = "AI_WEB_SEARCH"
_DISCOVERY_QUERY_HASH = f"sha256:{'0' * 64}"
_DISCOVERY_RECEIPT_REF = "dashscope-search-receipt:pilot"
_DISCOVERY_RECEIPT_HASH = f"sha256:{'1' * 64}"
_DISCOVERY_RESULT_SET_HASH = f"sha256:{'4' * 64}"
_DISCOVERY_PROMPT_HASH = f"sha256:{'5' * 64}"
_DISCOVERY_QUERY_PLAN_REF = "account-discovery-query-plan:pilot"
_DISCOVERY_QUERY_PLAN_HASH = "8" * 64
_DISCOVERY_QUERY_PLAN_ARTIFACT_REF = "agent-artifact:query-plan-pilot"
_DISCOVERY_QUERY_PLAN_ARTIFACT_HASH = "9" * 64
_DISCOVERY_VARIANT_ID = "query-variant:official-pilot"
_DISCOVERY_SOURCE_REF = "dashdoc:" + "a" * 64
_RECEIPT_VERIFICATION_HASH = pilot_receipt_verification_hash_v1(
    source_uri=_OFFICIAL_URL,
    provider_config_hash=_PROVIDER_CONFIG_HASH,
    provider_receipt_payload_hash=_PROVIDER_RECEIPT_HASH,
    source_snapshot_hash=_SNAPSHOT_HASH,
    verified_at=_VERIFIED_AT,
)
_RECEIPT_VERIFICATION_REF = f"source-fetch-receipt-verification:{_RECEIPT_VERIFICATION_HASH[:32]}"
_OFFICIAL_VERIFICATION_HASH = pilot_official_route_verification_hash_v1(
    source_uri=_OFFICIAL_URL,
    source_host="static.cninfo.com.cn",
    source_document_hash=_SOURCE_DOCUMENT_HASH,
    source_locator_hash=_SOURCE_LOCATOR_HASH,
    discovery_candidate_ref=_DISCOVERY_CANDIDATE_REF,
    discovery_provider_id=_DISCOVERY_PROVIDER_ID,
    discovery_provider_version=_DISCOVERY_PROVIDER_VERSION,
    discovery_provider_kind=_DISCOVERY_PROVIDER_KIND,
    discovery_query_hash=_DISCOVERY_QUERY_HASH,
    discovery_receipt_ref=_DISCOVERY_RECEIPT_REF,
    discovery_receipt_hash=_DISCOVERY_RECEIPT_HASH,
    discovery_result_set_hash=_DISCOVERY_RESULT_SET_HASH,
    discovery_prompt_hash=_DISCOVERY_PROMPT_HASH,
    discovery_query_plan_ref=_DISCOVERY_QUERY_PLAN_REF,
    discovery_query_plan_hash=_DISCOVERY_QUERY_PLAN_HASH,
    discovery_query_plan_artifact_ref=_DISCOVERY_QUERY_PLAN_ARTIFACT_REF,
    discovery_query_plan_artifact_hash=_DISCOVERY_QUERY_PLAN_ARTIFACT_HASH,
    discovery_variant_id=_DISCOVERY_VARIANT_ID,
    discovery_source_ref=_DISCOVERY_SOURCE_REF,
    provider_receipt_payload_hash=_PROVIDER_RECEIPT_HASH,
    receipt_verification_hash=_RECEIPT_VERIFICATION_HASH,
)
_OFFICIAL_VERIFICATION_REF = f"official-source-verification:{_OFFICIAL_VERIFICATION_HASH[:32]}"


def _evidence_ref() -> SourceVerifierEvidenceRefV3:
    excerpt = SourceVerifierOfficialEvidenceExcerptV3(
        excerpt_ref="official-evidence-excerpt:meihu-pages-9-21",
        excerpt_location="PDF pages 9 and 21",
        excerpt_text=(
            "第9页：公司大批量生产月牙形摆线齿轮式变速箱油泵。"
            "第21页：公司采购的主要原材料包括内外转子。"
        ),
        official_source_verification_ref=_OFFICIAL_VERIFICATION_REF,
        official_source_verification_hash=_OFFICIAL_VERIFICATION_HASH,
        official_source_verifier_version=PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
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
    return SourceVerifierEvidenceRefV3(
        source_fetch_attempt_ref=_ATTEMPT_REF,
        evidence_snapshot_ref=_SNAPSHOT_REF,
        evidence_content_hash=_EVIDENCE_HASH,
        provider_binding_ref="source-fetch-provider-binding:official-public-document-v2",
        provider_config_hash=_PROVIDER_CONFIG_HASH,
        source_policy_hash=_SOURCE_POLICY_HASH,
        provider_receipt_ref="source-fetch-provider-receipt:pilot",
        provider_receipt_payload_hash=_PROVIDER_RECEIPT_HASH,
        receipt_verification_ref=_RECEIPT_VERIFICATION_REF,
        receipt_verification_hash=_RECEIPT_VERIFICATION_HASH,
        receipt_verifier_version=PILOT_RECEIPT_VERIFIER_VERSION_V1,
        receipt_verified_at=_VERIFIED_AT,
        official_excerpt=excerpt,
    )


def _index(*, with_evidence: bool) -> SourceVerifierEvidenceIndexV3:
    evidence = _evidence_ref()
    entries = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=(
                SourceVerifierEvidenceStatusV3.SUPPORTS
                if with_evidence and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else SourceVerifierEvidenceStatusV3.UNKNOWN
            ),
            evidence=(evidence,)
            if with_evidence and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else (),
            reason_codes=(
                "FETCH_VERIFIED_EVIDENCE_SUPPORTS"
                if with_evidence and predicate == SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
                else "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
            ),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    index_ref = f"source-verifier-evidence-index:pilot:{'ready' if with_evidence else 'empty'}"
    reason_codes = ("EVIDENCE_INDEX_READY",)
    index_hash = source_verifier_evidence_index_hash_v3(
        organization_id="organization:pilot",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=index_ref,
        source_policy_set_ref="source-policy-set:pilot",
        source_policy_set_hash=_SOURCE_POLICY_HASH,
        predicate_evidence=entries,
        reason_codes=reason_codes,
    )
    return SourceVerifierEvidenceIndexV3(
        organization_id="organization:pilot",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=index_ref,
        evidence_index_hash=index_hash,
        source_policy_set_ref="source-policy-set:pilot",
        source_policy_set_hash=_SOURCE_POLICY_HASH,
        predicate_evidence=entries,
        reason_codes=reason_codes,
    )


def _citation(**updates: Any) -> PilotSourceVerifierCitationV1:
    values: dict[str, Any] = {
        "source_uri": _OFFICIAL_URL,
        "source_host": "static.cninfo.com.cn",
        "source_fetch_attempt_ref": _ATTEMPT_REF,
        "evidence_snapshot_ref": _SNAPSHOT_REF,
        "evidence_content_hash": _EVIDENCE_HASH,
        "provider_binding_ref": ("source-fetch-provider-binding:official-public-document-v2"),
        "provider_config_hash": _PROVIDER_CONFIG_HASH,
        "source_policy_hash": _SOURCE_POLICY_HASH,
        "provider_receipt_ref": "source-fetch-provider-receipt:pilot",
        "provider_receipt_payload_hash": _PROVIDER_RECEIPT_HASH,
        "source_snapshot_hash": _SNAPSHOT_HASH,
        "receipt_verification_ref": _RECEIPT_VERIFICATION_REF,
        "receipt_verification_hash": _RECEIPT_VERIFICATION_HASH,
        "receipt_verifier_version": PILOT_RECEIPT_VERIFIER_VERSION_V1,
        "receipt_verified_at": _VERIFIED_AT,
        "official_source_verification_ref": _OFFICIAL_VERIFICATION_REF,
        "official_source_verification_hash": _OFFICIAL_VERIFICATION_HASH,
        "official_source_verifier_version": (PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1),
        "discovery_candidate_ref": _DISCOVERY_CANDIDATE_REF,
        "discovery_provider_id": _DISCOVERY_PROVIDER_ID,
        "discovery_provider_version": _DISCOVERY_PROVIDER_VERSION,
        "discovery_provider_kind": _DISCOVERY_PROVIDER_KIND,
        "discovery_query_hash": _DISCOVERY_QUERY_HASH,
        "discovery_receipt_ref": _DISCOVERY_RECEIPT_REF,
        "discovery_receipt_hash": _DISCOVERY_RECEIPT_HASH,
        "discovery_result_set_hash": _DISCOVERY_RESULT_SET_HASH,
        "discovery_prompt_hash": _DISCOVERY_PROMPT_HASH,
        "discovery_query_plan_ref": _DISCOVERY_QUERY_PLAN_REF,
        "discovery_query_plan_hash": _DISCOVERY_QUERY_PLAN_HASH,
        "discovery_query_plan_artifact_ref": (_DISCOVERY_QUERY_PLAN_ARTIFACT_REF),
        "discovery_query_plan_artifact_hash": (_DISCOVERY_QUERY_PLAN_ARTIFACT_HASH),
        "discovery_variant_id": _DISCOVERY_VARIANT_ID,
        "discovery_source_ref": _DISCOVERY_SOURCE_REF,
        "source_locator_hash": _SOURCE_LOCATOR_HASH,
        "source_document_hash": _SOURCE_DOCUMENT_HASH,
    }
    values.update(updates)
    return PilotSourceVerifierCitationV1(**values)


def _semantic_decisions(agent_input: Any) -> SourceVerifierSemanticDecisionSetV3:
    decisions: list[SourceVerifierSemanticPredicateDecisionV3] = []
    for indexed in agent_input.evidence_index.predicate_evidence:
        if indexed.evidence:
            decision = SourceVerifierSemanticPredicateDecisionV3(
                predicate=indexed.predicate,
                status=SourceVerifierProposalStatusV3.SUPPORTED,
                evidence_ordinals=(0,),
            )
        else:
            decision = SourceVerifierSemanticPredicateDecisionV3(
                predicate=indexed.predicate,
                status=SourceVerifierProposalStatusV3.UNKNOWN,
                evidence_ordinals=(),
            )
        decisions.append(decision)
    return SourceVerifierSemanticDecisionSetV3(decisions=tuple(decisions))


async def test_report_separates_verified_transport_facts_proposals_and_unknowns() -> None:
    index = _index(with_evidence=True)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
        model_bundle_version="injected-test-model-v1",
    )
    calls = 0

    async def model_runner(agent_input):
        nonlocal calls
        calls += 1
        excerpts = tuple(
            evidence.official_excerpt
            for predicate in agent_input.evidence_index.predicate_evidence
            for evidence in predicate.evidence
            if evidence.official_excerpt is not None
        )
        assert len(excerpts) <= 16
        assert sum(len(excerpt.excerpt_text) for excerpt in excerpts) <= 6400
        assert (
            len(agent_input.model_dump_json().encode("utf-8"))
            <= PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1
        )
        return PilotSourceVerifierModelResultV1(
            semantic_decisions=_semantic_decisions(agent_input),
            provider="injected-test-runner",
            request_count=1,
            tool_call_count=0,
            input_tokens=100,
            output_tokens=50,
        )

    report = await run_pilot_source_verifier(
        index,
        context=context,
        citations=(_citation(),),
        model_runner=model_runner,
    )

    assert calls == 1
    assert report.run_status == "PROPOSAL_READY"
    assert len(report.facts) == 1
    assert report.facts[0].source_uri == _OFFICIAL_URL
    assert "公司采购的主要原材料包括内外转子" in report.facts[0].excerpt_text
    assert len(report.inferences) == 1
    assert report.inferences[0].predicate.value == "MAKE_OR_BUY"
    assert len(report.unknowns) == 7
    assert report.artifact is not None
    assert report.artifact_persisted is False
    assert report.application_persisted is False
    assert report.qualification_grant_count == 0
    assert report.journey_write_count == 0
    assert report.external_send_count == 0


async def test_zero_official_evidence_defers_before_model_call() -> None:
    index = _index(with_evidence=False)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
        model_bundle_version="must-not-run",
    )

    async def forbidden_runner(_agent_input):
        raise AssertionError("model must not run")

    report = await run_pilot_source_verifier(
        index,
        context=context,
        citations=(),
        model_runner=forbidden_runner,
    )

    assert report.run_status == "DEFERRED_NO_VERIFIED_OFFICIAL_EVIDENCE"
    assert report.model_request_count == 0
    assert len(report.unknowns) == 8


async def test_citation_tamper_fails_before_model_call() -> None:
    index = _index(with_evidence=True)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
        model_bundle_version="must-not-run",
    )

    async def forbidden_runner(_agent_input):
        raise AssertionError("model must not run")

    with pytest.raises(
        PilotSourceVerifierError,
        match="PILOT_SOURCE_VERIFIER_CITATION_INVALID",
    ):
        await run_pilot_source_verifier(
            index,
            context=context,
            citations=(_citation().model_copy(update={"receipt_verification_hash": "9" * 64}),),
            model_runner=forbidden_runner,
        )


@pytest.mark.parametrize(
    ("field", "tampered_value"),
    (
        ("source_uri", "https://evil.example/finalpage/fake.PDF"),
        ("source_locator_hash", f"sha256:{'2' * 64}"),
        ("source_document_hash", f"sha256:{'7' * 64}"),
        ("discovery_receipt_hash", f"sha256:{'8' * 64}"),
    ),
)
async def test_citation_visible_closure_tamper_fails_before_model_call(
    field: str,
    tampered_value: str,
) -> None:
    index = _index(with_evidence=True)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
        model_bundle_version="must-not-run",
    )
    calls = 0

    async def forbidden_runner(_agent_input):
        nonlocal calls
        calls += 1
        raise AssertionError("model must not run")

    tampered = _citation().model_copy(update={field: tampered_value})
    with pytest.raises(
        PilotSourceVerifierError,
        match="PILOT_SOURCE_VERIFIER_CITATION_INVALID",
    ):
        await run_pilot_source_verifier(
            index,
            context=context,
            citations=(tampered,),
            model_runner=forbidden_runner,
        )
    assert calls == 0


async def test_default_runner_never_falls_back_to_offline_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    index = _index(with_evidence=True)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
    )

    with pytest.raises(
        PilotSourceVerifierError,
        match="PILOT_SOURCE_VERIFIER_APPROVED_MODEL_REQUIRED",
    ):
        await run_pilot_source_verifier(
            index,
            context=context,
            citations=(_citation(),),
        )


async def test_model_input_history_ceiling_fails_before_any_model_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _index(with_evidence=True)
    context = build_pilot_source_verifier_context_v1(
        index,
        candidate_legal_name_hint="湖南美湖智造股份有限公司",
    )
    calls = 0

    async def forbidden_runner(agent_input):
        del agent_input
        nonlocal calls
        calls += 1
        raise AssertionError("oversized input must fail before the model runner")

    monkeypatch.setattr(
        pilot_source_verifier,
        "PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1",
        1,
    )
    with pytest.raises(
        PilotSourceVerifierError,
        match="PILOT_SOURCE_VERIFIER_MODEL_INPUT_TOO_LARGE",
    ):
        await run_pilot_source_verifier(
            index,
            context=context,
            citations=(_citation(),),
            model_runner=forbidden_runner,
        )
    assert calls == 0
