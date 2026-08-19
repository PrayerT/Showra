from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from market_research.models import (
    BuyerSignalType,
    EvidenceLevel,
    LegalEntityIdentity,
    LegalEntityOperatingStatus,
    LiveProviderQuotaWindow,
    LiveShadowStrategyAction,
    PredicateOutcome,
    QualificationPredicate,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchProviderBinding,
    SourceEvidenceSnapshot,
    search_provider_binding_fingerprint,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchQualificationError,
    MarketResearchScopeError,
    begin_search_attempt_network,
    cancel_search_attempt_without_network,
    commit_search_page_receipt,
    complete_search_run,
    create_live_shadow_study,
    create_search_provider_binding,
    evaluate_shadow_qualification,
    fail_search_attempt,
    load_frozen_search_execution_request,
    record_buyer_signal,
    record_candidate_observation,
    record_live_shadow_strategy_decision,
    record_source_evidence_snapshot,
    reserve_search_attempt,
    resolve_legal_entity,
    start_search_run,
)
from organizations.models import Organization
from providers.contracts import (
    DataAuthorizationBasis,
    ProviderDescriptor,
    ProviderKind,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.contracts import (
    canonical_sha256 as provider_canonical_sha256,
)
from providers.live_search_contracts import (
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveSearchCandidateObservationV1,
    LiveSearchCapabilitiesV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)
from providers.registry import ProviderRegistry, RegistryPurpose
from teams.models import ExecutionMode

pytestmark = pytest.mark.django_db

HASH_A = f"sha256:{'a' * 64}"
HASH_B = f"sha256:{'b' * 64}"
RECEIPT_HMAC_KEY = b"market-research-ledger-test-receipt-key-v1"
RECEIPT_HMAC_DOMAIN = b"showra-live-search-result-v1\0"
RECEIPT_KEY_ID = "test-search-receipt-key"
RECEIPT_KEY_VERSION = "v1"
_RECEIPT_VERIFIERS = {}


def _organization(slug: str) -> Organization:
    return Organization.objects.create(name=slug, slug=slug)


def _binding(
    organization: Organization,
    *,
    supports_fetch: bool = True,
    tamper_snapshot: bool = False,
    binding_version: str = "binding-v1",
):
    now = timezone.now()
    policy = LiveSourcePolicyV1(
        source_id="official-procurement",
        policy_version="policy-v1",
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=True,
        terms_uri="https://example.test/terms",
        terms_content_hash=HASH_A,
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("personal-contact-enrichment",),
        regions=("CN-JS",),
        languages=("zh-CN",),
        retention_days=30,
        max_requests_per_minute=10,
        max_page_size=20,
        max_response_bytes=100_000,
        requires_login=False,
        requires_captcha=False,
        upstream_may_return_personal_data=True,
        persisted_personal_data=False,
        redaction_policy_version="test-redaction-v1",
        allowed_evidence_levels=(
            (
                LiveEvidenceLevel.SEARCH_METADATA_HINT,
                LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
            )
            if supports_fetch
            else (LiveEvidenceLevel.SEARCH_METADATA_HINT,)
        ),
    )
    capabilities = LiveSearchCapabilitiesV1(
        descriptor=ProviderDescriptor(
            provider_id="approved-search",
            provider_version="adapter-v1",
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ProviderExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(policy,),
        supports_fetch=supports_fetch,
        customer_write_operations=False,
        response_receipt_key_id=RECEIPT_KEY_ID,
        response_receipt_key_version=RECEIPT_KEY_VERSION,
    )

    class _Provider:
        def capabilities(self):
            return capabilities

        def search(self, query):  # pragma: no cover - binding-only test double
            raise NotImplementedError

        def verify_search_receipt(self, page):
            expected = (
                "hmac-sha256:"
                + hmac.new(
                    RECEIPT_HMAC_KEY,
                    RECEIPT_HMAC_DOMAIN + page.provider_receipt_payload_hash.encode("ascii"),
                    hashlib.sha256,
                ).hexdigest()
            )
            return hmac.compare_digest(expected, page.provider_receipt_hmac)

        def fetch(self, source):  # pragma: no cover - binding-only test double
            raise NotImplementedError

    registry = ProviderRegistry(
        execution_mode=ProviderExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=HASH_B,
    )
    registry.register_live_search(_Provider())
    snapshot = registry.seal()
    if tamper_snapshot:
        snapshot = snapshot.model_copy(update={"content_hash": HASH_A})
    binding = create_search_provider_binding(
        organization_id=organization.id,
        registry_snapshot=snapshot,
        registration=snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=policy,
        binding_version=binding_version,
        admitted_at=now - timedelta(minutes=10),
        expires_at=now + timedelta(days=30),
    )
    _RECEIPT_VERIFIERS[binding.id] = registry.live_search(capabilities.descriptor.provider_id)
    return binding


def _study(
    organization: Organization,
    *,
    now,
    exact_two_rounds: bool = False,
    controlled_private_page: bool = False,
    controlled_research_budget_micros: int = 0,
):
    from growth_runtime.live_research_official_document_authority import (
        build_live_research_controlled_private_page_scope_v1,
    )
    from portfolio.contracts import (
        CatalogProductSnapshotV1,
        recompute_product_snapshot_content_hash,
    )
    from portfolio.contracts import canonical_sha256 as portfolio_canonical_sha256
    from portfolio.models import (
        CatalogOrganizationLink,
        CatalogPublicationStatus,
        PortfolioReadModel,
        PortfolioSnapshot,
        PortfolioSnapshotItem,
        ProductMarketHypothesis,
        ProductMarketHypothesisStatus,
        ProductPromotionAssessment,
        ProductPromotionGateResult,
        ProductSnapshot,
    )
    from portfolio.readiness import (
        PromotionReadinessStatus,
        ReadinessContext,
        ReadinessRuleBundle,
        evaluate_full_readiness,
    )
    from team_runtime.models import (
        ExecutionProfile,
        RuntimeObservedState,
        TeamRun,
        TeamRuntimeBinding,
        TeamRunTriggerType,
    )
    from teams.models import CompanyGrowthTeam, GrowthMandate, MandateStatus, TeamStatus

    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="live-shadow-roster-v1",
        last_event_cursor="",
        pause_reason="",
        degraded_reason="",
    )
    official_cycle = {
        "enabled": True,
        "research_lane": "CNINFO_OFFICIAL_DISCLOSURE_ONLY",
        "max_rounds": 3,
        "max_search_calls_total": 3,
        "monetary_cost_limit_micros": 0,
        "qualification_grant_limit": 0,
        "provider_send_limit": 0,
        "customer_side_effect_limit": 0,
        "external_write_limit": 0,
    }
    portfolio_scope: dict[str, object]
    if controlled_private_page:
        portfolio_scope = build_live_research_controlled_private_page_scope_v1(
            allowed_regions=("CN-JS",),
            allowed_account_types=("电动工具整机厂",),
            monetary_cost_limit_micros=controlled_research_budget_micros,
        )
        official_cycle = dict(portfolio_scope["official_research_cycle"])
    else:
        portfolio_scope = {"official_research_cycle": official_cycle} if exact_two_rounds else {}
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        allowed_regions=["CN-JS"],
        allowed_account_types=["电动工具整机厂"],
        allowed_channels=([] if controlled_private_page else ["CORPORATE_EMAIL"]),
        portfolio_scope=portfolio_scope,
        total_budget=("0.00" if controlled_private_page else "20.00"),
        budget_period="STUDY",
        daily_delivery_limit=(0 if controlled_private_page else 100),
        max_followups=(0 if controlled_private_page else 2),
        allowed_claim_policy=({"approved_claims_only": True} if controlled_private_page else {}),
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=(0 if controlled_private_page else 1),
        max_active_programs=(0 if controlled_private_page else 1),
        experiment_budget_cap=("0.00" if controlled_private_page else "20.00"),
        program_budget_cap=("0.00" if controlled_private_page else "20.00"),
        status=MandateStatus.ACTIVE,
        effective_from=now - timedelta(days=1),
        expires_at=now + timedelta(days=10),
        activated_at=now - timedelta(days=1),
    )
    runtime = TeamRuntimeBinding.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        team=team,
        activation_epoch=1,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-live-shadow-test",
        task_queue="showra-growth-live-shadow-test",
        workflow_id=f"live-shadow-{organization.slug}",
        latest_workflow_run_id="",
        generation=1,
        observed_state=RuntimeObservedState.RUNNING,
    )
    if controlled_private_page:
        # Mirror the production LIVE start ordering: the binding becomes the
        # team's active runtime before any Study freezes that lineage.
        team.active_runtime_binding = runtime
        team.save(update_fields=["active_runtime_binding", "updated_at"])
    team_run = TeamRun.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        team=team,
        runtime_binding=runtime,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=mandate,
        mandate_version=mandate.version,
        input_cursor="",
        outcome="",
        child_workflow_id=f"live-shadow-snapshot-{organization.slug}",
        child_workflow_run_id="",
        error_code="",
        deadline_at=now + timedelta(hours=1),
    )
    catalog_link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
    )
    catalog_product_id = uuid4()
    catalog_snapshot_id = uuid4()
    evidence_id = str(uuid4())
    catalog_document = {
        "contract_version": "1.0",
        "catalog_organization_id": str(catalog_link.catalog_organization_id),
        "catalog_product_id": str(catalog_product_id),
        "snapshot_id": str(catalog_snapshot_id),
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "烧结传动件",
        "facts": [
            {
                "key": "density",
                "value": 6.8,
                "unit": "g/cm³",
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [evidence_id],
            }
        ],
        "approved_claims": [
            {
                "claim_id": "claim-density-v1",
                "key": "density",
                "text": "密度为 6.8 g/cm³。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [
            {
                "key": "application_scenario",
                "value": "无刷电钻传动",
                "unit": None,
                "epistemic_type": "SUPPORTED_INFERENCE",
                "evidence_ids": [evidence_id],
            }
        ],
        "technical_constraints": [
            {
                "key": "final_fit_confirmation",
                "value": "REQUIRED",
                "unit": None,
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [evidence_id],
            }
        ],
        "commercial_constraints": {
            "constraints_known": True,
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
        },
        "capacity_snapshot": {
            "status": "AVAILABLE",
            "quantity": 5000,
            "unit": "pieces",
            "period": "MONTH",
            "source_ref": f"evidence:{evidence_id}",
            "as_of": (now - timedelta(days=1)).isoformat(),
            "valid_until": (now + timedelta(days=30)).isoformat(),
        },
        "certification_snapshot": {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
        },
        "asset_summary": {
            "public_qa_passed_image_count": 2,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH_A}],
        "content_hash": HASH_A,
        "created_at": now.isoformat(),
    }
    catalog_document["content_hash"] = recompute_product_snapshot_content_hash(catalog_document)
    product_content_hash = catalog_document["content_hash"]
    claim_summary = {"approved_claim_count": 1}
    commercial_summary = {"constraints_known": True}
    asset_summary = catalog_document["asset_summary"]
    read_model = PortfolioReadModel.objects.create(
        organization=organization,
        catalog_organization_link=catalog_link,
        catalog_product_id=catalog_product_id,
        catalog_snapshot_id=catalog_snapshot_id,
        catalog_snapshot_version=1,
        sequence=1,
        product_name="粉末冶金齿轮",
        model_number="PM-G-001",
        category="烧结传动件",
        publication_status=CatalogPublicationStatus.PUBLISHED,
        claim_summary=claim_summary,
        commercial_summary=commercial_summary,
        capacity_status="AVAILABLE",
        asset_summary=asset_summary,
        content_hash=product_content_hash,
        catalog_updated_at=now,
    )
    portfolio = PortfolioSnapshot.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        team_run=team_run,
        catalog_organization_link=catalog_link,
        catalog_cursor="live-shadow-test-cursor",
        product_index=[{"catalog_product_id": str(catalog_product_id)}],
        indexed_product_count=1,
        content_hash=HASH_A,
        source_versions={"catalog_contract": "v1"},
    )
    item = PortfolioSnapshotItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        portfolio_snapshot=portfolio,
        source_read_model=read_model,
        ordinal=1,
        catalog_product_id=catalog_product_id,
        catalog_snapshot_id=catalog_snapshot_id,
        catalog_snapshot_version=1,
        sequence=1,
        product_name="粉末冶金齿轮",
        model_number="PM-G-001",
        category="烧结传动件",
        publication_status=CatalogPublicationStatus.PUBLISHED,
        claim_summary=claim_summary,
        commercial_summary=commercial_summary,
        capacity_status="AVAILABLE",
        asset_summary=asset_summary,
        index_content_hash=product_content_hash,
    )
    product = ProductSnapshot.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        portfolio_snapshot=portfolio,
        portfolio_snapshot_item=item,
        catalog_product_id=catalog_product_id,
        catalog_snapshot_id=catalog_snapshot_id,
        catalog_snapshot_version=1,
        sequence=1,
        contract_version="1.0",
        publication_status=CatalogPublicationStatus.PUBLISHED,
        product_name="粉末冶金齿轮",
        model_number="PM-G-001",
        category="烧结传动件",
        facts=catalog_document["facts"],
        approved_claims=catalog_document["approved_claims"],
        applications=catalog_document["applications"],
        technical_constraints=catalog_document["technical_constraints"],
        commercial_constraints=catalog_document["commercial_constraints"],
        capacity_snapshot=catalog_document["capacity_snapshot"],
        certification_snapshot=catalog_document["certification_snapshot"],
        asset_summary=catalog_document["asset_summary"],
        cta_capabilities=catalog_document["cta_capabilities"],
        evidence_refs=catalog_document["evidence_refs"],
        catalog_source_document=catalog_document,
        catalog_content_hash=product_content_hash,
        content_hash=product_content_hash,
        catalog_created_at=now,
    )
    readiness = evaluate_full_readiness(
        CatalogProductSnapshotV1.model_validate(catalog_document),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
        ),
    )
    assert readiness.status == PromotionReadinessStatus.READY
    gate_results = []
    for ordinal, gate in enumerate(readiness.gates, start=1):
        gate_document = {
            "assessment_version": 1,
            "gate_code": gate.gate_code,
            "ordinal": ordinal,
            "outcome": gate.outcome.value,
            "product_snapshot_ref": str(product.id),
            "reason_codes": list(gate.reason_codes),
            "rule_bundle_version": ReadinessRuleBundle.STRICT_V2.value,
        }
        gate_results.append(
            ProductPromotionGateResult.objects.create(
                organization=organization,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=runtime.correlation_id,
                team_run=team_run,
                mandate=mandate,
                mandate_version=mandate.version,
                portfolio_snapshot=portfolio,
                catalog_product_id=catalog_product_id,
                catalog_snapshot_id=catalog_snapshot_id,
                catalog_snapshot_version=1,
                index_content_hash=product_content_hash,
                product_snapshot=product,
                assessment_version=1,
                ordinal=ordinal,
                stage=readiness.stage.value,
                gate_code=gate.gate_code,
                outcome=gate.outcome.value,
                reason_codes=list(gate.reason_codes),
                evidence_refs=catalog_document["evidence_refs"],
                source_artifact_ids=[],
                rule_bundle_version=ReadinessRuleBundle.STRICT_V2.value,
                content_hash=portfolio_canonical_sha256(gate_document),
            )
        )
    assessment_document = {
        "gate_hashes": [gate.content_hash for gate in gate_results],
        "product_snapshot_ref": str(product.id),
        "rule_bundle_version": ReadinessRuleBundle.STRICT_V2.value,
        "status": readiness.status.value,
    }
    assessment = ProductPromotionAssessment.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        team_run=team_run,
        mandate=mandate,
        mandate_version=mandate.version,
        portfolio_snapshot=portfolio,
        catalog_product_id=catalog_product_id,
        catalog_snapshot_id=catalog_snapshot_id,
        catalog_snapshot_version=1,
        index_content_hash=product_content_hash,
        product_snapshot=product,
        assessment_version=1,
        gate_result_ids=[str(gate.id) for gate in gate_results],
        status=readiness.status.value,
        reason_codes=[],
        evidence_refs=catalog_document["evidence_refs"],
        source_artifact_ids=[],
        rule_bundle_version=ReadinessRuleBundle.STRICT_V2.value,
        content_hash=portfolio_canonical_sha256(assessment_document),
    )
    hypothesis_gates = [
        {"gate_code": "PRODUCT_READINESS", "outcome": "PASS", "reason_codes": []},
        {"gate_code": "DIRECT_ACCOUNT_CHAIN", "outcome": "PASS", "reason_codes": []},
        {"gate_code": "MANDATE_SCOPE", "outcome": "PASS", "reason_codes": []},
    ]
    hypothesis_document = {
        "application_scenario": "无刷电钻传动",
        "assessment_ref": str(assessment.id),
        "geographic_region": "CN-JS",
        "product_market_gates": hypothesis_gates,
        "product_snapshot_ref": str(product.id),
        "target_account_type": "电动工具整机厂",
    }
    hypothesis = ProductMarketHypothesis.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=runtime.correlation_id,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        portfolio_snapshot=portfolio,
        product_snapshot=product,
        product_promotion_assessment=assessment,
        application_scenario="无刷电钻传动",
        downstream_industry="电动工具",
        target_account_type="电动工具整机厂",
        geographic_region="CN-JS",
        preferred_channel=("NO_OUTBOUND_CHANNEL" if controlled_private_page else "CORPORATE_EMAIL"),
        value_proposition="DFM 与量产评估",
        conversion_action="DRAWING_UPLOAD",
        supporting_evidence=catalog_document["evidence_refs"],
        assumptions=[],
        unknowns=[],
        risks=[],
        product_market_gates=hypothesis_gates,
        product_market_score="85.000",
        score_version="live-shadow-test-score-v1",
        selection_rationale={
            "decision_authority": "DETERMINISTIC_TEST_FIXTURE",
            "reason_codes": ["TOP_ELIGIBLE_DETERMINISTIC_RANKING"],
        },
        confidence="0.9000",
        status=ProductMarketHypothesisStatus.SELECTED,
        version=1,
        stale_reason_codes=[],
        source_artifact_ids=[],
        content_hash=portfolio_canonical_sha256(hypothesis_document),
    )
    binding = SearchProviderBinding.objects.get(organization=organization)
    scheduled_for = now
    scheduled_rounds = (
        (scheduled_for, scheduled_for + timedelta(microseconds=1))
        if exact_two_rounds
        else (
            scheduled_for,
            now + timedelta(days=1),
            now + timedelta(days=2),
        )
    )
    multiround_authority_document: dict[str, object] = {}
    multiround_authority_hash = ""
    if exact_two_rounds:
        cycle_hash = provider_canonical_sha256(official_cycle).removeprefix("sha256:")
        scheduled_round_strings = [
            value.isoformat().replace("+00:00", "Z") for value in scheduled_rounds
        ]
        multiround_authority_document = {
            "schema_version": "showra.growth.live-research-study-schedule-extension.v2",
            "authority_ref": f"test-study-schedule-extension:{organization.id}",
            "base_exact_preparation_ref": f"test-exact-preparation:{organization.id}",
            "base_exact_preparation_receipt_hash": HASH_A,
            "base_exact_preparation_request_hash": HASH_A,
            "base_study_plan_ref": f"test-study-plan:{organization.id}",
            "base_study_plan_hash": HASH_A,
            "mandate_ref": f"growth-mandate:{mandate.id}:v{mandate.version}",
            "mandate_version": mandate.version,
            "mandate_content_hash": HASH_A,
            "official_research_cycle_authority_ref": (
                f"growth-mandate:{mandate.id}:v{mandate.version}:official-research-cycle"
            ),
            "official_research_cycle_authority_hash": cycle_hash,
            "official_research_cycle_authority_document": official_cycle,
            "query_plan_ref": f"test-query-plan:{organization.id}",
            "query_plan_hash": HASH_A,
            "query_plan_artifact_ref": f"test-query-artifact:{organization.id}",
            "query_plan_artifact_hash": HASH_A,
            "query_plan_application_ref": f"test-query-application:{organization.id}",
            "query_plan_application_hash": HASH_A,
            "query_plan_application_service_version": "test-v1",
            "query_plan_application_policy_version": "test-v1",
            "risk_review_artifact_ref": f"test-risk-artifact:{organization.id}",
            "risk_review_hash": HASH_A,
            "risk_review_application_ref": f"test-risk-application:{organization.id}",
            "risk_review_application_hash": HASH_A,
            "risk_review_application_service_version": "test-v1",
            "risk_review_application_policy_version": "test-v1",
            "product_snapshot_ref": f"growth-product-snapshot:{product.id}",
            "product_snapshot_hash": product.content_hash.removeprefix("sha256:"),
            "provider_binding_ref": f"search-provider-binding:{binding.id}",
            "provider_binding_fingerprint": search_provider_binding_fingerprint(binding),
            "source_policy_hash": binding.source_policy_hash,
            "network_policy_hash": binding.network_policy_hash,
            "geographic_regions": ["CN-JS"],
            "planned_round_count": 2,
            "scheduled_rounds": scheduled_round_strings,
            "followup_round_count": 1,
            "followup_operation_kind": "RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH",
            "followup_query_authority": "DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION",
            "followup_region_policy": "SAME_FROZEN_STUDY_REGION",
            "followup_product_policy": "SAME_FROZEN_PRODUCT_TERMS",
            "followup_provider_policy": "SAME_FROZEN_OFFICIAL_PROVIDER",
            "max_followup_pages": 1,
            "budget_limit_micros": 0,
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        multiround_authority_hash = provider_canonical_sha256(multiround_authority_document)
    study = create_live_shadow_study(
        organization_id=organization.id,
        study_key=f"{organization.slug}-study",
        product_snapshot_id=product.id,
        product_promotion_assessment_id=assessment.id,
        product_market_hypothesis_id=hypothesis.id,
        provider_binding_id=binding.id,
        mandate_id=mandate.id,
        runtime_binding_id=runtime.id,
        planned_round_count=(2 if exact_two_rounds else 3),
        schedule_document={
            "rounds": [
                {
                    "round_number": ordinal,
                    "scheduled_for": value.isoformat(),
                }
                for ordinal, value in enumerate(scheduled_rounds, start=1)
            ]
        },
        multiround_authority_document=multiround_authority_document,
        multiround_authority_hash=multiround_authority_hash,
        initial_query_strategy_hash=HASH_A,
        budget_limit_micros=(
            controlled_research_budget_micros
            if controlled_private_page
            else (0 if exact_two_rounds else 10_000_000)
        ),
        admitted_at=now,
        expires_at=now + timedelta(days=3),
    )
    return study, scheduled_for


def test_controlled_private_page_study_uses_separate_research_budget() -> None:
    organization = _organization("controlled-private-page-research-budget")
    _binding(organization)
    now = timezone.now()

    study, _scheduled_for = _study(
        organization,
        now=now,
        controlled_private_page=True,
        controlled_research_budget_micros=2_000_000,
    )

    assert study.budget_limit_micros == 2_000_000
    assert study.mandate.total_budget == 0
    assert study.mandate.allowed_channels == []
    assert study.mandate.daily_delivery_limit == 0


def _query(study, *, source_id: str, now, cursor=None):
    return {
        "contract_version": "live-search-contract-v1",
        "query_id": f"query-{study.organization.slug}",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "source_ids": [source_id],
        "geographic_regions": ["CN-JS"],
        "product_snapshot_ref": str(study.product_snapshot_id),
        "product_terms": ["粉末冶金齿轮"],
        "application_terms": ["无刷电钻传动"],
        "target_account_type_hypothesis": "电动工具整机厂",
        "published_after": (now - timedelta(days=30)).isoformat(),
        "published_before": now.isoformat(),
        "page_size": 20,
        "cursor": cursor,
    }


def _start_search(*, organization, binding, study, scheduled_for, now, source_id=None):
    return start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query_document=_query(
            study,
            source_id=source_id or binding.source_id,
            now=now,
        ),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
    )


def _signed_result_page_document(*, attempt, observations, captured_at, next_cursor):
    run = attempt.search_run
    result_set_projection = {
        "contract_version": "live-search-contract-v1",
        "query_id": run.query_document["query_id"],
        "provider_id": run.provider_id,
        "execution_mode": "LIVE",
        "scenario_id": None,
        "observations": [item.model_dump(mode="json") for item in observations],
        "next_cursor": next_cursor,
        "raw_hit_count": len(observations),
        "accepted_hit_count": len(observations),
        "rejected_hit_count": 0,
        "rejection_reason_counts": [],
        "provider_response_hash": HASH_A,
    }
    page_payload = {
        **result_set_projection,
        "search_attempt_ref": str(attempt.id),
        "provider_binding_ref": str(run.provider_binding_id),
        "request_nonce": attempt.request_nonce,
        "provider_capabilities_hash": run.provider_binding.capability_hash,
        "query_hash": run.query_hash,
        "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
        "response_receipt_key_id": run.provider_binding.response_receipt_key_id,
        "response_receipt_key_version": run.provider_binding.response_receipt_key_version,
        "result_set_hash": provider_canonical_sha256(result_set_projection),
    }
    receipt_payload_hash = provider_canonical_sha256(page_payload)
    return {
        **page_payload,
        "provider_receipt_payload_hash": receipt_payload_hash,
        "provider_receipt_hmac": "hmac-sha256:"
        + hmac.new(
            RECEIPT_HMAC_KEY,
            RECEIPT_HMAC_DOMAIN + receipt_payload_hash.encode("ascii"),
            hashlib.sha256,
        ).hexdigest(),
    }


def _resign_provider_receipt(document):
    payload = {
        key: value
        for key, value in document.items()
        if key not in {"provider_receipt_payload_hash", "provider_receipt_hmac"}
    }
    payload_hash = provider_canonical_sha256(payload)
    document["provider_receipt_payload_hash"] = payload_hash
    document["provider_receipt_hmac"] = (
        "hmac-sha256:"
        + hmac.new(
            RECEIPT_HMAC_KEY,
            RECEIPT_HMAC_DOMAIN + payload_hash.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
    )
    return document


def _commit_page(
    *,
    run,
    now,
    observations,
    page_ordinal=1,
    reserved_cost_micros: int = 100,
    actual_cost_micros: int = 80,
):
    run.refresh_from_db()
    window_start = now.replace(second=0, microsecond=0)
    attempt = reserve_search_attempt(
        organization_id=run.organization_id,
        search_run_id=run.id,
        reservation_key=f"{run.run_key}:page:{page_ordinal}:attempt:1",
        page_ordinal=page_ordinal,
        attempt_ordinal=1,
        request_cursor=None if page_ordinal == 1 else run.output_cursor,
        reserved_cost_micros=reserved_cost_micros,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=10,
        quota_cost_limit_micros=1_000_000,
        reserved_at=now,
    )
    begin_search_attempt_network(
        organization_id=run.organization_id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )
    result_page = LiveSearchResultPageV1.model_validate_json(
        json.dumps(
            _signed_result_page_document(
                attempt=attempt,
                observations=observations,
                captured_at=now,
                next_cursor="cursor-2" if page_ordinal == 1 else None,
            ),
            ensure_ascii=False,
        )
    )
    return commit_search_page_receipt(
        organization_id=run.organization_id,
        search_attempt_id=attempt.id,
        result_page=result_page,
        receipt_verifier=_RECEIPT_VERIFIERS[run.provider_binding_id],
        actual_cost_micros=actual_cost_micros,
    )


def _reserve_attempt(
    *,
    run,
    now,
    reservation_key: str,
    page_ordinal: int = 1,
    attempt_ordinal: int = 1,
    request_limit: int = 10,
    reserved_cost_micros: int = 100,
):
    run.refresh_from_db()
    window_start = now.replace(second=0, microsecond=0)
    return reserve_search_attempt(
        organization_id=run.organization_id,
        search_run_id=run.id,
        reservation_key=reservation_key,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=run.initial_cursor if page_ordinal == 1 else run.output_cursor,
        reserved_cost_micros=reserved_cost_micros,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=request_limit,
        quota_cost_limit_micros=1_000_000,
        reserved_at=now,
    )


def _source_ref(*, suffix: str, now, published_at=None) -> LiveSearchSourceRefV1:
    return LiveSearchSourceRefV1(
        source_ref=f"source-ref-{suffix}",
        source_id="official-procurement",
        document_id=f"document-{suffix}",
        source_uri="https://example.test",
        source_locator_receipt=f"hmac-sha256:{hashlib.sha256(suffix.encode()).hexdigest()}",
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        terms_content_hash=HASH_A,
        published_at=published_at or now - timedelta(days=1),
        expires_at=None,
        captured_at=now,
        search_metadata_hash=HASH_B,
    )


def _source_document(
    source_ref: LiveSearchSourceRefV1,
    *,
    evidence_level: LiveEvidenceLevel,
    content: str,
) -> LiveSourceDocumentV1:
    sanitized_hash = f"sha256:{hashlib.sha256(content.encode()).hexdigest()}"
    return LiveSourceDocumentV1(
        source_ref=source_ref.source_ref,
        source_id=source_ref.source_id,
        document_id=source_ref.document_id,
        source_uri=source_ref.source_uri,
        evidence_level=evidence_level,
        media_type="text/plain",
        sanitized_content=content,
        source_content_hash=HASH_A,
        sanitized_content_hash=sanitized_hash,
        published_at=source_ref.published_at,
        expires_at=source_ref.expires_at,
        captured_at=source_ref.captured_at,
        authorization_basis=source_ref.authorization_basis,
        access_method=source_ref.access_method,
        terms_content_hash=source_ref.terms_content_hash,
        persisted_personal_data=False,
        redaction_policy_version="test-redaction-v1",
        removed_contact_count=0,
        simulation=False,
    )


def _candidate_dto(
    *,
    candidate_ref: str,
    source_refs,
    published_at,
    legal_name: str = "苏州示例电动工具有限公司",
    registration_identifier: str | None = "91310000677833266F",
    official_domain: None = None,
    notice_identifier: str = "notice-1",
    buyer_signal_type: str = "PUBLIC_RFQ",
) -> LiveSearchCandidateObservationV1:
    return LiveSearchCandidateObservationV1(
        candidate_ref=candidate_ref,
        source_id="official-procurement",
        legal_name_hint=legal_name,
        jurisdiction_hint="CN-JS",
        registration_identifier_hint=registration_identifier,
        official_domain_hint=official_domain,
        notice_identifier=notice_identifier,
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint=LiveBuyerSignalType(buyer_signal_type),
        published_at=published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=source_refs,
        simulation=False,
    )


def _search_graph(slug: str, *, published_at=None):
    organization = _organization(slug)
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    notice_ref = _source_ref(
        suffix="1",
        now=now,
        published_at=published_at,
    )
    registry_ref = _source_ref(suffix="registry-1", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-1",
        source_refs=(notice_ref, registry_ref),
        published_at=notice_ref.published_at,
    )
    page = _commit_page(run=run, now=now, observations=(observation,))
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
        buyer_signal_type_hint=BuyerSignalType.PUBLIC_RFQ,
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref, registry_ref),
    )
    evidence = record_source_evidence_snapshot(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_document=_source_document(
            notice_ref,
            evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
            content="采购粉末冶金齿轮，公告编号 notice-1",
        ),
    )
    registry_evidence = record_source_evidence_snapshot(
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
        verification_evidence_id=registry_evidence.id,
        legal_name="苏州示例电动工具有限公司",
        jurisdiction="CN-JS",
        registration_identifier="91310000677833266F",
        official_domain="https://example-tools.test/",
        operating_status=LegalEntityOperatingStatus.ACTIVE,
        verified_at=now,
        aliases=(("TRADE_NAME", "示例工具"),),
    )
    return organization, run, candidate, evidence, entity, now


def _all_pass() -> dict[str, str]:
    return {code: PredicateOutcome.PASS for code in QualificationPredicate.values}


def _evidence_map(evidence_id) -> dict[str, tuple]:
    evidence = SourceEvidenceSnapshot.objects.get(id=evidence_id)
    registry_evidence = SourceEvidenceSnapshot.objects.get(
        candidate_observation=evidence.candidate_observation,
        evidence_level=EvidenceLevel.OFFICIAL_REGISTRY_RECORD,
    )
    legal_predicates = {
        QualificationPredicate.LEGAL_ENTITY_STATUS,
        QualificationPredicate.REGISTRATION_IDENTITY,
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP,
    }
    return {
        code: (registry_evidence.id if code in legal_predicates else evidence.id,)
        for code in QualificationPredicate.values
    }


def test_ledger_is_live_only_and_cross_organization_access_fails_closed() -> None:
    first = _organization("shadow-scope-first")
    second = _organization("shadow-scope-second")
    binding = _binding(first)
    now = timezone.now()
    study, scheduled_for = _study(first, now=now)
    query = _query(study, source_id=binding.source_id, now=now)

    with pytest.raises(MarketResearchScopeError):
        start_search_run(
            organization_id=second.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key="cross-org-run",
            round_number=1,
            scheduled_for=scheduled_for,
            query_strategy_hash=HASH_A,
            query_document=query,
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=timezone.now(),
        )

    binding.execution_mode = ExecutionMode.DRY_RUN
    binding.simulation = True
    with pytest.raises(ValidationError):
        binding.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        type(binding).objects.filter(id=binding.id).update(
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
        )


def test_source_policy_and_restricted_contact_data_fail_closed() -> None:
    organization = _organization("shadow-policy-fail-closed")
    with pytest.raises(TypeError):
        create_search_provider_binding(
            organization_id=organization.id,
            provider_id="bad-search",
        )

    organization, run, candidate, _, _, now = _search_graph("shadow-contact-rejection")
    source_ref = LiveSearchSourceRefV1.model_validate_json(
        json.dumps(candidate.source_ref_documents[0])
    )
    contact_document = _source_document(
        source_ref,
        evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        content="不同的合规正文",
    ).model_dump(mode="json")
    contact_document["sanitized_content"] = "联系人 buyer@example.test"
    contact_document["sanitized_content_hash"] = (
        f"sha256:{hashlib.sha256(contact_document['sanitized_content'].encode()).hexdigest()}"
    )
    with pytest.raises(MarketResearchConflict, match="INVALID_LIVE_SOURCE_DOCUMENT"):
        record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=contact_document,
        )

    bypass_content = "联系人：张三；电话 010-12345678"
    bypass_document = _source_document(
        source_ref,
        evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        content="合规正文",
    )
    bypass_document = LiveSourceDocumentV1.model_construct(
        **{
            **bypass_document.model_dump(mode="python"),
            "sanitized_content": bypass_content,
            "sanitized_content_hash": (
                f"sha256:{hashlib.sha256(bypass_content.encode()).hexdigest()}"
            ),
        }
    )
    with pytest.raises(MarketResearchConflict, match="INVALID_LIVE_SOURCE_DOCUMENT"):
        record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=bypass_document,
        )

    cross_source_document = _source_document(
        source_ref,
        evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        content="不同来源的内容不得串账",
    ).model_dump(mode="json")
    cross_source_document["source_id"] = "different-source"
    with pytest.raises(
        MarketResearchScopeError,
        match="SOURCE_DOCUMENT_FROZEN_LINEAGE_MISMATCH",
    ):
        record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=cross_source_document,
        )


def test_search_run_source_and_page_ordinal_are_frozen_and_contiguous() -> None:
    organization = _organization("shadow-search-lineage")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    with pytest.raises(MarketResearchConflict, match="QUERY_SOURCE_BINDING_MISMATCH"):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key="wrong-source-run",
            round_number=1,
            scheduled_for=scheduled_for,
            query_strategy_hash=HASH_A,
            query_document=_query(study, source_id="different-source", now=now),
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=now,
        )

    _, run, _, _, _, now = _search_graph("shadow-page-gap")
    window_start = now.replace(second=0, microsecond=0)
    with pytest.raises(MarketResearchConflict, match="SEARCH_ATTEMPT_PAGE_ORDINAL_GAP"):
        reserve_search_attempt(
            organization_id=run.organization_id,
            search_run_id=run.id,
            reservation_key="invalid-page-gap",
            page_ordinal=3,
            attempt_ordinal=1,
            request_cursor="cursor-2",
            reserved_cost_micros=100,
            quota_window_start=window_start,
            quota_window_end=window_start + timedelta(minutes=1),
            quota_request_limit=10,
            quota_cost_limit_micros=1_000_000,
            reserved_at=now,
        )


def test_study_freezes_one_provider_and_exact_research_scope() -> None:
    organization = _organization("shadow-frozen-research-scope")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    alternate_binding = _binding(organization, binding_version="binding-v2")
    query = _query(study, source_id=binding.source_id, now=now)

    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_PROVIDER_BINDING_NOT_FROZEN_BY_STUDY",
    ):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=alternate_binding.id,
            run_key="alternate-provider-run",
            round_number=1,
            scheduled_for=scheduled_for,
            query_strategy_hash=HASH_A,
            query_document=query,
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=now,
        )

    for run_key, field_name, value, error_code in (
        (
            "expanded-region-run",
            "geographic_regions",
            ["CN-ZJ"],
            "QUERY_REGION_OUTSIDE_RESEARCH_SCOPE",
        ),
        (
            "rewritten-application-run",
            "application_terms",
            ["电动工具传动"],
            "QUERY_APPLICATION_OUTSIDE_RESEARCH_SCOPE",
        ),
    ):
        changed_query = {**query, field_name: value}
        with pytest.raises(MarketResearchConflict, match=error_code):
            start_search_run(
                organization_id=organization.id,
                study_id=study.id,
                provider_binding_id=binding.id,
                run_key=run_key,
                round_number=1,
                scheduled_for=scheduled_for,
                query_strategy_hash=HASH_A,
                query_document=changed_query,
                query_contract_version="live-search-contract-v1",
                initial_cursor=None,
                started_at=now,
            )

    prohibited_policy = {
        **binding.source_policy_document,
        "prohibited_purposes": [
            *binding.source_policy_document["prohibited_purposes"],
            "buyer-evidence-research",
        ],
    }
    if connection.vendor == "postgresql":
        with pytest.raises(IntegrityError), transaction.atomic():
            SearchProviderBinding.objects.filter(id=binding.id).update(
                source_policy_document=prohibited_policy
            )
        return
    SearchProviderBinding.objects.filter(id=binding.id).update(
        source_policy_document=prohibited_policy
    )
    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SHADOW_RESEARCH_PURPOSE_NOT_ADMITTED",
    ):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key="prohibited-purpose-run",
            round_number=1,
            scheduled_for=scheduled_for,
            query_strategy_hash=HASH_A,
            query_document=query,
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=now,
        )


def test_stale_hypothesis_is_rechecked_before_attempt_reservation() -> None:
    organization = _organization("shadow-stale-before-reserve")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    type(study.product_market_hypothesis).objects.filter(
        id=study.product_market_hypothesis_id
    ).update(stale_reason_codes=["PRODUCT_FACTS_CHANGED"])

    with pytest.raises(MarketResearchConflict, match="LIVE_SHADOW_HYPOTHESIS_LINEAGE_DRIFTED"):
        _reserve_attempt(run=run, now=now, reservation_key="stale-hypothesis-reservation")


def test_search_run_replay_requires_every_immutable_input_to_match() -> None:
    organization = _organization("shadow-search-run-exact-replay")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )

    exact_replay = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    assert exact_replay.id == run.id

    with pytest.raises(MarketResearchConflict, match="SEARCH_RUN_KEY_CONFLICT"):
        _start_search(
            organization=organization,
            binding=binding,
            study=study,
            scheduled_for=scheduled_for,
            now=now + timedelta(seconds=1),
        )


def test_provider_drift_is_rechecked_before_network_attempt() -> None:
    organization = _organization("shadow-provider-drift-before-network")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    attempt = _reserve_attempt(run=run, now=now, reservation_key="provider-drift-attempt")
    tampered_hash = HASH_A if binding.capability_hash != HASH_A else HASH_B
    if connection.vendor == "postgresql":
        with pytest.raises(IntegrityError), transaction.atomic():
            SearchProviderBinding.objects.filter(id=binding.id).update(
                capability_hash=tampered_hash
            )
        return
    SearchProviderBinding.objects.filter(id=binding.id).update(capability_hash=tampered_hash)

    with pytest.raises(MarketResearchConflict, match="LIVE_SHADOW_PROVIDER_BINDING_DRIFTED"):
        begin_search_attempt_network(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            network_started_at=now,
        )


def test_legacy_study_cannot_start_a_new_search_run() -> None:
    from market_research.models import LiveShadowLineageState, LiveShadowStudy

    organization = _organization("shadow-legacy-study-blocked")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    if connection.vendor == "postgresql":
        with pytest.raises(IntegrityError), transaction.atomic():
            LiveShadowStudy.objects.filter(id=study.id).update(
                lineage_state=LiveShadowLineageState.LEGACY_BLOCKED
            )
        return
    LiveShadowStudy.objects.filter(id=study.id).update(
        lineage_state=LiveShadowLineageState.LEGACY_BLOCKED
    )

    with pytest.raises(MarketResearchConflict, match="LIVE_SHADOW_STUDY_LINEAGE_NOT_BOUND"):
        _start_search(
            organization=organization,
            binding=binding,
            study=study,
            scheduled_for=scheduled_for,
            now=now,
        )


def test_registration_domain_and_verified_alias_deduplicate_legal_entities() -> None:
    organization, run, _, evidence, entity, now = _search_graph("shadow-dedupe")
    second_ref = _source_ref(suffix="2", now=now)
    second_observation = _candidate_dto(
        candidate_ref="candidate-2",
        source_refs=(second_ref,),
        published_at=second_ref.published_at,
        legal_name="苏州示例工具公司",
        registration_identifier="91310000677833266F",
        notice_identifier="notice-2",
        buyer_signal_type="SUPPLIER_RECRUITMENT",
    )
    page = _commit_page(
        run=run,
        now=now,
        observations=(second_observation,),
        page_ordinal=2,
    )
    second = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-2",
        source_id="official-procurement",
        legal_name_hint="苏州示例工具公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint=None,
        notice_identifier="notice-2",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint=BuyerSignalType.SUPPLIER_RECRUITMENT,
        published_at=second_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(second_ref,),
    )
    second_evidence = record_source_evidence_snapshot(
        organization_id=organization.id,
        candidate_observation_id=second.id,
        source_document=_source_document(
            second_ref,
            evidence_level=LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
            content="粉末冶金零件供应商准入，公告编号 notice-2",
        ),
    )
    resolved = resolve_legal_entity(
        organization_id=organization.id,
        candidate_observation_id=second.id,
        verification_evidence_id=second_evidence.id,
        legal_name="苏州示例电动工具有限公司",
        jurisdiction="cn-js",
        registration_identifier="91310000677833266f",
        official_domain="example-tools.test",
        operating_status=LegalEntityOperatingStatus.ACTIVE,
        verified_at=now,
        aliases=(("TRADE_NAME", "示例工具"),),
    )

    assert resolved.id == entity.id
    assert LegalEntityIdentity.objects.filter(organization=organization).count() == 1
    assert SearchCandidateObservation.objects.get(id=second.id).resolved_identity_id == entity.id
    evidence.sanitized_content = "tampered"
    with pytest.raises(ValidationError):
        evidence.full_clean()


def test_unknown_publication_time_forces_review_and_cannot_be_canary_candidate() -> None:
    organization, run, candidate, evidence, entity, now = _search_graph(
        "shadow-unknown-publication"
    )
    signal = record_buyer_signal(
        organization_id=organization.id,
        legal_entity_id=entity.id,
        candidate_observation_id=candidate.id,
        source_evidence_id=evidence.id,
        signal_type=BuyerSignalType.PUBLIC_RFQ,
        signal_identifier="rfq-unknown-date",
        published_at=None,
        expires_at=None,
        captured_at=now,
        observation_document={"notice_id": "notice-1", "intent": "gear-procurement"},
    )
    outcomes = _all_pass()
    outcomes[QualificationPredicate.SIGNAL_FRESHNESS] = PredicateOutcome.UNKNOWN
    with pytest.raises(
        MarketResearchQualificationError,
        match="SOURCE_EVIDENCE_NO_FETCH_RECEIPT",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=outcomes,
            evidence_by_predicate=_evidence_map(evidence.id),
            rule_version="shadow-qualification-v1",
            evaluated_at=now,
            buyer_signal_id=signal.id,
        )

    with pytest.raises(
        MarketResearchQualificationError,
        match="BUYER_SIGNAL_PUBLICATION_TIME_UNKNOWN",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=_all_pass(),
            evidence_by_predicate=_evidence_map(evidence.id),
            rule_version="shadow-qualification-v1",
            evaluated_at=now,
            buyer_signal_id=signal.id,
        )


def test_all_pass_remains_blocked_without_a_source_fetch_receipt() -> None:
    published_at = timezone.now() - timedelta(days=1)
    organization, run, candidate, evidence, entity, now = _search_graph(
        "shadow-allow-canary",
        published_at=published_at,
    )
    signal = record_buyer_signal(
        organization_id=organization.id,
        legal_entity_id=entity.id,
        candidate_observation_id=candidate.id,
        source_evidence_id=evidence.id,
        signal_type=BuyerSignalType.PUBLIC_RFQ,
        signal_identifier="rfq-current",
        published_at=published_at,
        expires_at=now + timedelta(days=5),
        captured_at=now,
        observation_document={"notice_id": "notice-1", "intent": "gear-procurement"},
    )
    with pytest.raises(
        MarketResearchQualificationError,
        match="SOURCE_EVIDENCE_NO_FETCH_RECEIPT",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=_all_pass(),
            evidence_by_predicate=_evidence_map(evidence.id),
            rule_version="shadow-qualification-v1",
            evaluated_at=now,
            buyer_signal_id=signal.id,
        )


def test_pass_predicates_cannot_borrow_evidence_from_another_entity() -> None:
    organization, run, _, first_evidence, _, now = _search_graph("shadow-cross-entity-evidence")
    other_ref = _source_ref(suffix="other", now=now)
    other_observation = _candidate_dto(
        candidate_ref="candidate-other-entity",
        source_refs=(other_ref,),
        published_at=other_ref.published_at,
        legal_name="无锡另一工具有限公司",
        registration_identifier="914403001922038216",
        official_domain=None,
        notice_identifier="notice-other",
        buyer_signal_type="SUPPLIER_RECRUITMENT",
    )
    page = _commit_page(
        run=run,
        now=now,
        observations=(other_observation,),
        page_ordinal=2,
    )
    second_candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-other-entity",
        source_id=run.source_id,
        legal_name_hint="无锡另一工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="914403001922038216",
        official_domain_hint=None,
        notice_identifier="notice-other",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint=BuyerSignalType.SUPPLIER_RECRUITMENT,
        published_at=other_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(other_ref,),
    )
    second_evidence = record_source_evidence_snapshot(
        organization_id=organization.id,
        candidate_observation_id=second_candidate.id,
        source_document=_source_document(
            other_ref,
            evidence_level=LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
            content="寻找粉末冶金零件供应商，公告编号 notice-other",
        ),
    )
    second_entity = resolve_legal_entity(
        organization_id=organization.id,
        candidate_observation_id=second_candidate.id,
        verification_evidence_id=second_evidence.id,
        legal_name="无锡另一工具有限公司",
        jurisdiction="CN-JS",
        registration_identifier="914403001922038216",
        official_domain="other-tools.test",
        operating_status=LegalEntityOperatingStatus.ACTIVE,
        verified_at=now,
    )
    outcomes = _all_pass()
    outcomes[QualificationPredicate.ACTIVE_BUYER_SIGNAL] = PredicateOutcome.UNKNOWN
    outcomes[QualificationPredicate.SIGNAL_FRESHNESS] = PredicateOutcome.UNKNOWN

    with pytest.raises(MarketResearchScopeError, match="QUALIFICATION_EVIDENCE_ENTITY_MISMATCH"):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=second_entity.id,
            predicate_outcomes=outcomes,
            evidence_by_predicate=_evidence_map(first_evidence.id),
            rule_version="shadow-qualification-v1",
            evaluated_at=now,
        )


def test_binding_factory_rejects_a_tampered_registry_snapshot() -> None:
    organization = _organization("shadow-tampered-registry")
    with pytest.raises(MarketResearchConflict, match="REGISTRY_SNAPSHOT_HASH_MISMATCH"):
        _binding(organization, tamper_snapshot=True)


def test_non_fetching_provider_can_record_hints_but_never_source_evidence() -> None:
    organization = _organization("shadow-no-fetch")
    binding = _binding(organization, supports_fetch=False)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    source_ref = _source_ref(suffix="no-fetch", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-no-fetch",
        source_refs=(source_ref,),
        published_at=source_ref.published_at,
        legal_name="只读搜索提示有限公司",
        registration_identifier=None,
        official_domain=None,
        notice_identifier="notice-no-fetch",
        buyer_signal_type="UNKNOWN",
    )
    page = _commit_page(run=run, now=now, observations=(observation,))
    candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-no-fetch",
        source_id=binding.source_id,
        legal_name_hint="只读搜索提示有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint=None,
        official_domain_hint=None,
        notice_identifier="notice-no-fetch",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint=BuyerSignalType.UNKNOWN,
        published_at=source_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(source_ref,),
    )

    with pytest.raises(MarketResearchConflict, match="SOURCE_PROVIDER_FETCH_NOT_SUPPORTED"):
        record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=_source_document(
                source_ref,
                evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                content="这段正文即使被传入也不能入账",
            ),
        )


def test_one_fetched_snapshot_cannot_cover_every_predicate() -> None:
    published_at = timezone.now() - timedelta(days=1)
    organization, run, candidate, evidence, entity, now = _search_graph(
        "shadow-one-evidence-all-predicates",
        published_at=published_at,
    )
    signal = record_buyer_signal(
        organization_id=organization.id,
        legal_entity_id=entity.id,
        candidate_observation_id=candidate.id,
        source_evidence_id=evidence.id,
        signal_type=BuyerSignalType.PUBLIC_RFQ,
        signal_identifier="rfq-one-evidence",
        published_at=published_at,
        expires_at=None,
        captured_at=now,
        observation_document={"notice_id": "notice-1"},
    )

    with pytest.raises(
        MarketResearchQualificationError,
        match="EVIDENCE_LEVEL_NOT_ALLOWED_FOR_PREDICATE:LEGAL_ENTITY_STATUS",
    ):
        evaluate_shadow_qualification(
            organization_id=organization.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=_all_pass(),
            evidence_by_predicate={code: (evidence.id,) for code in QualificationPredicate.values},
            rule_version="shadow-qualification-v1",
            evaluated_at=now,
            buyer_signal_id=signal.id,
        )


def test_source_document_round_trip_tampering_fails_closed() -> None:
    organization, _, candidate, _, _, _ = _search_graph("shadow-ref-tamper")
    source_ref = LiveSearchSourceRefV1.model_validate_json(
        json.dumps(candidate.source_ref_documents[0])
    )
    document = _source_document(
        source_ref,
        evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        content="合法正文的另一个抓取版本",
    ).model_dump(mode="json")
    document["source_uri"] = "https://example.test/notices/tampered"

    with pytest.raises(
        MarketResearchScopeError,
        match="SOURCE_DOCUMENT_FROZEN_LINEAGE_MISMATCH",
    ):
        record_source_evidence_snapshot(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_document=document,
        )


def test_platform_quota_is_shared_across_organizations() -> None:
    now = timezone.now()
    first = _organization("quota-global-first")
    first_binding = _binding(first)
    first_study, first_schedule = _study(first, now=now)
    first_run = _start_search(
        organization=first,
        binding=first_binding,
        study=first_study,
        scheduled_for=first_schedule,
        now=now,
    )
    second = _organization("quota-global-second")
    second_binding = _binding(second)
    second_study, second_schedule = _study(second, now=now)
    second_run = _start_search(
        organization=second,
        binding=second_binding,
        study=second_study,
        scheduled_for=second_schedule,
        now=now,
    )

    first_attempt = _reserve_attempt(
        run=first_run,
        now=now,
        reservation_key="global-quota-first-attempt",
        request_limit=1,
    )
    with pytest.raises(MarketResearchConflict, match="SEARCH_GLOBAL_REQUEST_QUOTA_EXHAUSTED"):
        _reserve_attempt(
            run=second_run,
            now=now,
            reservation_key="global-quota-second-attempt",
            request_limit=1,
        )

    quota = LiveProviderQuotaWindow.objects.get(id=first_attempt.quota_window_id)
    assert quota.reserved_request_count == 1
    assert quota.consumed_request_count == 0
    assert not hasattr(quota, "organization_id")


def test_attempt_capacity_releases_only_before_network_and_charges_ambiguous() -> None:
    organization = _organization("attempt-capacity-lifecycle")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    pre_network = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="attempt-pre-network-failure",
    )
    # 非生产形态 attempt（reserve_search_attempt 兼容原语，无 operation_key/
    # provider_admission/reservation_expires_at）的 pre-network 释放走
    # CANCELLED（market_research_attempt_production_lineage_valid 只允许
    # 生产形态终态携带 ledger_completed_at；fail_search_attempt 仅服务
    # production_pilot 的生产形态 attempt）。
    cancel_search_attempt_without_network(
        organization_id=organization.id,
        search_attempt_id=pre_network.id,
        error_code="PROVIDER_NOT_CALLED",
        cancelled_at=now,
    )
    replayed_failure = cancel_search_attempt_without_network(
        organization_id=organization.id,
        search_attempt_id=pre_network.id,
        error_code="PROVIDER_NOT_CALLED",
        cancelled_at=now,
    )
    assert replayed_failure.id == pre_network.id
    with pytest.raises(MarketResearchConflict, match="SEARCH_ATTEMPT_CANCELLATION_CONFLICT"):
        cancel_search_attempt_without_network(
            organization_id=organization.id,
            search_attempt_id=pre_network.id,
            error_code="DIFFERENT_FAILURE",
            cancelled_at=now,
        )
    pre_network.refresh_from_db()
    assert pre_network.charged_cost_micros == 0
    assert pre_network.quota_released_at == now

    ambiguous = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="attempt-ambiguous-network",
        attempt_ordinal=2,
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=ambiguous.id,
        network_started_at=now,
    )
    frozen_request = load_frozen_search_execution_request(
        organization_id=organization.id,
        search_attempt_id=ambiguous.id,
    )
    assert frozen_request.search_attempt_ref == str(ambiguous.id)
    assert frozen_request.request_nonce == ambiguous.request_nonce
    fail_search_attempt(
        organization_id=organization.id,
        search_attempt_id=ambiguous.id,
        status=SearchAttemptStatus.AMBIGUOUS,
        error_code="PROVIDER_OUTCOME_AMBIGUOUS",
        completed_at=now,
    )
    ambiguous.refresh_from_db()
    study.refresh_from_db()
    quota = LiveProviderQuotaWindow.objects.get(id=ambiguous.quota_window_id)
    assert ambiguous.charged_cost_micros == ambiguous.reserved_cost_micros == 100
    assert ambiguous.quota_released_at is None
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == 100
    assert quota.reserved_request_count == 0
    assert quota.consumed_request_count == 1

    cancelled = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="attempt-cancel-before-network",
        attempt_ordinal=3,
    )
    cancel_search_attempt_without_network(
        organization_id=organization.id,
        search_attempt_id=cancelled.id,
        error_code="SEARCH_RUN_STOPPED",
        cancelled_at=now,
    )
    replayed_cancellation = cancel_search_attempt_without_network(
        organization_id=organization.id,
        search_attempt_id=cancelled.id,
        error_code="SEARCH_RUN_STOPPED",
        cancelled_at=now,
    )
    assert replayed_cancellation.id == cancelled.id
    with pytest.raises(MarketResearchConflict, match="SEARCH_ATTEMPT_CANCELLATION_CONFLICT"):
        cancel_search_attempt_without_network(
            organization_id=organization.id,
            search_attempt_id=cancelled.id,
            error_code="DIFFERENT_CANCELLATION",
            cancelled_at=now,
        )
    cancelled.refresh_from_db()
    assert cancelled.status == SearchAttemptStatus.CANCELLED
    assert cancelled.charged_cost_micros == 0
    assert cancelled.quota_released_at == now


def test_reservation_retry_returns_exact_terminal_attempt_after_run_stops() -> None:
    organization = _organization("reservation-replay-after-stop")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="reservation-replay-after-stop",
    )
    cancel_search_attempt_without_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        error_code="SEARCH_RUN_STOPPED",
        cancelled_at=now,
    )
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )

    replayed = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="reservation-replay-after-stop",
    )
    assert replayed.id == attempt.id
    assert replayed.status == SearchAttemptStatus.CANCELLED
    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_ATTEMPT_RESERVATION_KEY_CONFLICT",
    ):
        _reserve_attempt(
            run=run,
            now=now,
            reservation_key="reservation-replay-after-stop",
            request_limit=9,
        )


def test_receipt_retry_returns_exact_commit_after_mandate_pause() -> None:
    organization = _organization("receipt-replay-after-pause")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    page = _commit_page(run=run, now=now, observations=())
    type(study.mandate).objects.filter(id=study.mandate_id).update(status="PAUSED")

    class ReplayMustNotInvokeProvider:
        def capabilities(self):
            raise AssertionError("a committed exact replay must not invoke the Provider")

        def verify_search_receipt(self, _result_page):
            raise AssertionError("a committed exact replay must not repeat verification")

    replayed = commit_search_page_receipt(
        organization_id=organization.id,
        search_attempt_id=page.search_attempt_id,
        result_page=page.result_page_document,
        receipt_verifier=ReplayMustNotInvokeProvider(),
        actual_cost_micros=80,
    )
    assert replayed.id == page.id
    with pytest.raises(MarketResearchConflict, match="SEARCH_ATTEMPT_RECEIPT_CONFLICT"):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=page.search_attempt_id,
            result_page=page.result_page_document,
            receipt_verifier=_RECEIPT_VERIFIERS[binding.id],
            actual_cost_micros=79,
        )


def test_full_result_page_is_frozen_without_source_free_text_or_personal_paths() -> None:
    organization, run, candidate, _, _, _ = _search_graph("result-page-safe-projection")
    page = run.pages.get(page_ordinal=1)
    observation = page.result_page_document["observations"][0]
    serialized = json.dumps(page.result_page_document, ensure_ascii=False)

    assert observation["notice_title"] == LIVE_SEARCH_METADATA_NOTICE_TITLE
    assert observation["sanitized_snippet"] is None
    assert observation["source_refs"][0]["source_uri"] == "https://example.test"
    assert observation["source_refs"][0]["source_locator_receipt"].startswith("hmac-sha256:")
    assert "采购粉末冶金齿轮" not in serialized
    assert "项目负责人" not in serialized
    assert candidate.observation_document == observation
    assert candidate.captured_at == page.captured_at
    assert organization.id == page.organization_id


def test_result_page_and_query_reject_extra_fields_personal_data_and_unsafe_keys() -> None:
    organization = _organization("result-page-schema-guard")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    invalid_query = _query(study, source_id=binding.source_id, now=now)
    invalid_query["undeclared"] = True
    with pytest.raises(MarketResearchConflict, match="LIVE_SEARCH_QUERY_INVALID"):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key="query-extra-field",
            round_number=1,
            scheduled_for=scheduled_for,
            query_strategy_hash=HASH_A,
            query_document=invalid_query,
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=now,
        )

    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_ATTEMPT_RESERVATION_KEY_INVALID",
    ):
        _reserve_attempt(
            run=run,
            now=now,
            reservation_key="13800138000",
        )
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="malicious-result-page-attempt",
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )
    source_ref = _source_ref(suffix="malicious-page", now=now)
    safe_observation = _candidate_dto(
        candidate_ref="malicious-page-candidate",
        source_refs=(source_ref,),
        published_at=source_ref.published_at,
    ).model_dump(mode="json")
    safe_observation["legal_name_hint"] = "buyer@example.test"
    safe_dto = _candidate_dto(
        candidate_ref="safe-placeholder",
        source_refs=(source_ref,),
        published_at=source_ref.published_at,
    )
    forged = _signed_result_page_document(
        attempt=attempt,
        observations=(safe_dto,),
        captured_at=now,
        next_cursor=None,
    )
    forged["observations"] = [safe_observation]
    with pytest.raises(MarketResearchConflict, match="LIVE_SEARCH_RESULT_PAGE_INVALID"):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=forged,
            receipt_verifier=_RECEIPT_VERIFIERS[run.provider_binding_id],
        )


def test_signed_receipt_must_match_exact_attempt_nonce_capability_and_key() -> None:
    organization = _organization("signed-receipt-attempt-boundary")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="signed-receipt-attempt",
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )
    source_ref = _source_ref(suffix="signed-receipt", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-signed-receipt",
        source_refs=(source_ref,),
        published_at=source_ref.published_at,
    )
    valid_document = _signed_result_page_document(
        attempt=attempt,
        observations=(observation,),
        captured_at=now,
        next_cursor=None,
    )

    forged_hmac = {**valid_document, "provider_receipt_hmac": f"hmac-sha256:{'0' * 64}"}
    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SEARCH_RECEIPT_VERIFICATION_FAILED",
    ):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=forged_hmac,
            receipt_verifier=_RECEIPT_VERIFIERS[binding.id],
        )

    wrong_nonce = _resign_provider_receipt(
        {**valid_document, "request_nonce": provider_canonical_sha256({"replay": True})}
    )
    with pytest.raises(MarketResearchScopeError, match="SEARCH_RESULT_PAGE_BINDING_MISMATCH"):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=wrong_nonce,
            receipt_verifier=_RECEIPT_VERIFIERS[binding.id],
        )

    wrong_key = _resign_provider_receipt({**valid_document, "response_receipt_key_version": "v2"})
    with pytest.raises(MarketResearchScopeError, match="SEARCH_RESULT_PAGE_BINDING_MISMATCH"):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=wrong_key,
            receipt_verifier=_RECEIPT_VERIFIERS[binding.id],
        )


@pytest.mark.parametrize("bare_person_name", ["张三", "John Smith"])
def test_trusted_receipt_entry_rejects_bare_person_names(bare_person_name: str) -> None:
    organization = _organization(f"bare-person-{provider_canonical_sha256(bare_person_name)[-8:]}")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="bare-person-attempt",
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )
    source_ref = _source_ref(suffix="bare-person", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-bare-person",
        source_refs=(source_ref,),
        published_at=source_ref.published_at,
    )
    forged = _signed_result_page_document(
        attempt=attempt,
        observations=(observation,),
        captured_at=now,
        next_cursor=None,
    )
    forged["observations"][0]["legal_name_hint"] = bare_person_name

    with pytest.raises(MarketResearchConflict, match="LIVE_SEARCH_RESULT_PAGE_INVALID"):
        commit_search_page_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=forged,
            receipt_verifier=_RECEIPT_VERIFIERS[binding.id],
        )


def test_run_completion_requires_exact_candidate_rows_and_strategy_is_append_only() -> None:
    organization, run, _, _, _, now = _search_graph("completion-candidate-reconcile")
    completed = complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    replayed_completion = complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    assert replayed_completion.id == completed.id
    with pytest.raises(MarketResearchConflict, match="SEARCH_RUN_TERMINAL_CONFLICT"):
        complete_search_run(
            organization_id=organization.id,
            search_run_id=run.id,
            error_code="LATE_FAILURE",
        )
    strategy_input = {
        "active_buyer_signal_count": 0,
        "duplicate_candidate_count": 0,
        "evidence_gap_count": 1,
        "new_candidate_count": 1,
        "provider_has_more": True,
        "query_strategy_hash": completed.query_strategy_hash,
        "verified_direct_account_count": 0,
    }
    decision = record_live_shadow_strategy_decision(
        organization_id=organization.id,
        search_run_id=completed.id,
        action=LiveShadowStrategyAction.STOP,
        reason_codes=("ROUND_BUDGET_COMPLETE",),
        decision_input_document=strategy_input,
        evaluated_at=now,
    )
    assert decision.decision_hash == provider_canonical_sha256(decision.decision_document)
    replayed_decision = record_live_shadow_strategy_decision(
        organization_id=organization.id,
        search_run_id=completed.id,
        action=LiveShadowStrategyAction.STOP,
        reason_codes=("ROUND_BUDGET_COMPLETE",),
        decision_input_document=strategy_input,
        evaluated_at=now + timedelta(seconds=1),
    )
    assert replayed_decision.id == decision.id
    with pytest.raises(MarketResearchConflict, match="STRATEGY_DECISION_CONFLICT"):
        record_live_shadow_strategy_decision(
            organization_id=organization.id,
            search_run_id=completed.id,
            action=LiveShadowStrategyAction.STOP,
            reason_codes=("DIFFERENT_REASON",),
            decision_input_document=strategy_input,
            evaluated_at=now + timedelta(seconds=1),
        )
    with pytest.raises(ValidationError):
        decision.action = LiveShadowStrategyAction.ITERATE
        decision.full_clean()
