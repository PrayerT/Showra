from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from audit.models import AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from journeys.account_decisions import (
    AccountBusinessRole,
    AccountMatchScoreSignalsV1,
    AccountResearchEvidenceV1,
    AccountResearchInputV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
    evaluate_account_research,
)
from journeys.contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from journeys.models import (
    ChannelEndpoint,
    ChannelEndpointStatus,
    DeliveryAttempt,
    EpistemicType,
    EvidenceScope,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    ProspectJourney,
)
from journeys.sandbox_page_services import (
    SANDBOX_PAGE_OPERATION,
    SandboxPageMaterializationError,
    materialize_sandbox_page_ready,
)
from journeys.services import create_prospect_journey_from_decision
from journeys.state_machines import assert_journey_transition
from organizations.models import Organization, OrganizationType
from portfolio.contracts import canonical_sha256 as catalog_sha256
from portfolio.models import (
    CatalogOrganizationLink,
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductPromotionGateStage,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioExecutionProfile,
    ScenarioManifestItem,
    SimulationScenario,
    SimulationScenarioStatus,
)
from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_PROVIDER_ID,
    CATALOG_GROWTH_PAGE_PROVIDER_VERSION,
    CATALOG_GROWTH_PAGE_TEMPLATE,
    CatalogShowraPageProvider,
)
from providers.contracts import (
    ChannelEndpoint as ProviderChannelEndpoint,
)
from providers.contracts import (
    DataAuthorizationBasis,
    EndpointStatus,
    EndpointType,
    PageModule,
    PageStatus,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from tests.test_live_readiness_materialization import _catalog_snapshot, _index_product

pytestmark = pytest.mark.django_db

PREVIEW_ORIGIN = "https://showroom.sandbox.example.com"
RECIPIENT = "procurement@buyer.example.cn"
PAGE_HASH = f"sha256:{'c' * 64}"


class _TokenProvider:
    def issue(self, *, catalog_organization_id: str) -> str:
        del catalog_organization_id
        return "sandbox-page-test-service-token"


def _provider(
    graph: dict[str, object],
    *,
    publish_hash: str = PAGE_HASH,
    create_hook=None,
) -> tuple[CatalogShowraPageProvider, list[httpx.Request], UUID]:
    calls: list[httpx.Request] = []
    page_id = uuid4()
    now = graph["now"]
    hook_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal hook_called
        calls.append(request)
        if request.url.path.endswith("/catalog/growth-pages"):
            payload = json.loads(request.content)
            if create_hook is not None and not hook_called:
                hook_called = True
                create_hook()
            return httpx.Response(
                201,
                json={
                    "page_version_id": str(page_id),
                    "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": str(graph["catalog_link"].catalog_organization_id),
                    "execution_mode": ProviderExecutionMode.SANDBOX.value,
                    "journey_id": payload["journey_id"],
                    "status": PageStatus.GENERATED.value,
                    "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
                    "content_hash": PAGE_HASH,
                    "public_access": False,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "simulation": True,
                    "created_at": now.isoformat(),
                },
            )
        if request.url.path.endswith("/publish"):
            return httpx.Response(
                200,
                json={
                    "page_version_id": str(page_id),
                    "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": str(graph["catalog_link"].catalog_organization_id),
                    "execution_mode": ProviderExecutionMode.SANDBOX.value,
                    "status": PageStatus.VALIDATING.value,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "public_access": False,
                    "published_at": (now + timedelta(seconds=1)).isoformat(),
                    "simulation": True,
                    "content_hash": publish_hash,
                },
            )
        if request.url.path.endswith("/validate"):
            return httpx.Response(
                200,
                json={
                    "page_version_id": str(page_id),
                    "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": str(graph["catalog_link"].catalog_organization_id),
                    "execution_mode": ProviderExecutionMode.SANDBOX.value,
                    "status": PageStatus.READY.value,
                    "reachable": True,
                    "public_access": False,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "reason_codes": ["CONTROLLED_PAGE_READY"],
                    "validated_at": (now + timedelta(seconds=2)).isoformat(),
                    "simulation": True,
                    "content_hash": PAGE_HASH,
                },
            )
        raise AssertionError(f"unexpected Catalog page request: {request.url}")

    provider = CatalogShowraPageProvider(
        execution_mode=ProviderExecutionMode.SANDBOX,
        catalog_organization_id=str(graph["catalog_link"].catalog_organization_id),
        base_url="https://catalog.sandbox.example.com/api/v1",
        token_provider=_TokenProvider(),
        tls_required=True,
        transport=httpx.MockTransport(handler),
    )
    return provider, calls, page_id


def _sandbox_graph(slug: str) -> dict[str, object]:
    now = timezone.now()
    organization = Organization.objects.create(
        name=f"Sandbox Supplier {slug}",
        slug=f"sandbox-page-{slug}-{uuid4().hex[:8]}",
        type=OrganizationType.SUPPLIER,
    )
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="sandbox-controlled-v1",
    )
    catalog_link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
        contract_version="1.0",
    )
    catalog_document = _catalog_snapshot(
        catalog_organization_id=str(catalog_link.catalog_organization_id),
        number=1,
        ready=True,
    )
    index = _index_product(catalog_document)
    product_id = UUID(index["product_id"])
    snapshot_id = UUID(index["snapshot_id"])
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.SANDBOX,
        allowed_product_ids=[str(product_id)],
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["电动工具 OEM"],
        allowed_channels=["CORPORATE_EMAIL"],
        daily_delivery_limit=5,
        total_budget=Decimal("50.00"),
        budget_period="SANDBOX_CONTROLLED",
        max_followups=1,
        allowed_claim_policy={"approved_claims_only": True},
        handoff_rules={"customer_reply": "HANDOFF"},
        allow_auto_create_experiment=True,
        allow_auto_promote=False,
        max_active_experiments=1,
        max_active_programs=0,
        experiment_budget_cap=Decimal("20.00"),
        program_budget_cap=Decimal("0.00"),
        effective_from=now - timedelta(minutes=5),
        expires_at=now + timedelta(days=1),
        status=MandateStatus.ACTIVE,
        version=1,
    )
    manifest_hash = catalog_sha256(
        {
            "catalog_product_id": str(product_id),
            "catalog_snapshot_id": str(snapshot_id),
            "catalog_content_hash": catalog_document["content_hash"],
        }
    )
    scenario = SimulationScenario.objects.create(
        organization=organization,
        name=f"Controlled Catalog page {slug}",
        version=1,
        execution_mode=ExecutionMode.SANDBOX,
        execution_profile=ScenarioExecutionProfile.SANDBOX_CONTROLLED,
        seed=1,
        portfolio_manifest_ref=f"catalog://sandbox/{slug}/manifest-v1",
        portfolio_manifest_hash=manifest_hash,
        expected_product_count=1,
        provider_fixture_versions={
            "catalog": "catalog-contract-v1",
            "page": (f"{CATALOG_GROWTH_PAGE_PROVIDER_ID}@{CATALOG_GROWTH_PAGE_PROVIDER_VERSION}"),
        },
        event_timeline_ref="",
        clock_origin=now,
        duration_scale=Decimal("1.000000"),
        expected_branch_codes=["CATALOG_PAGE_READY"],
        expected_decisions=["PAGE_READY"],
        content_hash=catalog_sha256({"manifest_hash": manifest_hash, "mode": "SANDBOX"}),
        status=SimulationScenarioStatus.DRAFT,
    )
    ScenarioManifestItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=scenario.correlation_id,
        simulation=True,
        scenario=scenario,
        ordinal=1,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=index["snapshot_version"],
        index_content_hash=index["content_hash"],
        simulation_override_ref=None,
    )
    scenario.status = SimulationScenarioStatus.ACTIVE
    scenario.validated_at = now
    scenario.save(update_fields=["status", "validated_at", "updated_at"])
    correlation_id = uuid4()
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        execution_profile=ExecutionProfile.SANDBOX_CONTROLLED,
        activation_epoch=1,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-sandbox-v1",
        task_queue="showra-growth-sandbox-v1",
        workflow_id=f"sandbox-page-{slug}-{uuid4()}",
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
        started_at=now,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    team_run = TeamRun.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        trigger_type=TeamRunTriggerType.ACTIVATION,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"sandbox-page-team-run-{slug}-{uuid4()}",
        started_at=now,
        deadline_at=now + timedelta(minutes=30),
    )
    read_model = PortfolioReadModel.objects.create(
        organization=organization,
        catalog_organization_link=catalog_link,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=index["snapshot_version"],
        sequence=index["sequence"],
        contract_version="1.0",
        product_name=index["name"],
        model_number=index["model_number"],
        category=index["category"],
        publication_status=index["status"],
        claim_summary=index["claim_summary"],
        commercial_summary=index["commercial_summary"],
        capacity_status=index["capacity_status"],
        certification_summary=index["certification_summary"],
        asset_summary=index["asset_summary"],
        content_hash=index["content_hash"],
        catalog_updated_at=index["updated_at"],
    )
    portfolio = PortfolioSnapshot.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team_run=team_run,
        catalog_organization_link=catalog_link,
        catalog_cursor=f"sha256:{'a' * 64}",
        product_index=[index],
        indexed_product_count=1,
        content_hash=catalog_sha256({"products": [index]}),
        source_versions={"catalog": "1.0"},
    )
    item = PortfolioSnapshotItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        portfolio_snapshot=portfolio,
        source_read_model=read_model,
        ordinal=1,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=index["snapshot_version"],
        sequence=index["sequence"],
        product_name=index["name"],
        model_number=index["model_number"],
        category=index["category"],
        publication_status=index["status"],
        claim_summary=index["claim_summary"],
        commercial_summary=index["commercial_summary"],
        capacity_status=index["capacity_status"],
        certification_summary=index["certification_summary"],
        asset_summary=index["asset_summary"],
        index_content_hash=index["content_hash"],
    )
    product = ProductSnapshot.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        portfolio_snapshot=portfolio,
        portfolio_snapshot_item=item,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=catalog_document["snapshot_version"],
        sequence=catalog_document["sequence"],
        contract_version="1.0",
        publication_status=catalog_document["publication_status"],
        product_name=catalog_document["product_name"],
        model_number=catalog_document["model_number"],
        category=catalog_document["category"],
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
        catalog_content_hash=catalog_document["content_hash"],
        simulation_override=None,
        content_hash=catalog_document["content_hash"],
        catalog_created_at=parse_datetime(catalog_document["created_at"]),
    )
    promotion_gate = ProductPromotionGateResult.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team_run=team_run,
        mandate=mandate,
        mandate_version=mandate.version,
        portfolio_snapshot=portfolio,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=1,
        index_content_hash=catalog_document["content_hash"],
        product_snapshot=product,
        assessment_version=1,
        ordinal=1,
        stage=ProductPromotionGateStage.FULL_SNAPSHOT,
        gate_code="PUBLICATION",
        outcome="PASS",
        reason_codes=[],
        evidence_refs=[],
        source_artifact_ids=[],
        rule_bundle_version="STRICT_V2",
        content_hash=catalog_sha256({"gate": "PUBLICATION", "outcome": "PASS"}),
    )
    assessment = ProductPromotionAssessment.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team_run=team_run,
        mandate=mandate,
        mandate_version=mandate.version,
        portfolio_snapshot=portfolio,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=1,
        index_content_hash=catalog_document["content_hash"],
        product_snapshot=product,
        assessment_version=1,
        gate_result_ids=[str(promotion_gate.id)],
        status=ProductPromotionStatus.READY,
        reason_codes=[],
        evidence_refs=[],
        source_artifact_ids=[],
        rule_bundle_version="STRICT_V2",
        content_hash=catalog_sha256({"assessment": "READY", "product": str(product.id)}),
    )
    hypothesis = ProductMarketHypothesis.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        portfolio_snapshot=portfolio,
        product_snapshot=product,
        product_promotion_assessment=assessment,
        application_scenario="电动工具传动",
        downstream_industry="电动工具",
        target_account_type="电动工具 OEM",
        geographic_region="CN-JS",
        preferred_channel="CORPORATE_EMAIL",
        value_proposition="按图评估与可制造性验证",
        conversion_action="上传图纸",
        supporting_evidence=[f"product-snapshot:{product.id}"],
        assumptions=["具体适配需验证图纸"],
        unknowns=[],
        risks=[],
        product_market_gates=[{"gate": "DIRECT_CHAIN", "outcome": "PASS"}],
        product_market_score=Decimal("80.000"),
        score_version="product-market-v1",
        selection_rationale={"reason_codes": ["DIRECT_BUYER"]},
        confidence=Decimal("0.8000"),
        status=ProductMarketHypothesisStatus.TESTING,
        version=1,
        content_hash=catalog_sha256({"hypothesis": str(product.id), "market": "CN-JS"}),
    )
    experiment = MarketExperiment.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        product_snapshot=product,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        operation_key=f"sandbox-page-experiment-{slug}",
        request_fingerprint=catalog_sha256({"experiment": slug}),
        version=1,
        experiment_budget=Decimal("10.00"),
        target_sample_size=1,
        daily_delivery_limit=1,
        success_criteria={"controlled_page_ready": 1},
        stop_conditions={"page_failure": 1},
        started_at=now,
        evaluation_due_at=now + timedelta(days=1),
        status=MarketExperimentStatus.RUNNING,
    )
    campaign = AutopilotCampaign.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        experiment=experiment,
        product_snapshot=product,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        operation_key=f"sandbox-page-campaign-{slug}",
        request_fingerprint=catalog_sha256({"campaign": slug}),
        version=1,
        batch_ordinal=1,
        execution_plan={"page_provider": CATALOG_GROWTH_PAGE_PROVIDER_ID},
        target_count=1,
        budget_cap=Decimal("10.00"),
        status=AutopilotCampaignStatus.RUNNING,
        started_at=now,
    )
    account_key = f"buyer-{uuid4().hex[:16]}"
    evidence_ref = f"public-evidence-{uuid4().hex}"
    account_evidence = AccountResearchEvidenceV1(
        entity_identity=(evidence_ref,),
        product_family=(evidence_ref,),
        direct_procurement_chain=(evidence_ref,),
        application_technical_fit=(evidence_ref,),
        region=(evidence_ref,),
        account_type=(evidence_ref,),
        exclusion=(evidence_ref,),
        mandate_scope=(evidence_ref,),
    )
    decision = evaluate_account_research(
        AccountResearchInputV1(
            account_ref=f"account:{account_key}",
            product_market_hypothesis_ref=f"hypothesis:{hypothesis.id}:v1",
            product_family=ProductFamily.SINTERED_GEAR,
            entity_identity_status=EntityIdentityStatus.VERIFIED_ACTIVE,
            account_business_role=AccountBusinessRole.MANUFACTURER,
            procurement_relationship=ProcurementRelationship.VERIFIED_EXTERNAL_BUYER,
            application_technical_fit=ApplicationTechnicalFit.VERIFIED_COMPATIBLE,
            account_region="CN-JS",
            allowed_regions=("CN-JS",),
            blocked_regions=(),
            account_type=CanonicalAccountType.POWER_TOOL_OEM,
            allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
            exclusion_classification=ExclusionClassification.CLEAR,
            evidence=account_evidence,
            score_signals=AccountMatchScoreSignalsV1(
                product_fit=30,
                demand_signal=20,
                signal_freshness=10,
                account_value=8,
                reachability=8,
            ),
        )
    )
    account = JourneyAccountInputV1(
        normalized_account_key=account_key,
        legal_entity_key=f"CN:91320000:{account_key}",
        legal_name="江苏恒达电动工具制造有限公司",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        downstream_industry="电动工具",
        website="https://buyer.example.cn/company",
        provider_result_ref=f"public-search:{account_key}",
        provider_version="public-corporate-search-v1",
        discovered_at=now - timedelta(hours=1),
        source_labels=("PUBLIC_CORPORATE",),
    )
    evidence = EvidenceObjectInputV1(
        evidence_ref=evidence_ref,
        scope=EvidenceScope.ENTITY_IDENTITY,
        source_type="CORPORATE_WEBSITE",
        source_tier="PRIMARY",
        provider_name="public-corporate-search",
        provider_version="v1",
        source_url="https://buyer.example.cn/company",
        canonical_url="https://buyer.example.cn/company",
        external_source_id=f"enterprise:{account_key}",
        fetched_at=now - timedelta(hours=1),
        observed_at=now - timedelta(hours=1),
        content_hash=catalog_sha256({"legal_name": account.legal_name}),
        locator="company-profile",
        excerpt="江苏恒达电动工具制造有限公司企业公开信息",
        legal_basis=DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        retention_policy="PUBLIC_SOURCE_90_DAYS",
        language="zh-CN",
        country="CN",
        subject_entity_ref=f"account:{account_key}",
        predicate="account_research_bundle",
        object_value={"legal_name": account.legal_name, "active": True},
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=now + timedelta(days=30),
    )
    journey_result = create_prospect_journey_from_decision(
        organization_id=organization.id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=(evidence,),
        request_id=f"sandbox-page-account-{slug}",
    )
    journey = ProspectJourney.objects.get(id=journey_result.journey_id)
    endpoint_ref = f"smtp-endpoint-{uuid4().hex}"
    provider_endpoint_values = {
        "endpoint_id": endpoint_ref,
        "provider_id": "corporate-smtp-v1",
        "account_key": account_key,
        "endpoint_type": EndpointType.CORPORATE_EMAIL,
        "normalized_endpoint": RECIPIENT,
        "source_ref": evidence_ref,
        "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
        "status": EndpointStatus.VALID,
        "simulation": True,
    }
    provider_endpoint = ProviderChannelEndpoint(
        **provider_endpoint_values,
        content_hash=canonical_sha256(provider_endpoint_values),
    )
    endpoint = ChannelEndpoint.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        journey=journey,
        provider_binding_version="corporate-smtp-v1@sandbox-controlled-v1",
        provider_scenario_ref=str(scenario.id),
        provider_endpoint_ref=endpoint_ref,
        endpoint_type=EndpointType.CORPORATE_EMAIL.value,
        normalized_endpoint=RECIPIENT,
        source_ref=evidence_ref,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        validation_version="corporate-channel-validation-v1",
        status=ChannelEndpointStatus.VALID,
        reason_codes=["CORPORATE_EMAIL_SOURCE_VERIFIED"],
        validated_at=now - timedelta(minutes=1),
        valid_until=now + timedelta(days=7),
        content_hash=provider_endpoint.content_hash,
    )
    transition = assert_journey_transition(
        journey.status,
        JourneyStatus.CHANNEL_READY,
        reason_code="SANDBOX_CORPORATE_CHANNEL_READY",
    )
    journey.status = transition.target
    journey.version = F("version") + 1
    journey.save(update_fields=["status", "version", "updated_at"])
    journey.refresh_from_db()
    claim_ref = catalog_document["approved_claims"][0]["claim_id"]
    claim_evidence_ref = catalog_document["approved_claims"][0]["evidence_ids"][0]
    module = PageModule(
        module_key="application-fit",
        heading="适配建议",
        body="支持按图评估定制，具体适配建议验证图纸。",
        evidence_refs=(claim_evidence_ref,),
    )
    return {
        "now": now,
        "organization": organization,
        "catalog_link": catalog_link,
        "scenario": scenario,
        "binding": binding,
        "campaign": campaign,
        "product": product,
        "journey": journey,
        "endpoint": endpoint,
        "claim_ref": claim_ref,
        "module": module,
        "operation_id": uuid4(),
        "idempotency_key": f"sandbox-page-{uuid4().hex}",
    }


def _arguments(graph: dict[str, object], *, provider, **overrides) -> dict[str, object]:
    values = {
        "organization_id": graph["organization"].id,
        "journey_id": graph["journey"].id,
        "page_provider": provider,
        "controlled_preview_origin": PREVIEW_ORIGIN,
        "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
        "approved_claim_refs": (graph["claim_ref"],),
        "page_modules": (graph["module"],),
        "logical_operation_id": graph["operation_id"],
        "action_version": 1,
        "idempotency_key": graph["idempotency_key"],
        "request_id": "sandbox-page-request-1",
    }
    values.update(overrides)
    return values


def test_materializes_real_catalog_page_and_replays_without_message_or_send() -> None:
    graph = _sandbox_graph("success")
    provider, calls, provider_page_id = _provider(graph)

    try:
        created = materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
        replay = materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
    finally:
        provider.close()

    page = PersonalizedPageVersion.objects.get(id=created.page_version_id)
    journey = ProspectJourney.objects.get(id=created.journey_id)
    assert created.created is True
    assert replay.created is False
    assert replay.page_version_id == created.page_version_id
    assert created.provider_page_version_ref == str(provider_page_id)
    assert created.content_hash == PAGE_HASH
    assert created.content_ref == f"{PREVIEW_ORIGIN}/s/{'A' * 24}"
    assert len(calls) == 3
    assert journey.status == JourneyStatus.PAGE_READY
    assert journey.personalized_page_version_id == page.id
    assert page.execution_mode == ExecutionMode.SANDBOX
    assert page.simulation is True
    assert page.scenario_id == graph["scenario"].id
    assert page.correlation_id == graph["binding"].correlation_id
    assert page.product_snapshot_id == graph["product"].id
    assert page.status == "READY"
    assert page.public_access is False
    assert page.content_ref.startswith("https://")
    assert graph["product"].simulation_override_id is None
    assert graph["product"].content_hash == graph["product"].catalog_content_hash
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0
    record = IdempotencyRecord.objects.get(
        organization=graph["organization"],
        idempotency_key=graph["idempotency_key"],
    )
    assert record.operation_type == SANDBOX_PAGE_OPERATION
    assert record.status == IdempotencyStatus.SUCCEEDED
    assert record.target_entity_id == page.id
    assert (
        AuditEvent.objects.filter(
            organization=graph["organization"],
            action="prospect_journey.sandbox_page_materialized",
            entity_id=page.id,
        ).count()
        == 1
    )


def test_in_progress_claim_blocks_reentrant_provider_call_and_outer_commit_wins() -> None:
    graph = _sandbox_graph("concurrent")
    nested_errors: list[SandboxPageMaterializationError] = []
    provider: CatalogShowraPageProvider

    def nested_call() -> None:
        with pytest.raises(SandboxPageMaterializationError) as caught:
            materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
        nested_errors.append(caught.value)
        with pytest.raises(SandboxPageMaterializationError) as competing:
            materialize_sandbox_page_ready(
                **_arguments(
                    graph,
                    provider=provider,
                    logical_operation_id=uuid4(),
                    idempotency_key=f"sandbox-page-{uuid4().hex}",
                )
            )
        nested_errors.append(competing.value)

    provider, calls, _page_id = _provider(graph, create_hook=nested_call)
    try:
        result = materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
    finally:
        provider.close()

    assert result.created is True
    assert [item.reason_code for item in nested_errors] == [
        "SANDBOX_PAGE_IN_PROGRESS",
        "SANDBOX_PAGE_IDEMPOTENCY_CONFLICT",
    ]
    assert len(calls) == 3
    assert PersonalizedPageVersion.objects.filter(journey=graph["journey"]).count() == 1


def test_cross_organization_and_persisted_mode_drift_fail_before_provider() -> None:
    # 0001 起 AutopilotCampaign execution context 不可变：PostgreSQL 上持久化
    # mode drift 无法构造（DB 触发器拒绝 UPDATE execution_mode，失败关闭发生
    # 在数据库层）；sqlite（CI，无触发器）下服务层 _assert_mode_scope 的
    # SANDBOX_PAGE_SCOPE_INVALID 纵深防御仍可到达，保留原覆盖。
    graph = _sandbox_graph("scope")
    provider, calls, _page_id = _provider(graph)
    foreign = Organization.objects.create(
        name="Foreign Supplier",
        slug=f"foreign-{uuid4()}",
        type=OrganizationType.SUPPLIER,
    )
    try:
        with pytest.raises(SandboxPageMaterializationError) as cross_tenant:
            materialize_sandbox_page_ready(
                **_arguments(graph, provider=provider, organization_id=foreign.id)
            )
        if connection.vendor == "postgresql":
            with (
                pytest.raises(
                    IntegrityError,
                    match="AutopilotCampaign execution context is immutable",
                ),
                transaction.atomic(),
            ):
                AutopilotCampaign.objects.filter(id=graph["campaign"].id).update(
                    execution_mode=ExecutionMode.DRY_RUN
                )
        else:
            AutopilotCampaign.objects.filter(id=graph["campaign"].id).update(
                execution_mode=ExecutionMode.DRY_RUN
            )
            with pytest.raises(SandboxPageMaterializationError) as mode_drift:
                materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
            assert mode_drift.value.reason_code == "SANDBOX_PAGE_SCOPE_INVALID"
    finally:
        provider.close()

    assert cross_tenant.value.reason_code == "SANDBOX_PAGE_SCOPE_NOT_FOUND"
    assert calls == []


@pytest.mark.parametrize(
    ("drift", "expected_reason"),
    (
        ("product_hash", "SANDBOX_PAGE_PRODUCT_TRUTH_INVALID"),
        ("account_profile", "SANDBOX_PAGE_ACCOUNT_TRUTH_INVALID"),
        ("binding_generation", "SANDBOX_PAGE_LINEAGE_INVALID"),
    ),
)
def test_product_account_and_runtime_drift_fail_before_catalog(
    drift: str,
    expected_reason: str,
) -> None:
    graph = _sandbox_graph(f"drift-{drift}")
    provider, calls, _page_id = _provider(graph)
    if drift == "product_hash":
        ProductSnapshot.objects.filter(id=graph["product"].id).update(
            content_hash=f"sha256:{'f' * 64}"
        )
    elif drift == "account_profile":
        profile = dict(graph["journey"].account_profile)
        profile["website"] = "simulation://fixture/buyer"
        ProspectJourney.objects.filter(id=graph["journey"].id).update(account_profile=profile)
    else:
        TeamRuntimeBinding.objects.filter(id=graph["binding"].id).update(generation=2)
    try:
        with pytest.raises(SandboxPageMaterializationError) as caught:
            materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == expected_reason
    assert calls == []
    assert not PersonalizedPageVersion.objects.filter(journey=graph["journey"]).exists()


def test_claim_and_page_drift_are_rejected_on_replay() -> None:
    graph = _sandbox_graph("replay-drift")
    provider, calls, _page_id = _provider(graph)
    try:
        result = materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
        changed_module = PageModule(
            module_key="application-fit",
            heading="适配边界",
            body="支持按图评估定制，最终边界仍需验证图纸。",
            evidence_refs=graph["module"].evidence_refs,
        )
        with pytest.raises(SandboxPageMaterializationError) as claim_drift:
            materialize_sandbox_page_ready(
                **_arguments(graph, provider=provider, page_modules=(changed_module,))
            )
        PersonalizedPageVersion.objects.filter(id=result.page_version_id).update(
            content_hash=f"sha256:{'f' * 64}"
        )
        with pytest.raises(SandboxPageMaterializationError) as page_drift:
            materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
    finally:
        provider.close()

    assert claim_drift.value.reason_code == "SANDBOX_PAGE_IDEMPOTENCY_CONFLICT"
    assert page_drift.value.reason_code == "SANDBOX_PAGE_REPLAY_DRIFT"
    assert len(calls) == 3


def test_provider_hash_drift_fails_closed_without_page_or_journey_transition() -> None:
    graph = _sandbox_graph("provider-drift")
    provider, calls, _page_id = _provider(graph, publish_hash=f"sha256:{'d' * 64}")
    try:
        with pytest.raises(SandboxPageMaterializationError) as caught:
            materialize_sandbox_page_ready(**_arguments(graph, provider=provider))
    finally:
        provider.close()

    graph["journey"].refresh_from_db()
    record = IdempotencyRecord.objects.get(idempotency_key=graph["idempotency_key"])
    assert caught.value.reason_code == "SANDBOX_PAGE_RESULT_DRIFT"
    assert len(calls) == 3
    assert graph["journey"].status == JourneyStatus.CHANNEL_READY
    assert graph["journey"].personalized_page_version_id is None
    assert not PersonalizedPageVersion.objects.filter(journey=graph["journey"]).exists()
    assert record.status == IdempotencyStatus.FAILED
    assert MessageVersion.objects.filter(journey=graph["journey"]).count() == 0
    assert DeliveryAttempt.objects.filter(journey=graph["journey"]).count() == 0
