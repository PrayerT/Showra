from __future__ import annotations

import copy
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from organizations.models import Organization
from portfolio.contracts import canonical_sha256, recompute_product_snapshot_content_hash
from portfolio.models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogPublicationStatus,
    CatalogSyncStatus,
    OpportunityBacklogItem,
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateOutcome,
    ProductPromotionGateResult,
    ProductPromotionGateStage,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioExecutionProfile,
    ScenarioManifestItem,
    SimulationOverride,
    SimulationScenario,
    SimulationScenarioStatus,
)
from portfolio.simulation import (
    SimulationPortfolioManifestItemV1,
    SimulationProductOverrideV1,
    materialize_effective_product_snapshot,
)
from team_runtime.models import (
    ExecutionProfile,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

pytestmark = pytest.mark.django_db

HASH_A = "sha256:" + ("a" * 64)
HASH_B = "sha256:" + ("b" * 64)
HASH_C = "sha256:" + ("c" * 64)
HASH_D = "sha256:" + ("d" * 64)
HASH_E = "sha256:" + ("e" * 64)


def _catalog_snapshot_document(*, catalog_organization_id: str) -> dict[str, object]:
    product_id = str(uuid4())
    snapshot_id = str(uuid4())
    evidence_id = str(uuid4())
    document: dict[str, object] = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 3,
        "sequence": 7,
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
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {
            "constraints_known": True,
            "allowed_regions": ["CN-JS"],
        },
        "capacity_snapshot": {"status": "AVAILABLE"},
        "certification_snapshot": {"scope_known": True},
        "asset_summary": {
            "public_qa_passed_image_count": 2,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH_A}],
        "content_hash": HASH_A,
        "created_at": "2026-08-06T00:00:00.000000Z",
    }
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return document


def _create_graph(
    slug: str,
    *,
    with_override: bool = False,
    snapshot_field_overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    now = timezone.now()
    organization = Organization.objects.create(name=slug, slug=slug)
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version="portfolio-slice-2-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MANDATE",
        status=MandateStatus.ACTIVE,
        version=1,
    )
    catalog_link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
    )
    CatalogPortfolioSyncState.objects.create(
        organization=organization,
        catalog_organization_link=catalog_link,
        status=CatalogSyncStatus.IDLE,
    )
    source_document = _catalog_snapshot_document(
        catalog_organization_id=str(catalog_link.catalog_organization_id)
    )
    product_id = source_document["catalog_product_id"]
    snapshot_id = source_document["snapshot_id"]
    source_hash = source_document["content_hash"]
    override_id = uuid4() if with_override else None

    scenario = SimulationScenario(
        organization=organization,
        name=f"{slug}-scenario",
        version=1,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ScenarioExecutionProfile.OFFLINE_REPLAY,
        seed=42,
        portfolio_manifest_ref=f"scenario://{slug}/manifest-v1",
        portfolio_manifest_hash=HASH_B,
        expected_product_count=1,
        provider_fixture_versions={"catalog": "v1"},
        clock_origin=now,
        expected_branch_codes=["PORTFOLIO_SCAN_COMPLETED"],
        expected_decisions=["SELECT_ONE_ELIGIBLE_HYPOTHESIS"],
        content_hash=HASH_C,
        status=SimulationScenarioStatus.DRAFT,
    )
    scenario.save()
    manifest_item = ScenarioManifestItem(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario=scenario,
        ordinal=1,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=source_document["snapshot_version"],
        index_content_hash=source_hash,
        simulation_override_ref=override_id,
    )
    manifest_item.save()
    simulation_override = None
    override_contract = None
    if override_id:
        simulated_evidence = {
            "evidence_id": str(uuid4()),
            "evidence_type": "SIMULATED_POLICY_ASSUMPTION",
            "source_ref": f"scenario://{slug}/assumptions-v1",
            "statement": "本模拟场景假定可服务江苏地区。",
        }
        simulated_evidence["content_hash"] = canonical_sha256(simulated_evidence)
        override_payload = {
            "contract_version": "1.0",
            "override_id": str(override_id),
            "scenario_id": str(scenario.id),
            "version": 1,
            "catalog_product_id": str(product_id),
            "base_catalog_snapshot_id": str(snapshot_id),
            "base_catalog_snapshot_version": source_document["snapshot_version"],
            "base_content_hash": source_hash,
            "approved_claims": None,
            "applications": None,
            "technical_constraints": None,
            "commercial_constraints": {
                "constraints_known": True,
                "allowed_regions": ["CN-JS"],
            },
            "capacity_snapshot": None,
            "certification_snapshot": None,
            "cta_capabilities": None,
            "evidence": [simulated_evidence],
            "reason_codes": ["SIMULATED_COMMERCIAL_BOUNDARY"],
            "source_refs": [f"scenario://{slug}/assumptions-v1"],
        }
        override_payload["content_hash"] = canonical_sha256(override_payload)
        override_contract = SimulationProductOverrideV1.model_validate(override_payload)
        simulation_override = SimulationOverride(
            id=override_id,
            organization=organization,
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
            scenario=scenario,
            manifest_item=manifest_item,
            version=1,
            catalog_product_id=product_id,
            base_catalog_snapshot_id=snapshot_id,
            base_catalog_snapshot_version=source_document["snapshot_version"],
            base_content_hash=source_hash,
            commercial_constraints={
                "constraints_known": True,
                "allowed_regions": ["CN-JS"],
            },
            evidence=[simulated_evidence],
            reason_codes=["SIMULATED_COMMERCIAL_BOUNDARY"],
            source_refs=[f"scenario://{slug}/assumptions-v1"],
            content_hash=override_contract.content_hash,
        )
        simulation_override.save()

    scenario.status = SimulationScenarioStatus.VALIDATED
    scenario.validated_at = now
    scenario.save()
    scenario.status = SimulationScenarioStatus.ACTIVE
    scenario.save()

    correlation_id = uuid4()
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        activation_epoch=1,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-agent-dry-run-v1",
        workflow_id=f"growth-team-{slug}",
    )
    team_run = TeamRun.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        trigger_type=TeamRunTriggerType.ACTIVATION,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.QUEUED,
        child_workflow_id=f"growth-team-run-{slug}",
        deadline_at=now + timedelta(minutes=10),
    )
    read_model = PortfolioReadModel.objects.create(
        organization=organization,
        catalog_organization_link=catalog_link,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=source_document["snapshot_version"],
        sequence=source_document["sequence"],
        product_name=source_document["product_name"],
        model_number=source_document["model_number"],
        category=source_document["category"],
        publication_status=CatalogPublicationStatus.PUBLISHED,
        claim_summary={"approved_count": 1, "critical_unknown_count": 0},
        commercial_summary={"constraints_known": True, "allowed_regions": ["CN-JS"]},
        capacity_status="AVAILABLE",
        certification_summary=[],
        asset_summary=source_document["asset_summary"],
        content_hash=source_hash,
        catalog_updated_at=now,
    )
    portfolio_snapshot = PortfolioSnapshot(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        team_run=team_run,
        catalog_organization_link=catalog_link,
        catalog_cursor=HASH_B,
        product_index=[{"catalog_product_id": product_id, "content_hash": source_hash}],
        indexed_product_count=1,
        content_hash=HASH_B,
        source_versions={"catalog_contract": "1.0"},
    )
    portfolio_snapshot.save()
    item = PortfolioSnapshotItem(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        portfolio_snapshot=portfolio_snapshot,
        source_read_model=read_model,
        ordinal=1,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=source_document["snapshot_version"],
        sequence=source_document["sequence"],
        product_name=source_document["product_name"],
        model_number=source_document["model_number"],
        category=source_document["category"],
        publication_status=CatalogPublicationStatus.PUBLISHED,
        claim_summary=read_model.claim_summary,
        commercial_summary=read_model.commercial_summary,
        capacity_status="AVAILABLE",
        certification_summary=[],
        asset_summary=source_document["asset_summary"],
        index_content_hash=source_hash,
    )
    item.save()
    effective = materialize_effective_product_snapshot(
        source_document,
        manifest_item=SimulationPortfolioManifestItemV1(
            ordinal=1,
            catalog_product_id=str(product_id),
            catalog_snapshot_id=str(snapshot_id),
            catalog_snapshot_version=source_document["snapshot_version"],
            index_content_hash=source_hash,
            simulation_override_ref=str(override_id) if override_id else None,
        ),
        override=override_contract,
    )
    effective_document = effective.snapshot.model_dump(mode="json")
    product_snapshot_values = {
        "catalog_product_id": product_id,
        "catalog_snapshot_id": snapshot_id,
        "catalog_snapshot_version": effective_document["snapshot_version"],
        "sequence": effective_document["sequence"],
        "publication_status": effective_document["publication_status"],
        "product_name": effective_document["product_name"],
        "model_number": effective_document["model_number"],
        "category": effective_document["category"],
        "facts": effective_document["facts"],
        "approved_claims": effective_document["approved_claims"],
        "applications": effective_document["applications"],
        "technical_constraints": effective_document["technical_constraints"],
        "commercial_constraints": effective_document["commercial_constraints"],
        "capacity_snapshot": effective_document["capacity_snapshot"],
        "certification_snapshot": effective_document["certification_snapshot"],
        "asset_summary": effective_document["asset_summary"],
        "cta_capabilities": effective_document["cta_capabilities"],
        "evidence_refs": effective_document["evidence_refs"],
        "catalog_source_document": source_document,
        "catalog_content_hash": source_hash,
        "content_hash": effective_document["content_hash"],
        "catalog_created_at": parse_datetime(source_document["created_at"]),
    }
    product_snapshot_values.update(snapshot_field_overrides or {})
    product_snapshot = ProductSnapshot(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario=scenario,
        portfolio_snapshot=portfolio_snapshot,
        portfolio_snapshot_item=item,
        simulation_override=simulation_override,
        **product_snapshot_values,
    )
    product_snapshot.save()
    return {
        "organization": organization,
        "team": team,
        "mandate": mandate,
        "scenario": scenario,
        "manifest_item": manifest_item,
        "simulation_override": simulation_override,
        "team_run": team_run,
        "catalog_link": catalog_link,
        "read_model": read_model,
        "portfolio_snapshot": portfolio_snapshot,
        "item": item,
        "product_snapshot": product_snapshot,
        "source_document": source_document,
    }


def _create_gate(
    graph: dict[str, object],
    *,
    outcome: str,
    reason_codes: list[str],
    stage: str = ProductPromotionGateStage.FULL_SNAPSHOT,
    ordinal: int = 1,
    with_product_snapshot: bool = True,
) -> ProductPromotionGateResult:
    product_snapshot = graph["product_snapshot"]
    gate = ProductPromotionGateResult(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team_run=graph["team_run"],
        mandate=graph["mandate"],
        mandate_version=graph["mandate"].version,
        portfolio_snapshot=graph["portfolio_snapshot"],
        catalog_product_id=product_snapshot.catalog_product_id,
        catalog_snapshot_id=product_snapshot.catalog_snapshot_id,
        catalog_snapshot_version=product_snapshot.catalog_snapshot_version,
        index_content_hash=product_snapshot.catalog_content_hash,
        product_snapshot=product_snapshot if with_product_snapshot else None,
        assessment_version=1,
        ordinal=ordinal,
        stage=stage,
        gate_code="TECHNICAL_CONSTRAINTS",
        outcome=outcome,
        reason_codes=reason_codes,
        evidence_refs=[],
        source_artifact_ids=[],
        rule_bundle_version="promotion-readiness-v1",
        content_hash=HASH_D,
    )
    gate.save()
    return gate


def _assessment(
    graph: dict[str, object],
    gate: ProductPromotionGateResult,
    *,
    status: str,
    reason_codes: list[str],
    with_product_snapshot: bool = True,
) -> ProductPromotionAssessment:
    product_snapshot = graph["product_snapshot"]
    return ProductPromotionAssessment(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team_run=graph["team_run"],
        mandate=graph["mandate"],
        mandate_version=graph["mandate"].version,
        portfolio_snapshot=graph["portfolio_snapshot"],
        catalog_product_id=product_snapshot.catalog_product_id,
        catalog_snapshot_id=product_snapshot.catalog_snapshot_id,
        catalog_snapshot_version=product_snapshot.catalog_snapshot_version,
        index_content_hash=product_snapshot.catalog_content_hash,
        product_snapshot=product_snapshot if with_product_snapshot else None,
        assessment_version=1,
        gate_result_ids=[str(gate.id)],
        status=status,
        reason_codes=reason_codes,
        evidence_refs=[],
        source_artifact_ids=[],
        rule_bundle_version="promotion-readiness-v1",
        content_hash=HASH_E,
    )


def _hypothesis(
    graph: dict[str, object],
    assessment: ProductPromotionAssessment,
    *,
    status: str,
) -> ProductMarketHypothesis:
    return ProductMarketHypothesis(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team=graph["team"],
        mandate=graph["mandate"],
        mandate_version=graph["mandate"].version,
        portfolio_snapshot=graph["portfolio_snapshot"],
        product_snapshot=graph["product_snapshot"],
        product_promotion_assessment=assessment,
        application_scenario="无刷电钻传动",
        downstream_industry="电动工具",
        target_account_type="OEM整机厂",
        geographic_region="CN-JS",
        preferred_channel="CORPORATE_EMAIL",
        value_proposition="DFM 与量产降本",
        conversion_action="上传图纸",
        supporting_evidence=[
            {
                "source_ref": "scenario://market/direct-purchase-chain-v1",
                "epistemic_classification": "SUPPORTED_INFERENCE",
            }
        ],
        assumptions=[],
        unknowns=[],
        risks=[],
        product_market_gates=[{"gate_code": "DIRECT_BUYER", "outcome": "PASS"}],
        product_market_score=Decimal("82.500"),
        score_version="product-market-score-v1",
        selection_rationale={"reason_codes": ["DIRECT_PURCHASE_CHAIN"]},
        confidence=Decimal("0.8000"),
        status=status,
        version=1,
        source_artifact_ids=[],
        content_hash=HASH_A,
    )


def test_versioned_portfolio_records_are_immutable_after_insert() -> None:
    graph = _create_graph("portfolio-immutable")
    gate = _create_gate(
        graph,
        outcome=ProductPromotionGateOutcome.PASS,
        reason_codes=[],
    )
    assessment = _assessment(
        graph,
        gate,
        status=ProductPromotionStatus.READY,
        reason_codes=[],
    )
    assessment.save()

    graph["portfolio_snapshot"].product_index = []
    with pytest.raises(ValidationError, match="immutable"):
        graph["portfolio_snapshot"].save()
    graph["product_snapshot"].product_name = "静默篡改"
    with pytest.raises(ValidationError, match="immutable"):
        graph["product_snapshot"].save()
    gate.outcome = ProductPromotionGateOutcome.FAIL
    with pytest.raises(ValidationError, match="immutable"):
        gate.save()
    assessment.status = ProductPromotionStatus.NOT_READY
    with pytest.raises(ValidationError, match="immutable"):
        assessment.save()


def test_validated_scenario_manifest_and_override_are_immutable() -> None:
    graph = _create_graph("scenario-immutable", with_override=True)

    graph["scenario"].seed = 99
    with pytest.raises(ValidationError):
        graph["scenario"].save()
    graph["manifest_item"].ordinal = 2
    with pytest.raises(ValidationError):
        graph["manifest_item"].save()
    graph["simulation_override"].reason_codes = ["CHANGED"]
    with pytest.raises(ValidationError):
        graph["simulation_override"].save()

    with pytest.raises(ValidationError, match="cannot accept new manifest"):
        ScenarioManifestItem(
            organization=graph["organization"],
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
            scenario=graph["scenario"],
            ordinal=2,
            catalog_product_id=uuid4(),
            catalog_snapshot_id=uuid4(),
            catalog_snapshot_version=1,
            index_content_hash=HASH_A,
        ).save()


def test_scope_validation_rejects_cross_organization_and_mode_lineage() -> None:
    graph = _create_graph("scope-primary")
    other = Organization.objects.create(name="Other", slug="scope-other")
    snapshot = PortfolioSnapshot(
        organization=other,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team_run=graph["team_run"],
        catalog_organization_link=graph["catalog_link"],
        catalog_cursor=HASH_A,
        product_index=[{"id": "one"}],
        indexed_product_count=1,
        content_hash=HASH_A,
        source_versions={},
    )

    with pytest.raises(ValidationError) as error:
        snapshot.full_clean()

    assert {"scenario", "team_run", "catalog_organization_link"} & set(error.value.message_dict)


def test_product_snapshot_recomputes_catalog_hash_and_checks_frozen_manifest() -> None:
    graph = _create_graph("snapshot-hash")
    graph["product_snapshot"].catalog_source_document = copy.deepcopy(graph["source_document"])
    graph["product_snapshot"].catalog_source_document["product_name"] = "篡改名称"

    with pytest.raises(ValidationError) as error:
        graph["product_snapshot"].full_clean()

    assert "catalog_content_hash" in error.value.message_dict


def test_product_snapshot_rejects_catalog_field_tampering_without_override() -> None:
    graph = _create_graph("snapshot-effective-fields")
    snapshot = graph["product_snapshot"]
    snapshot.pk = uuid4()
    snapshot._state.adding = True
    tampered_values = {
        "facts": [],
        "approved_claims": [],
        "applications": [{"forged": True}],
        "technical_constraints": [{"forged": True}],
        "commercial_constraints": {},
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {},
        "asset_summary": {
            "public_qa_passed_image_count": 99,
            "original_image_count": 99,
            "page_payload_ready": True,
        },
        "cta_capabilities": [],
        "evidence_refs": [],
    }

    for field, tampered in tampered_values.items():
        original = copy.deepcopy(getattr(snapshot, field))
        setattr(snapshot, field, tampered)
        with pytest.raises(ValidationError) as error:
            snapshot.clean()
        assert field in error.value.message_dict
        setattr(snapshot, field, original)


def test_product_snapshot_rejects_valid_catalog_hash_with_arbitrary_claims() -> None:
    graph = _create_graph("snapshot-forged-claim")
    snapshot = graph["product_snapshot"]
    snapshot.pk = uuid4()
    snapshot._state.adding = True
    snapshot.approved_claims = [
        {
            "claim_id": "forged-claim",
            "key": "certification",
            "text": "未经 Catalog 批准的认证承诺",
            "evidence_ids": [str(uuid4())],
            "approval_scope": "OUTBOUND",
        }
    ]

    with pytest.raises(ValidationError) as error:
        snapshot.clean()

    assert snapshot.catalog_content_hash == graph["source_document"]["content_hash"]
    assert "approved_claims" in error.value.message_dict


def test_product_snapshot_recomputes_override_effective_fields_and_hash() -> None:
    graph = _create_graph("snapshot-effective-override", with_override=True)
    snapshot = graph["product_snapshot"]
    snapshot.pk = uuid4()
    snapshot._state.adding = True

    effective_evidence = copy.deepcopy(snapshot.evidence_refs)
    snapshot.evidence_refs = copy.deepcopy(graph["source_document"]["evidence_refs"])
    with pytest.raises(ValidationError) as evidence_error:
        snapshot.clean()
    assert "evidence_refs" in evidence_error.value.message_dict

    snapshot.evidence_refs = effective_evidence
    snapshot.content_hash = snapshot.catalog_content_hash
    with pytest.raises(ValidationError) as hash_error:
        snapshot.clean()
    assert "content_hash" in hash_error.value.message_dict


def test_simulation_override_cannot_change_product_identity_or_base_hash() -> None:
    graph = _create_graph("override-identity", with_override=True)
    override = graph["simulation_override"]
    override._state.adding = True
    override.pk = uuid4()
    override.catalog_product_id = uuid4()

    with pytest.raises(ValidationError) as error:
        override.full_clean()

    assert "catalog_product_id" in error.value.message_dict


@pytest.mark.parametrize(
    ("status", "outcome", "reasons", "with_snapshot", "stage"),
    [
        (ProductPromotionStatus.READY, ProductPromotionGateOutcome.PASS, [], True, "FULL_SNAPSHOT"),
        (
            ProductPromotionStatus.REVIEW_REQUIRED,
            ProductPromotionGateOutcome.UNKNOWN,
            ["CRITICAL_TECHNICAL_CONSTRAINT_UNKNOWN"],
            True,
            "FULL_SNAPSHOT",
        ),
        (
            ProductPromotionStatus.NOT_READY,
            ProductPromotionGateOutcome.FAIL,
            ["NO_APPROVED_CLAIMS"],
            False,
            "INDEX",
        ),
    ],
)
def test_assessment_accepts_valid_full_and_index_only_shapes(
    status: str,
    outcome: str,
    reasons: list[str],
    with_snapshot: bool,
    stage: str,
) -> None:
    graph = _create_graph(f"assessment-{status.lower()}")
    gate = _create_gate(
        graph,
        outcome=outcome,
        reason_codes=reasons,
        stage=stage,
        with_product_snapshot=with_snapshot,
    )
    assessment = _assessment(
        graph,
        gate,
        status=status,
        reason_codes=reasons,
        with_product_snapshot=with_snapshot,
    )

    assessment.save()

    assert ProductPromotionAssessment.objects.filter(id=assessment.id).exists()


@pytest.mark.parametrize(
    "status", [ProductPromotionStatus.READY, ProductPromotionStatus.REVIEW_REQUIRED]
)
def test_ready_and_review_assessments_require_full_product_snapshot(status: str) -> None:
    graph = _create_graph(f"assessment-missing-{status.lower()}")
    outcome = (
        ProductPromotionGateOutcome.PASS
        if status == ProductPromotionStatus.READY
        else ProductPromotionGateOutcome.UNKNOWN
    )
    reasons = [] if outcome == ProductPromotionGateOutcome.PASS else ["TECHNICAL_UNKNOWN"]
    gate = _create_gate(
        graph,
        outcome=outcome,
        reason_codes=reasons,
        stage=ProductPromotionGateStage.INDEX,
        with_product_snapshot=False,
    )
    assessment = _assessment(
        graph,
        gate,
        status=status,
        reason_codes=reasons,
        with_product_snapshot=False,
    )

    with pytest.raises(ValidationError) as error:
        assessment.full_clean()

    assert "product_snapshot" in error.value.message_dict


def test_index_only_not_ready_rejects_non_allowlisted_reason() -> None:
    graph = _create_graph("assessment-index-reason")
    gate = _create_gate(
        graph,
        outcome=ProductPromotionGateOutcome.FAIL,
        reason_codes=["UNAPPROVED_INDEX_SHORTCUT"],
        stage=ProductPromotionGateStage.INDEX,
        with_product_snapshot=False,
    )
    assessment = _assessment(
        graph,
        gate,
        status=ProductPromotionStatus.NOT_READY,
        reason_codes=["UNAPPROVED_INDEX_SHORTCUT"],
        with_product_snapshot=False,
    )

    with pytest.raises(ValidationError) as error:
        assessment.full_clean()

    assert "reason_codes" in error.value.message_dict


def test_assessment_rejects_gate_ids_from_another_organization_and_input() -> None:
    first = _create_graph("assessment-scope-first")
    second = _create_graph("assessment-scope-second")
    foreign_gate = _create_gate(
        second,
        outcome=ProductPromotionGateOutcome.PASS,
        reason_codes=[],
    )
    assessment = _assessment(
        first,
        foreign_gate,
        status=ProductPromotionStatus.READY,
        reason_codes=[],
    )

    with pytest.raises(ValidationError) as error:
        assessment.full_clean()

    assert "gate_result_ids" in error.value.message_dict


def test_hypothesis_selected_or_testing_is_unique_per_team_mode_scenario() -> None:
    graph = _create_graph("hypothesis-selected")
    gate = _create_gate(
        graph,
        outcome=ProductPromotionGateOutcome.PASS,
        reason_codes=[],
    )
    assessment = _assessment(
        graph,
        gate,
        status=ProductPromotionStatus.READY,
        reason_codes=[],
    )
    assessment.save()
    selected = _hypothesis(
        graph,
        assessment,
        status=ProductMarketHypothesisStatus.SELECTED,
    )
    selected.full_clean()
    selected.save()
    duplicate = _hypothesis(
        graph,
        assessment,
        status=ProductMarketHypothesisStatus.TESTING,
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        duplicate.save()

    backlog = OpportunityBacklogItem(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team=graph["team"],
        hypothesis=selected,
        priority=1,
        priority_reason_codes=["TOP_ELIGIBLE_SCORE"],
        last_team_run=graph["team_run"],
    )
    backlog.full_clean()
    backlog.save()
    assert backlog.hypothesis_id == selected.id
