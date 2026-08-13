"""Pure deterministic preparation for Agent-led LIVE account discovery.

No function in this module imports Django models, invokes a Provider, writes a
domain row, or calls the legacy ``production_pilot`` executor.  A future
PostgreSQL Activity may persist the returned receipt with a request-hash CAS
and then materialize the explicitly listed contract migrations.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pydantic import TypeAdapter

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    QueryPlanRiskDecisionV2,
    canonical_live_research_agent_hash,
)
from .live_research_exact_search_contracts import (
    ExactSearchExecutionDispositionV1,
    ExactSearchPreparationStatusV1,
    LiveResearchAcceptedAgentStageV1,
    LiveResearchAccountDiscoveryExactQueryDocumentV1,
    LiveResearchExactSearchContractGapV1,
    LiveResearchExactSearchPreparationReceiptV1,
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchRunPlanV1,
    LiveResearchExactSearchVariantPlanV1,
    LiveResearchExactStudyPlanV1,
    LiveResearchHypothesisMaterializationPreparationV1,
)
from .live_research_team_contracts import LiveResearchTeamRoleV1


class LiveResearchExactSearchPreparationConflict(RuntimeError):
    """Stable fail-closed conflict for a durable receipt adapter."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def _hash(value: Any) -> str:
    if isinstance(value, dict):
        value = TypeAdapter(dict[str, Any]).dump_python(value, mode="json")
    return canonical_payload_hash(value)


def _unique_codes(values: Iterable[str], *, limit: int = 16) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
        if len(result) == limit:
            break
    return tuple(result)


def _normalized_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _industry_is_blocked(value: str, blocked_industries: tuple[str, ...]) -> bool:
    normalized = _normalized_text(value)
    return any(
        blocked and (blocked in normalized or normalized in blocked)
        for blocked in (_normalized_text(item) for item in blocked_industries)
    )


def _policy_covers_region(region: str, policy_regions: tuple[str, ...]) -> bool:
    return any(
        region == covered or ("-" not in covered and region.startswith(covered + "-"))
        for covered in policy_regions
    )


def _lineage_core(value: Any) -> tuple[str, str, str, str, str, str]:
    lineage = value.lineage
    return (
        lineage.organization_id,
        lineage.team_run_id,
        lineage.mandate_ref,
        lineage.mandate_content_hash,
        lineage.subject_ref,
        lineage.subject_content_hash,
    )


def _authority_lineage_core(
    request: LiveResearchExactSearchPreparationRequestV1,
) -> tuple[str, str, str, str, str, str]:
    authority = request.authority
    return (
        authority.organization_id,
        authority.team_run_id,
        authority.mandate_ref,
        authority.mandate_content_hash,
        authority.subject_ref,
        authority.subject_content_hash,
    )


def _stage_matches(
    stage: LiveResearchAcceptedAgentStageV1,
    *,
    request: LiveResearchExactSearchPreparationRequestV1,
    role: LiveResearchTeamRoleV1,
    work_item_ref: str,
    artifact_hash: str,
    decision: str,
) -> bool:
    authority = request.authority
    return (
        stage.organization_id == authority.organization_id
        and stage.team_run_id == authority.team_run_id
        and stage.work_item_ref == work_item_ref
        and stage.role is role
        and stage.artifact_hash == artifact_hash
        and stage.application_target_ref == authority.subject_ref
        and stage.application_target_content_hash == authority.subject_content_hash
        and stage.business_decision == decision
    )


def _semantic_block_codes(
    request: LiveResearchExactSearchPreparationRequestV1,
) -> tuple[str, ...]:
    authority = request.authority
    product_truth = request.product_truth_receipt
    product = request.product_binding
    proposal = request.hypothesis_proposal
    growth = request.growth_lead_selection
    plan = request.query_plan
    risk = request.risk_review
    provider = request.provider_snapshot
    proposal_hash = canonical_live_research_agent_hash(proposal)
    growth_hash = canonical_live_research_agent_hash(growth)
    plan_hash = canonical_live_research_agent_hash(plan)
    risk_hash = canonical_live_research_agent_hash(risk)
    reasons: list[str] = []

    if request.authority_hash != _hash(authority):
        reasons.append("EXACT_SEARCH_AUTHORITY_HASH_DRIFT")
    if request.product_truth_receipt_hash != _hash(product_truth):
        reasons.append("PRODUCT_TRUTH_RECEIPT_HASH_DRIFT")
    if request.product_binding_hash != _hash(product):
        reasons.append("PRODUCT_TRUTH_BINDING_HASH_DRIFT")
    if request.provider_snapshot_hash != _hash(provider):
        reasons.append("SEARCH_PROVIDER_SNAPSHOT_HASH_DRIFT")

    expected_lineage = _authority_lineage_core(request)
    if any(_lineage_core(value) != expected_lineage for value in (proposal, growth, plan, risk)):
        reasons.append("ACCEPTED_AGENT_LINEAGE_DRIFT")

    if not _stage_matches(
        request.hypothesis_stage,
        request=request,
        role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        work_item_ref=proposal.lineage.work_item_ref,
        artifact_hash=proposal_hash,
        decision="PROCEED",
    ):
        reasons.append("HYPOTHESIS_APPLICATION_LINEAGE_DRIFT")
    if not _stage_matches(
        request.growth_lead_stage,
        request=request,
        role=LiveResearchTeamRoleV1.GROWTH_LEAD,
        work_item_ref=growth.lineage.work_item_ref,
        artifact_hash=growth_hash,
        decision="PROCEED",
    ):
        reasons.append("GROWTH_SELECTION_APPLICATION_LINEAGE_DRIFT")
    if not _stage_matches(
        request.query_plan_stage,
        request=request,
        role=LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        work_item_ref=plan.lineage.work_item_ref,
        artifact_hash=plan_hash,
        decision="PROCEED",
    ):
        reasons.append("QUERY_PLAN_APPLICATION_LINEAGE_DRIFT")
    if not _stage_matches(
        request.risk_review_stage,
        request=request,
        role=LiveResearchTeamRoleV1.RISK_REVIEWER,
        work_item_ref=risk.lineage.work_item_ref,
        artifact_hash=risk_hash,
        decision="ALLOW",
    ):
        reasons.append("RISK_REVIEW_APPLICATION_LINEAGE_DRIFT")

    if (
        growth.decision.value != "SELECT"
        or growth.selected_hypothesis_proposal_ref != proposal.proposal_ref
        or growth.selected_hypothesis_proposal_hash != proposal_hash
        or request.hypothesis_stage.artifact_ref not in growth.source_artifact_refs
    ):
        reasons.append("GROWTH_SELECTION_DID_NOT_ACCEPT_HYPOTHESIS")
    if (
        plan.selected_hypothesis_ref != proposal.proposal_ref
        or plan.selected_hypothesis_hash != proposal_hash
        or plan.product_snapshot_ref != proposal.product_snapshot_ref
        or plan.product_snapshot_hash != proposal.product_snapshot_hash
    ):
        reasons.append("QUERY_PLAN_SELECTED_HYPOTHESIS_DRIFT")
    if (
        risk.decision is not QueryPlanRiskDecisionV2.ALLOW
        or risk.query_plan_ref != plan.plan_ref
        or risk.query_plan_hash != plan_hash
        or risk.reviewed_variant_ids != tuple(item.variant_id for item in plan.variants)
        or risk.blocked_variant_ids
    ):
        reasons.append("QUERY_PLAN_RISK_ALLOW_NOT_PRESERVED")

    if (
        product_truth.organization_id != authority.organization_id
        or product_truth.team_id != authority.team_id
        or product_truth.runtime_binding_id != authority.runtime_binding_id
        or product_truth.requesting_team_run_ref != authority.team_run_id
        or product_truth.activation_epoch != authority.activation_epoch
        or product_truth.binding_generation != authority.binding_generation
        or product_truth.mandate_ref != authority.mandate_ref
        or product_truth.mandate_version != authority.mandate_version
        or product_truth.mandate_content_hash != authority.mandate_content_hash
        or not product_truth.portfolio_admitted
    ):
        reasons.append("PRODUCT_TRUTH_RECEIPT_SCOPE_DRIFT")
    if (
        product.organization_id != authority.organization_id
        or product.materialization_team_run_ref != product_truth.materialization_team_run_ref
        or product.portfolio_snapshot_ref != product_truth.portfolio_snapshot_ref
        or product.portfolio_snapshot_hash != product_truth.portfolio_snapshot_hash
        or product.catalog_product_ref != proposal.catalog_product_ref
        or product.product_snapshot_ref != proposal.product_snapshot_ref
        or product.product_snapshot_hash != proposal.product_snapshot_hash
        or product.promotion_assessment_ref != proposal.promotion_assessment_ref
        or product.promotion_assessment_hash != proposal.promotion_assessment_hash
    ):
        reasons.append("PRODUCT_TRUTH_SELECTED_PRODUCT_DRIFT")
    ready_assessments = tuple(
        item
        for item in product_truth.assessments
        if item.assessment_ref == product.promotion_assessment_ref and item.status == "READY"
    )
    if (
        len(ready_assessments) != 1
        or ready_assessments[0].content_hash.removeprefix("sha256:")
        != product.promotion_assessment_hash
    ):
        reasons.append("PRODUCT_TRUTH_READY_ASSESSMENT_MISSING")

    if product.catalog_product_ref not in authority.allowed_catalog_product_refs:
        reasons.append("SELECTED_PRODUCT_OUTSIDE_MANDATE")
    proposal_regions = set(proposal.geographic_regions)
    allowed_regions = set(authority.allowed_regions)
    blocked_regions = set(authority.blocked_regions)
    if not proposal_regions.issubset(allowed_regions) or proposal_regions & blocked_regions:
        reasons.append("HYPOTHESIS_REGION_OUTSIDE_MANDATE")
    if (
        not set(plan.allowed_regions).issubset(allowed_regions)
        or set(plan.allowed_regions) & blocked_regions
    ):
        reasons.append("QUERY_PLAN_REGION_OUTSIDE_MANDATE")
    if not set(plan.allowed_account_types).issubset(set(authority.allowed_account_types)):
        reasons.append("QUERY_PLAN_ACCOUNT_TYPE_OUTSIDE_MANDATE")
    if proposal.target_account_type not in authority.allowed_account_types:
        reasons.append("HYPOTHESIS_ACCOUNT_TYPE_OUTSIDE_MANDATE")
    if _industry_is_blocked(proposal.downstream_industry, authority.blocked_industries):
        reasons.append("HYPOTHESIS_INDUSTRY_BLOCKED_BY_MANDATE")
    if plan.total_max_cost_micros > authority.total_research_budget_micros:
        reasons.append("QUERY_PLAN_EXCEEDS_MANDATE_BUDGET")

    if provider.organization_id != authority.organization_id:
        reasons.append("SEARCH_PROVIDER_ORGANIZATION_DRIFT")
    if not provider.admitted_at <= authority.scheduled_for < provider.expires_at:
        reasons.append("SEARCH_PROVIDER_WINDOW_NOT_ACTIVE")
    if (
        provider.source_policy_expires_at is not None
        and authority.scheduled_for >= provider.source_policy_expires_at
    ):
        reasons.append("SEARCH_SOURCE_POLICY_EXPIRED")
    if (
        "buyer-evidence-research" not in provider.allowed_purposes
        or "buyer-evidence-research" in provider.prohibited_purposes
    ):
        reasons.append("SEARCH_PROVIDER_PURPOSE_NOT_ADMITTED")
    if plan.total_max_calls > provider.stage_call_limit:
        reasons.append("QUERY_PLAN_EXCEEDS_PROVIDER_CALL_LIMIT")
    if plan.total_max_cost_micros > provider.stage_cost_limit_micros:
        reasons.append("QUERY_PLAN_EXCEEDS_PROVIDER_COST_LIMIT")
    for variant in plan.variants:
        if not set(variant.regions).issubset(proposal_regions):
            reasons.append("QUERY_VARIANT_OUTSIDE_HYPOTHESIS_REGION")
        if any(not _policy_covers_region(region, provider.regions) for region in variant.regions):
            reasons.append("QUERY_VARIANT_OUTSIDE_PROVIDER_REGION")
        if variant.language not in provider.languages:
            reasons.append("QUERY_VARIANT_LANGUAGE_NOT_ADMITTED")
        if provider.source_types and not set(variant.source_types).issubset(
            set(provider.source_types)
        ):
            reasons.append("QUERY_VARIANT_SOURCE_TYPE_NOT_ADMITTED")
        if variant.max_pages > variant.max_calls:
            reasons.append("QUERY_VARIANT_PAGE_CALL_BUDGET_INVALID")
        if variant.max_cost_micros > (variant.max_calls * provider.max_cost_micros_per_request):
            reasons.append("QUERY_VARIANT_PROVIDER_COST_AUTHORITY_INSUFFICIENT")
    return _unique_codes(reasons)


def _hypothesis_preparation(
    request: LiveResearchExactSearchPreparationRequestV1,
) -> LiveResearchHypothesisMaterializationPreparationV1:
    proposal = request.hypothesis_proposal
    product = request.product_binding
    body = {
        "schema_version": "showra.growth.hypothesis-materialization-preparation.v1",
        "proposal_artifact_ref": request.hypothesis_stage.artifact_ref,
        "proposal_artifact_hash": request.hypothesis_stage.artifact_hash,
        "proposal_application_ref": request.hypothesis_stage.application_ref,
        "proposal_application_hash": request.hypothesis_stage.application_hash,
        "proposal_application_service_version": (
            request.hypothesis_stage.application_service_version
        ),
        "proposal_application_policy_version": (
            request.hypothesis_stage.application_policy_version
        ),
        "proposal_ref": proposal.proposal_ref,
        "proposal_hash": canonical_live_research_agent_hash(proposal),
        "growth_selection_artifact_ref": request.growth_lead_stage.artifact_ref,
        "growth_selection_artifact_hash": request.growth_lead_stage.artifact_hash,
        "growth_selection_application_ref": request.growth_lead_stage.application_ref,
        "growth_selection_application_hash": request.growth_lead_stage.application_hash,
        "growth_selection_application_service_version": (
            request.growth_lead_stage.application_service_version
        ),
        "growth_selection_application_policy_version": (
            request.growth_lead_stage.application_policy_version
        ),
        "growth_selection_hash": canonical_live_research_agent_hash(request.growth_lead_selection),
        "product_truth_receipt_hash": request.product_truth_receipt_hash,
        "materialization_team_run_ref": product.materialization_team_run_ref,
        "portfolio_snapshot_ref": product.portfolio_snapshot_ref,
        "portfolio_snapshot_hash": product.portfolio_snapshot_hash,
        "catalog_product_ref": product.catalog_product_ref,
        "product_snapshot_ref": product.product_snapshot_ref,
        "product_snapshot_hash": product.product_snapshot_hash,
        "promotion_assessment_ref": product.promotion_assessment_ref,
        "promotion_assessment_hash": product.promotion_assessment_hash,
        "assessment_gate_content_hashes": product.assessment_gate_content_hashes,
        "application_scenario": proposal.application_scenario,
        "downstream_industry": proposal.downstream_industry,
        "target_account_type": proposal.target_account_type,
        "geographic_regions": proposal.geographic_regions,
        "value_chain_position": proposal.value_chain_position,
        "value_proposition": proposal.value_proposition,
        "conversion_action": proposal.conversion_action,
        "supporting_evidence_refs": proposal.supporting_evidence_refs,
        "assumption_codes": proposal.assumption_codes,
        "unknown_codes": proposal.unknown_codes,
        "risk_codes": proposal.risk_codes,
        "legacy_materialization_allowed": False,
        "missing_legacy_fields": (
            "geographic_region",
            "preferred_channel",
            "research_source_feasibility",
            "product_market_gates",
            "product_market_score",
            "score_version",
            "selection_rationale",
            "confidence",
            "supporting_evidence",
            "source_artifact_ids",
            "multi_region_materialization_policy",
        ),
    }
    digest = _hash(body)
    return LiveResearchHypothesisMaterializationPreparationV1(
        preparation_ref=f"hypothesis-materialization-plan:{digest[:32]}",
        preparation_hash=digest,
        **body,
    )


def _variant_plan(
    request: LiveResearchExactSearchPreparationRequestV1,
    *,
    hypothesis: LiveResearchHypothesisMaterializationPreparationV1,
    variant_index: int,
) -> LiveResearchExactSearchVariantPlanV1:
    plan = request.query_plan
    variant = plan.variants[variant_index]
    provider = request.provider_snapshot
    query_document = LiveResearchAccountDiscoveryExactQueryDocumentV1(
        query_plan_ref=plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        variant_id=variant.variant_id,
        intent_code=variant.intent_code,
        selected_hypothesis_preparation_ref=hypothesis.preparation_ref,
        selected_hypothesis_preparation_hash=hypothesis.preparation_hash,
        product_snapshot_ref=plan.product_snapshot_ref,
        product_snapshot_hash=plan.product_snapshot_hash,
        provider_binding_ref=provider.provider_binding_ref,
        provider_binding_fingerprint=provider.provider_binding_fingerprint,
        provider_admission_ref=provider.provider_admission_ref,
        provider_admission_hash=provider.provider_admission_hash,
        provider_id=provider.provider_id,
        provider_version=provider.provider_version,
        binding_version=provider.binding_version,
        provider_registry_hash=provider.provider_registry_hash,
        provider_capabilities_hash=provider.provider_capabilities_hash,
        source_id=provider.source_id,
        source_policy_set_hash=provider.source_policy_set_hash,
        source_policy_hash=provider.source_policy_hash,
        network_policy_hash=provider.network_policy_hash,
        response_receipt_key_id=provider.response_receipt_key_id,
        response_receipt_key_version=provider.response_receipt_key_version,
        response_receipt_key_sha256=provider.response_receipt_key_sha256,
        product_terms=variant.product_terms,
        application_terms=variant.application_terms,
        direct_account_role_terms=variant.direct_account_role_terms,
        negative_terms=variant.negative_terms,
        regions=variant.regions,
        allowed_account_types=plan.allowed_account_types,
        language=variant.language,
        source_types=variant.source_types,
        published_after=request.authority.query_published_after,
        published_before=request.authority.query_published_before,
        page_size=provider.request_page_size,
        max_pages=variant.max_pages,
        max_calls=variant.max_calls,
        max_cost_micros=variant.max_cost_micros,
        cursor_strategy=variant.cursor_strategy,
        evidence_goal_codes=variant.evidence_goal_codes,
        stop_condition_codes=variant.stop_condition_codes,
        deduplication_key_version=plan.deduplication_key_version,
    )
    query_hash = f"sha256:{_hash(query_document)}"
    study_body = {
        "schema_version": "showra.growth.exact-study-plan.v1",
        "hypothesis_preparation_ref": hypothesis.preparation_ref,
        "hypothesis_preparation_hash": hypothesis.preparation_hash,
        "query_plan_ref": plan.plan_ref,
        "query_plan_hash": canonical_live_research_agent_hash(plan),
        "query_plan_artifact_ref": request.query_plan_stage.artifact_ref,
        "query_plan_artifact_hash": request.query_plan_stage.artifact_hash,
        "query_plan_application_ref": request.query_plan_stage.application_ref,
        "query_plan_application_hash": request.query_plan_stage.application_hash,
        "query_plan_application_service_version": (
            request.query_plan_stage.application_service_version
        ),
        "query_plan_application_policy_version": (
            request.query_plan_stage.application_policy_version
        ),
        "risk_review_artifact_ref": request.risk_review_stage.artifact_ref,
        "risk_review_hash": canonical_live_research_agent_hash(request.risk_review),
        "risk_review_application_ref": request.risk_review_stage.application_ref,
        "risk_review_application_hash": request.risk_review_stage.application_hash,
        "risk_review_application_service_version": (
            request.risk_review_stage.application_service_version
        ),
        "risk_review_application_policy_version": (
            request.risk_review_stage.application_policy_version
        ),
        "variant_id": variant.variant_id,
        "provider_binding_ref": provider.provider_binding_ref,
        "provider_binding_fingerprint": provider.provider_binding_fingerprint,
        "source_id": provider.source_id,
        "source_policy_hash": provider.source_policy_hash,
        "network_policy_hash": provider.network_policy_hash,
        "regions": variant.regions,
        "initial_query_strategy_hash": query_hash,
        "planned_round_count": 1,
        "budget_limit_micros": variant.max_cost_micros,
        "scheduled_for": request.authority.scheduled_for,
        "execution_mode": "LIVE",
        "execution_profile": "LIVE_SHADOW",
        "legacy_study_write_allowed": False,
    }
    study_hash = _hash(study_body)
    study = LiveResearchExactStudyPlanV1(
        study_plan_ref=f"live-study-plan:{study_hash[:32]}",
        study_plan_hash=study_hash,
        **study_body,
    )
    run_body = {
        "schema_version": "showra.growth.exact-search-run-plan.v1",
        "study_plan_ref": study.study_plan_ref,
        "study_plan_hash": study.study_plan_hash,
        "variant_id": variant.variant_id,
        "round_number": 1,
        "query_document": query_document,
        "query_hash": query_hash,
        "query_strategy_hash": query_hash,
        "query_contract_version": "showra.growth.account-discovery-exact-query.v1",
        "max_pages": variant.max_pages,
        "max_calls": variant.max_calls,
        "max_cost_micros": variant.max_cost_micros,
        "operation_kind": "ACCOUNT_DISCOVERY",
        "legacy_search_run_write_allowed": False,
    }
    run_hash = _hash(run_body)
    run = LiveResearchExactSearchRunPlanV1(
        search_run_plan_ref=f"live-search-run-plan:{run_hash[:32]}",
        search_run_plan_hash=run_hash,
        **run_body,
    )
    return LiveResearchExactSearchVariantPlanV1(
        variant_id=variant.variant_id,
        study_plan=study,
        search_run_plan=run,
    )


def _contract_gaps() -> tuple[LiveResearchExactSearchContractGapV1, ...]:
    return (
        LiveResearchExactSearchContractGapV1(
            target_contract="live-research-product-truth-receipt.v2",
            reason_code="PRODUCT_TRUTH_V1_LACKS_SELECTED_PRODUCT_LINEAGE",
            required_fields=(
                "assessments.catalog_product_ref",
                "assessments.product_snapshot_ref",
                "assessments.product_snapshot_hash",
                "assessments.gate_content_hashes",
            ),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="product-market-hypothesis.v2",
            reason_code="HYPOTHESIS_V1_LACKS_AGENT_APPLICATION_LINEAGE",
            required_fields=(
                "proposal_artifact_ref",
                "proposal_artifact_hash",
                "selection_artifact_ref",
                "selection_artifact_hash",
                "geographic_regions",
                "supporting_evidence_refs",
                "score_receipt_ref",
                "score_receipt_hash",
            ),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="live-shadow-study.v2",
            reason_code="STUDY_V1_LACKS_QUERY_PLAN_VARIANT_LINEAGE",
            required_fields=(
                "team_run_ref",
                "query_plan_artifact_ref",
                "query_plan_artifact_hash",
                "risk_review_artifact_ref",
                "risk_review_artifact_hash",
                "variant_id",
                "provider_binding_fingerprint",
            ),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="search-run.v2",
            reason_code="SEARCH_RUN_V1_CANNOT_PRESERVE_VARIANT_QUERY",
            required_fields=(
                "variant_id",
                "negative_terms",
                "source_types",
                "language",
                "cursor_strategy",
                "evidence_goal_codes",
                "stop_condition_codes",
            ),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="live-exact-search-preparation-cas.v1",
            reason_code="EXACT_SEARCH_MATERIALIZATION_CAS_NOT_IMPLEMENTED",
            required_fields=(
                "hypothesis_write_cas",
                "study_write_cas",
                "search_run_write_cas",
            ),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="search-provider-binding.v2",
            reason_code="PROVIDER_BINDING_LACKS_EXACT_ACCOUNT_SOURCE_TYPES",
            required_fields=("account_discovery_source_types",),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="search-provider-binding.v2",
            reason_code="PROVIDER_BINDING_LACKS_RECEIPT_KEY_DIGEST",
            required_fields=("response_receipt_key_sha256",),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="account-discovery-query-plan.v3",
            reason_code="QUERY_PLAN_V2_LACKS_PUBLICATION_WINDOW",
            required_fields=("published_after", "published_before"),
        ),
        LiveResearchExactSearchContractGapV1(
            target_contract="network-dispatch-runtime.v3",
            reason_code="DASHSCOPE_ACCOUNT_DISCOVERY_NETWORK_RUNTIME_NOT_ADMITTED",
            required_fields=(
                "production_provider_registration",
                "dashscope_provider_descriptor_hash",
                "network_worker_task_queue",
                "network_workload_identity",
                "os_egress_policy_hash",
                "provider_receipt_verifier_keyring",
            ),
        ),
    )


def _receipt(
    request: LiveResearchExactSearchPreparationRequestV1,
    *,
    status: ExactSearchPreparationStatusV1,
    execution_disposition: ExactSearchExecutionDispositionV1,
    hypothesis: LiveResearchHypothesisMaterializationPreparationV1 | None,
    variant_plans: tuple[LiveResearchExactSearchVariantPlanV1, ...],
    gaps: tuple[LiveResearchExactSearchContractGapV1, ...],
    reason_codes: tuple[str, ...],
) -> LiveResearchExactSearchPreparationReceiptV1:
    request_hash = _hash(request)
    base = {
        "schema_version": "showra.growth.exact-search-preparation-receipt.v1",
        "idempotency_key": request.idempotency_key,
        "request_hash": request_hash,
        "preparation_ref": f"exact-search-preparation:{request_hash[:32]}",
        "status": status,
        "execution_disposition": execution_disposition,
        "hypothesis_preparation": hypothesis,
        "variant_plans": variant_plans,
        "contract_gaps": gaps,
        "reason_codes": reason_codes,
        "preparation_frozen": True,
        "durable_preparation_recorded": False,
        "execution_admitted": False,
        "hypothesis_write_count": 0,
        "study_write_count": 0,
        "search_run_write_count": 0,
        "provider_call_count": 0,
        "source_fetch_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    receipt_hash = _hash(base)
    return LiveResearchExactSearchPreparationReceiptV1(
        receipt_hash=receipt_hash,
        **base,
    )


def prepare_live_research_exact_search_v1(
    request: LiveResearchExactSearchPreparationRequestV1,
) -> LiveResearchExactSearchPreparationReceiptV1:
    """Create a deterministic, zero-side-effect preparation receipt."""

    block_codes = _semantic_block_codes(request)
    if block_codes:
        return _receipt(
            request,
            status=ExactSearchPreparationStatusV1.BLOCKED,
            execution_disposition=ExactSearchExecutionDispositionV1.BLOCKED_INPUT,
            hypothesis=None,
            variant_plans=(),
            gaps=(),
            reason_codes=block_codes,
        )
    hypothesis = _hypothesis_preparation(request)
    variants = tuple(
        _variant_plan(request, hypothesis=hypothesis, variant_index=index)
        for index in range(len(request.query_plan.variants))
    )
    return _receipt(
        request,
        status=ExactSearchPreparationStatusV1.PREPARED,
        execution_disposition=ExactSearchExecutionDispositionV1.BLOCKED_CONTRACT_GAP,
        hypothesis=hypothesis,
        variant_plans=variants,
        gaps=_contract_gaps(),
        reason_codes=(
            "EXACT_OPERATION_PREPARATION_FROZEN",
            "EXECUTION_BLOCKED_BY_DECLARED_CONTRACT_GAPS",
        ),
    )


def reconcile_live_research_exact_search_preparation_v1(
    existing: LiveResearchExactSearchPreparationReceiptV1 | None,
    request: LiveResearchExactSearchPreparationRequestV1,
) -> LiveResearchExactSearchPreparationReceiptV1:
    """Pure CAS decision for a future durable Activity adapter.

    Exact replay returns the existing immutable receipt.  Reusing an
    idempotency key with a different request, or observing a different receipt
    for the same request hash, fails closed before any write or Provider call.
    """

    candidate = prepare_live_research_exact_search_v1(request)
    if existing is None:
        return candidate
    if existing.idempotency_key != request.idempotency_key:
        raise LiveResearchExactSearchPreparationConflict(
            "EXACT_SEARCH_PREPARATION_IDEMPOTENCY_KEY_MISMATCH"
        )
    if existing.request_hash != candidate.request_hash:
        raise LiveResearchExactSearchPreparationConflict(
            "EXACT_SEARCH_PREPARATION_IDEMPOTENCY_CONFLICT"
        )
    if existing != candidate:
        raise LiveResearchExactSearchPreparationConflict(
            "EXACT_SEARCH_PREPARATION_RECEIPT_CONFLICT"
        )
    return existing


__all__ = [
    "LiveResearchExactSearchPreparationConflict",
    "prepare_live_research_exact_search_v1",
    "reconcile_live_research_exact_search_preparation_v1",
]
