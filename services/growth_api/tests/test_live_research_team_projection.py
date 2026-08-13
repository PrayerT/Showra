from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from growth_runtime.live_research_agent_contracts import (
    LiveResearchAgentLineageV2,
    SafeProductCandidateProjectionV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_team_agents import (
    LiveResearchAgentInputLoadRequestV2,
)
from growth_runtime.live_research_team_contracts import LiveResearchTeamRoleV1
from growth_runtime.live_research_team_django_port import (
    LiveResearchTeamPersistenceConflict,
)
from growth_runtime.live_research_team_projection import (
    DjangoLiveResearchAgentInputProjectionServiceV2,
    _candidate_from_assessment,
    _catalog_derived_query_terms,
    _portfolio_candidates,
)


def _assessment(
    *,
    product_id: str,
    suffix: str,
    status: str = "READY",
    applications: list[dict[str, object]] | None = None,
) -> SimpleNamespace:
    evidence_id = str(uuid4())
    claim_id = str(uuid4())
    product = SimpleNamespace(
        id=uuid4(),
        product_name=f"粉末冶金转子 {suffix}",
        category="sintered-pump-rotors",
        applications=(
            applications
            if applications is not None
            else [
                {
                    "value": "油泵内外转子组件",
                    "epistemic_type": "VERIFIED_FACT",
                },
                {
                    "value": "用于变速箱油泵",
                    "epistemic_type": "SUPPORTED_INFERENCE",
                },
            ]
        ),
        approved_claims=[{"claim_id": claim_id}],
        evidence_refs=[{"evidence_id": evidence_id}],
        content_hash="sha256:" + ("a" * 64),
    )
    return SimpleNamespace(
        id=uuid4(),
        catalog_product_id=product_id,
        status=status,
        product_snapshot=product,
        content_hash="sha256:" + ("b" * 64),
    )


def _lineage(request: LiveResearchAgentInputLoadRequestV2) -> LiveResearchAgentLineageV2:
    return LiveResearchAgentLineageV2(
        organization_id=request.organization_id,
        team_run_id=request.team_run_id,
        work_item_ref=request.work_item_ref,
        mandate_ref=request.mandate_ref,
        mandate_content_hash=request.mandate_content_hash,
        subject_ref=request.subject_ref,
        subject_content_hash=request.subject_content_hash,
        prompt_bundle_version="live-research-team-prompts-v1",
        model_bundle_version="live-research-team-model-bundle-v1",
        toolset_version="no-tools-v1",
        policy_bundle_version="live-research-agent-application.v2",
    )


def _receipt_for(*assessments: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(
        assessments=tuple(
            SimpleNamespace(
                assessment_ref=f"product-promotion-assessment:{value.id}",
                content_hash=value.content_hash,
                status=value.status,
            )
            for value in assessments
        )
    )


def _portfolio_request() -> LiveResearchAgentInputLoadRequestV2:
    mandate_id = uuid4()
    return LiveResearchAgentInputLoadRequestV2(
        organization_id=f"organization:{uuid4()}",
        team_id=f"company-growth-team:{uuid4()}",
        runtime_binding_id=f"runtime-binding:{uuid4()}",
        team_run_id=f"team-run:{uuid4()}",
        activation_epoch=1,
        binding_generation=1,
        role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        work_item_ref=f"team-work-item:{uuid4()}",
        role_ordinal=1,
        mandate_ref=f"growth-mandate:{mandate_id}:v1",
        mandate_version=1,
        mandate_content_hash="c" * 64,
        subject_ref=f"growth-mandate:{mandate_id}:v1",
        subject_content_hash="c" * 64,
        idempotency_key="live-research-projection-test-v1",
    )


def test_candidate_projection_separates_fact_and_inference_with_stable_refs() -> None:
    product_id = str(uuid4())
    candidate = _candidate_from_assessment(_assessment(product_id=product_id, suffix="A"))

    assert candidate.catalog_product_ref == f"catalog-product:{product_id}"
    assert candidate.verified_application_facts == ("油泵内外转子组件",)
    assert candidate.supported_application_inferences == ("用于变速箱油泵",)
    assert candidate.product_snapshot_hash == "a" * 64
    assert candidate.promotion_assessment_hash == "b" * 64
    assert candidate.approved_claim_refs[0].startswith("catalog-approved-claim:")
    assert candidate.evidence_refs[0].startswith("catalog-evidence:")


def test_catalog_query_aliases_keep_lineage_but_expose_exact_short_phrases() -> None:
    product_terms = _catalog_derived_query_terms(
        ("粉末冶金内外转子组件", "sintered-pump-rotors"),
        preferred_suffix_length=4,
        field="query product term",
        prefer_specific_cjk=True,
    )
    application_terms = _catalog_derived_query_terms(
        ("润滑油泵及小型容积泵用内外转子组件候选应用",),
        preferred_suffix_length=2,
        field="query application term",
    )

    assert product_terms[0] == "粉末冶金内外转子"
    assert "内外转子" in product_terms
    assert "粉末冶金内外转子组件" not in product_terms
    assert application_terms[0] == "油泵"
    assert "润滑油泵" in application_terms
    assert all(
        term in "粉末冶金内外转子组件" or term == "sintered-pump-rotors" for term in product_terms
    )
    assert all(term in "润滑油泵及小型容积泵用内外转子组件候选应用" for term in application_terms)


def test_specific_product_term_keeps_product_name_ahead_of_a_longer_category() -> None:
    product_terms = _catalog_derived_query_terms(
        ("超精密齿轮组件", "汽车动力传动零部件"),
        preferred_suffix_length=4,
        field="query product term",
        prefer_specific_cjk=True,
    )

    assert product_terms[:2] == ("超精密齿轮", "精密齿轮")
    assert product_terms.index("汽车动力传动") > product_terms.index("精密齿轮")


@pytest.mark.parametrize("epistemic_type", ["UNKNOWN", "HYPOTHESIS", "FABRICATED"])
def test_candidate_projection_rejects_unusable_application_epistemic_types(
    epistemic_type: str,
) -> None:
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_READY_PRODUCT_INVALID",
    ):
        _candidate_from_assessment(
            _assessment(
                product_id=str(uuid4()),
                suffix="unsafe",
                applications=[
                    {
                        "value": "不能作为事实进入 Agent",
                        "epistemic_type": epistemic_type,
                    }
                ],
            )
        )


def test_portfolio_candidate_set_covers_every_mandate_product_in_mandate_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id, second_id = str(uuid4()), str(uuid4())
    first = _assessment(product_id=first_id, suffix="A")
    second = _assessment(product_id=second_id, suffix="B")
    mandate = SimpleNamespace(
        allowed_product_ids=[first_id, second_id],
        allowed_regions=["CN-JS"],
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_projection._operational_assessments",
        lambda value, runtime_binding_id, receipt: [second, first],
    )

    candidates = _portfolio_candidates(  # type: ignore[arg-type]
        mandate,
        runtime_binding_id=uuid4(),
        receipt=_receipt_for(first, second),  # type: ignore[arg-type]
    )

    assert tuple(value.catalog_product_ref for value in candidates) == (
        f"catalog-product:{first_id}",
        f"catalog-product:{second_id}",
    )


def test_portfolio_candidate_set_keeps_ready_products_when_another_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready_id, not_ready_id = str(uuid4()), str(uuid4())
    ready = _assessment(product_id=ready_id, suffix="READY")
    not_ready = _assessment(
        product_id=not_ready_id,
        suffix="NOT-READY",
        status="NOT_READY",
    )
    mandate = SimpleNamespace(
        allowed_product_ids=[ready_id, not_ready_id],
        allowed_regions=["CN-JS"],
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_projection._operational_assessments",
        lambda value, runtime_binding_id, receipt: [ready, not_ready],
    )

    candidates = _portfolio_candidates(  # type: ignore[arg-type]
        mandate,
        runtime_binding_id=uuid4(),
        receipt=_receipt_for(ready, not_ready),  # type: ignore[arg-type]
    )

    assert tuple(value.catalog_product_ref for value in candidates) == (
        f"catalog-product:{ready_id}",
    )


def test_production_portfolio_input_exposes_all_candidates_and_mandate_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _portfolio_request()
    first_id, second_id = str(uuid4()), str(uuid4())
    candidates = tuple(
        _candidate_from_assessment(_assessment(product_id=value, suffix=str(index)))
        for index, value in enumerate((first_id, second_id), start=1)
    )
    mandate = SimpleNamespace(
        organization_id=uuid4(),
        allowed_product_ids=[first_id, second_id],
        allowed_regions=["CN-JS"],
        allowed_account_types=["OIL_PUMP_OEM"],
        blocked_industries=["WEAPONS"],
    )
    lineage = _lineage(request)
    team_run = SimpleNamespace(id=uuid4(), usage={})
    monkeypatch.setattr(
        "growth_runtime.live_research_team_projection._lineage",
        lambda value, mandate: (lineage, SimpleNamespace(), team_run),
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_projection._portfolio_candidates",
        lambda value, runtime_binding_id, receipt: candidates,
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_projection._product_truth_receipt_for_team_run",
        lambda value: SimpleNamespace(),
    )

    result = DjangoLiveResearchAgentInputProjectionServiceV2().load(
        request,
        mandate=mandate,  # type: ignore[arg-type]
        subject=SimpleNamespace(),  # type: ignore[arg-type]
        predecessor_artifacts=(),
    )

    role_input = result.portfolio_strategist_input
    assert role_input is not None
    assert role_input.candidate_projections == candidates
    assert role_input.allowed_regions == ("CN-JS",)
    assert role_input.allowed_target_account_types == ("OIL_PUMP_OEM",)
    assert role_input.blocked_industries == ("WEAPONS",)
    assert role_input.candidate_projection_hashes == tuple(
        canonical_live_research_agent_hash(value) for value in candidates
    )
    assert all(isinstance(value, SafeProductCandidateProjectionV2) for value in candidates)
