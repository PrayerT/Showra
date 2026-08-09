from __future__ import annotations

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from rest_framework.test import APIClient

from audit.models import AuditEvent
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from portfolio.contracts import (
    recompute_product_snapshot_content_hash,
    validate_catalog_product_event_page,
    validate_catalog_product_snapshot,
)
from portfolio.gateway import CatalogPortfolioConsistencyError, InMemoryCatalogPortfolioGateway
from portfolio.live_readiness_services import (
    LiveReadinessInProgress,
    LiveReadinessIntegrityError,
    LiveReadinessPermissionDenied,
    LiveReadinessStale,
    _assert_reservation_current,
    _begin_run,
    _database_now,
    materialize_live_portfolio_readiness,
)
from portfolio.models import (
    MAX_CATALOG_HASH_CANONICAL_BYTES,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    LivePortfolioSnapshot,
    LivePortfolioSnapshotItem,
    LiveProductPromotionAssessment,
    LiveProductPromotionGateResult,
    LiveProductSnapshot,
    LiveReadinessRun,
    LiveReadinessRunStatus,
    PortfolioReadModel,
    PortfolioSnapshot,
    ProductPromotionAssessment,
    _json_semantically_equal,
)
from team_runtime.models import TeamRun
from teams.models import GrowthMandate

pytestmark = pytest.mark.django_db

EVIDENCE_HASH = "sha256:" + ("e" * 64)


class ClosableInMemoryCatalogGateway(InMemoryCatalogPortfolioGateway):
    async def aclose(self) -> None:
        return None


class AdvancingCatalogGateway(ClosableInMemoryCatalogGateway):
    def __init__(self, *, advancing_event_page, new_snapshot, **kwargs) -> None:
        super().__init__(**kwargs)
        self._advancing_event_page = validate_catalog_product_event_page(advancing_event_page)
        parsed = validate_catalog_product_snapshot(new_snapshot)
        self._product_snapshots[parsed.snapshot_id] = parsed
        self._poll_count = 0

    async def fetch_product_event_page(self, **kwargs):
        self._poll_count += 1
        if self._poll_count == 2:
            self._product_event_pages[kwargs["after_cursor"]] = self._advancing_event_page
        return await super().fetch_product_event_page(**kwargs)


def _identity(number: int) -> tuple[str, str]:
    return (
        f"00000000-0000-4000-8000-{number:012d}",
        f"10000000-0000-4000-8000-{number:012d}",
    )


def _catalog_snapshot(
    *,
    catalog_organization_id: str,
    number: int,
    ready: bool,
) -> dict[str, object]:
    product_id, snapshot_id = _identity(number)
    evidence_id = f"20000000-0000-4000-8000-{number:012d}"
    created_at = "2026-08-07T00:00:00.000000Z"
    document: dict[str, object] = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": f"粉末冶金件 {number}",
        "model_number": f"PM-{number:03d}",
        "category": "烧结传动件",
        "facts": [],
        "approved_claims": (
            [
                {
                    "claim_id": f"claim-{number}",
                    "key": "drawing_customization",
                    "text": "支持按图评估定制。",
                    "evidence_ids": [evidence_id],
                    "approval_scope": "OUTBOUND",
                }
            ]
            if ready
            else []
        ),
        "applications": (
            [
                {
                    "key": "application_scenario",
                    "value": "电动工具传动",
                    "unit": None,
                    "epistemic_type": "SUPPORTED_INFERENCE",
                    "evidence_ids": [evidence_id],
                }
            ]
            if ready
            else []
        ),
        "technical_constraints": (
            [
                {
                    "key": "final_fit_confirmation",
                    "value": "REQUIRED",
                    "unit": None,
                    "epistemic_type": "VERIFIED_FACT",
                    "evidence_ids": [evidence_id],
                }
            ]
            if ready
            else []
        ),
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_snapshot": (
            {
                "status": "AVAILABLE",
                "quantity": 5000,
                "unit": "pieces",
                "period": "MONTH",
                "source_ref": f"evidence:{evidence_id}",
                "as_of": "2026-08-01T00:00:00.000000Z",
                "valid_until": "2026-09-01T00:00:00.000000Z",
            }
            if ready
            else {"status": "AVAILABLE"}
        ),
        "certification_snapshot": {
            "certifications": [],
            "scope_known": True,
            "external_claim_allowed": False,
        },
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"] if ready else [],
        "evidence_refs": (
            [{"evidence_id": evidence_id, "content_hash": EVIDENCE_HASH}] if ready else []
        ),
        "content_hash": EVIDENCE_HASH,
        "created_at": created_at,
    }
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return document


def _index_product(snapshot: dict[str, object]) -> dict[str, object]:
    approved_claims = snapshot["approved_claims"]
    return {
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": snapshot["snapshot_version"],
        "sequence": snapshot["sequence"],
        "name": snapshot["product_name"],
        "model_number": snapshot["model_number"],
        "category": snapshot["category"],
        "status": snapshot["publication_status"],
        "claim_summary": {
            "approved_count": len(approved_claims),  # type: ignore[arg-type]
            "critical_unknown_count": 0,
        },
        "commercial_summary": snapshot["commercial_constraints"],
        "capacity_status": snapshot["capacity_snapshot"]["status"],  # type: ignore[index]
        "certification_summary": [],
        "asset_summary": snapshot["asset_summary"],
        "content_hash": snapshot["content_hash"],
        "updated_at": snapshot["created_at"],
    }


def _gateway(
    *,
    catalog_organization_id: str,
    count: int,
    ready_numbers: set[int],
    numeric_roundtrip: bool = False,
) -> tuple[ClosableInMemoryCatalogGateway, list[str]]:
    snapshots = [
        _catalog_snapshot(
            catalog_organization_id=catalog_organization_id,
            number=number,
            ready=number in ready_numbers,
        )
        for number in range(1, count + 1)
    ]
    if numeric_roundtrip:
        snapshots[0]["facts"] = [
            {
                "key": "signed_zero",
                "value": -0.0,
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
            {
                "key": "large_exponent",
                "value": 1e20,
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
            {
                "key": "small_exponent",
                "value": 1e-7,
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
            {
                "key": "integer",
                "value": 1,
                "unit": "件",
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
            {
                "key": "boolean",
                "value": True,
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
            {
                "key": "unicode",
                "value": "粉末冶金齿轮",
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [],
            },
        ]
        snapshots[0]["content_hash"] = recompute_product_snapshot_content_hash(snapshots[0])
    page = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "portfolio_cursor": "sha256:" + ("a" * 64),
        "indexed_product_count": count,
        "products": [_index_product(snapshot) for snapshot in snapshots],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    event_page = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "after_cursor": 0,
        "last_event_cursor": 0,
        "events": [],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    gateway = ClosableInMemoryCatalogGateway(
        portfolio_pages={None: page},
        product_snapshots={str(snapshot["snapshot_id"]): snapshot for snapshot in snapshots},
        product_event_pages={0: event_page},
    )
    return gateway, [str(snapshot["catalog_product_id"]) for snapshot in snapshots]


def test_json_semantic_comparison_distinguishes_boolean_from_integer() -> None:
    assert _json_semantically_equal({"value": True}, {"value": 1}) is False
    assert _json_semantically_equal({"value": -0.0}, {"value": 0}) is True


def test_frozen_catalog_hash_text_survives_reload_and_idempotent_replay() -> None:
    organization, actor, link = _operator("numeric-roundtrip")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
        numeric_roundtrip=True,
    )

    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="numeric-roundtrip",
    )
    product_snapshot = LiveProductSnapshot.objects.get(
        portfolio_snapshot__readiness_run_id=first.run_id
    )
    frozen_text = product_snapshot.catalog_hash_canonical_json
    assert '"value":-0.0' in frozen_text
    assert '"value":1e+20' in frozen_text
    assert '"value":1e-07' in frozen_text
    assert '"value":1' in frozen_text
    assert '"value":true' in frozen_text
    assert "粉末冶金齿轮" in frozen_text

    product_snapshot = LiveProductSnapshot.objects.get(id=product_snapshot.id)
    product_snapshot.full_clean()
    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="numeric-roundtrip",
    )
    assert replay.created is False
    assert replay.run_id == first.run_id

    product_snapshot.catalog_hash_canonical_json = f"{frozen_text} "
    with pytest.raises(ValidationError, match="canonical JSON encoding"):
        product_snapshot.full_clean()

    product_snapshot.catalog_hash_canonical_json = "x" * (MAX_CATALOG_HASH_CANONICAL_BYTES + 1)
    with pytest.raises(ValidationError, match="exceeds the byte limit"):
        product_snapshot.full_clean()


def _operator(slug: str = "live-readiness"):
    organization = Organization.objects.create(
        name=f"Readiness {slug}",
        slug=f"{slug}-{uuid4()}",
        type=OrganizationType.SUPPLIER,
    )
    actor = get_user_model().objects.create_user(
        username=f"{slug}-{uuid4()}",
        password="test-only-password",
    )
    Membership.objects.create(
        organization=organization,
        user=actor,
        role=OrganizationRole.OPERATOR,
        is_active=True,
    )
    link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
        contract_version="1.0",
    )
    return organization, actor, link


def _materialize(
    *,
    organization: Organization,
    actor,
    gateway: ClosableInMemoryCatalogGateway,
    product_ids: list[str],
    key: str,
):
    return async_to_sync(materialize_live_portfolio_readiness)(
        organization=organization,
        actor=actor,
        idempotency_key=key,
        product_ids=product_ids,
        allowed_regions=["CN-JS"],
        request_id=f"request-{key}",
        gateway=gateway,
    )


def test_sqlite_materializes_one_real_ready_product_without_operational_lineage() -> None:
    organization, actor, link = _operator("single")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )

    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="one-ready-product",
    )

    assert result.created is True
    assert result.assessment_kind == "PRE_MANDATE"
    assert result.authorization_effect == "NONE"
    assert result.eligible_for_live_study is False
    assert result.status_counts == {"READY": 1}
    assert result.product_count == result.full_snapshot_count == 1
    run = LiveReadinessRun.objects.get(id=result.run_id)
    assert run.status == LiveReadinessRunStatus.COMPLETED
    assert run.eligible_for_live_study is False
    assert run.provider_access_allowed is False
    assert run.source_fetch_allowed is False
    assert run.customer_side_effects_allowed is False
    assert run.delivery_limit == 0
    assert run.budget_limit == 0
    assert LivePortfolioSnapshot.objects.filter(readiness_run=run).count() == 1
    assert LivePortfolioSnapshotItem.objects.filter(organization=organization).count() == 1
    assert LiveProductSnapshot.objects.filter(organization=organization).count() == 1
    assessment = LiveProductPromotionAssessment.objects.get(organization=organization)
    assert assessment.status == "READY"
    assert assessment.eligible_for_live_study is False
    assert LiveProductPromotionGateResult.objects.filter(organization=organization).count() == 11
    success_audit = AuditEvent.objects.get(
        organization=organization,
        action="portfolio.live_readiness_materialized",
        entity_id=run.id,
    )
    assert success_audit.after["evaluation_transaction_fenced"] is True
    assert "evaluation_transaction_id" not in success_audit.after

    # Pre-Mandate truth cannot silently fabricate an operational authorization graph.
    assert GrowthMandate.objects.filter(organization=organization).count() == 0
    assert TeamRun.objects.filter(organization=organization).count() == 0
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 0
    assert ProductPromotionAssessment.objects.filter(organization=organization).count() == 0


def test_sqlite_materializes_exactly_fifty_products_and_replays_without_catalog_calls() -> None:
    organization, actor, link = _operator("fifty")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=50,
        ready_numbers=set(),
    )

    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="fifty-products",
    )
    call_count = len(gateway.calls)
    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=list(reversed(product_ids)),
        key="fifty-products",
    )

    assert first.created is True
    assert replay.created is False
    assert replay.run_id == first.run_id
    assert len(gateway.calls) == call_count
    assert first.product_count == 50
    assert first.full_snapshot_count == 0
    assert first.status_counts == {"NOT_READY": 50}
    assert LivePortfolioSnapshotItem.objects.filter(organization=organization).count() == 50
    assert LiveProductSnapshot.objects.filter(organization=organization).count() == 0
    assert LiveProductPromotionAssessment.objects.filter(organization=organization).count() == 50
    assert LiveProductPromotionGateResult.objects.filter(organization=organization).count() == 50


def test_event_advance_during_full_snapshot_fetch_leaves_no_assessment() -> None:
    organization, actor, link = _operator("event-drift")
    old_snapshot = _catalog_snapshot(
        catalog_organization_id=str(link.catalog_organization_id),
        number=1,
        ready=True,
    )
    new_snapshot = dict(old_snapshot)
    new_snapshot.update(
        {
            "snapshot_id": "10000000-0000-4000-8000-000000001002",
            "snapshot_version": 2,
            "sequence": 2,
            "created_at": "2026-08-07T00:01:00.000000Z",
        }
    )
    new_snapshot["content_hash"] = recompute_product_snapshot_content_hash(new_snapshot)
    page = {
        "contract_version": "1.0",
        "catalog_organization_id": str(link.catalog_organization_id),
        "portfolio_cursor": "sha256:" + ("a" * 64),
        "indexed_product_count": 1,
        "products": [_index_product(old_snapshot)],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    empty_events = {
        "contract_version": "1.0",
        "catalog_organization_id": str(link.catalog_organization_id),
        "after_cursor": 0,
        "last_event_cursor": 0,
        "events": [],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    advancing_events = {
        "contract_version": "1.0",
        "catalog_organization_id": str(link.catalog_organization_id),
        "after_cursor": 0,
        "last_event_cursor": 1,
        "events": [
            {
                "contract_version": "1.0",
                "event_id": str(uuid4()),
                "event_cursor": 1,
                "event_type": "PRODUCT_UPDATED",
                "organization_id": str(link.catalog_organization_id),
                "product_id": new_snapshot["catalog_product_id"],
                "snapshot_id": new_snapshot["snapshot_id"],
                "snapshot_version": 2,
                "sequence": 2,
                "occurred_at": "2026-08-07T00:01:00.000000Z",
                "changed_fields": ["approved_claims"],
                "payload": {
                    "snapshot_id": new_snapshot["snapshot_id"],
                    "content_hash": new_snapshot["content_hash"],
                    "publication_status": "PUBLISHED",
                },
            }
        ],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:01:00.000000Z",
    }
    gateway = AdvancingCatalogGateway(
        portfolio_pages={None: page},
        product_snapshots={str(old_snapshot["snapshot_id"]): old_snapshot},
        product_event_pages={0: empty_events},
        advancing_event_page=advancing_events,
        new_snapshot=new_snapshot,
    )

    with (
        patch("portfolio.services._record_catalog_team_wake") as team_wake,
        pytest.raises(LiveReadinessStale),
    ):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=[str(old_snapshot["catalog_product_id"])],
            key="event-advanced-during-fetch",
        )
    team_wake.assert_not_called()

    run = LiveReadinessRun.objects.get(organization=organization)
    assert run.status == LiveReadinessRunStatus.STALE
    assert LivePortfolioSnapshot.objects.filter(organization=organization).count() == 0
    assert LiveProductPromotionAssessment.objects.filter(organization=organization).count() == 0


def test_reservation_expiry_is_exclusive_at_exact_database_time() -> None:
    organization, actor, link = _operator("expiry-equality")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="expiry-equality",
    )
    run = LiveReadinessRun.objects.get(id=result.run_id)
    link = CatalogOrganizationLink.objects.get(id=run.catalog_organization_link_id)
    state = CatalogPortfolioSyncState.objects.get(organization=organization)
    rows = list(PortfolioReadModel.objects.filter(organization=organization))
    run.reservation_expires_at = run.evaluated_at

    with pytest.raises(LiveReadinessStale, match="expired"):
        _assert_reservation_current(
            run=run,
            link=link,
            state=state,
            rows=rows,
            now=run.evaluated_at,
            expected_reservation_hash=run.reservation_hash,
        )


def test_api_exposes_pre_mandate_and_zero_side_effect_semantics() -> None:
    organization, actor, link = _operator("api")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )
    client = APIClient()
    client.force_authenticate(actor)

    with patch(
        "portfolio.views.catalog_portfolio_gateway_from_settings",
        return_value=gateway,
    ):
        response = client.post(
            reverse("growth-live-readiness-materializations"),
            {"product_ids": product_ids, "allowed_regions": ["CN-JS"]},
            format="json",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
            HTTP_IDEMPOTENCY_KEY="api-ready-product",
        )

    assert response.status_code == 201, response.data
    assert response.data["assessment_kind"] == "PRE_MANDATE"
    assert response.data["authorization_effect"] == "NONE"
    assert response.data["eligible_for_live_study"] is False
    assert "evaluation_transaction_id" not in response.data
    assert response.data["side_effect_policy"] == {
        "provider_access_allowed": False,
        "source_fetch_allowed": False,
        "customer_side_effects_allowed": False,
        "delivery_limit": 0,
        "budget_limit": "0.0000",
    }
    assert response.data["assessments"][0]["assessment_kind"] == "PRE_MANDATE"
    assert response.data["assessments"][0]["eligible_for_live_study"] is False
    assert response.data["assessments"][0]["gate_count"] == 11
    assert [gate["ordinal"] for gate in response.data["assessments"][0]["gate_results"]] == (
        list(range(1, 12))
    )
    assert all(
        gate["outcome"] == "PASS" for gate in response.data["assessments"][0]["gate_results"]
    )


def test_detail_endpoint_does_not_disclose_another_organization_run() -> None:
    organization, actor, link = _operator("tenant-a")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="tenant-a-run",
    )
    foreign_organization, foreign_actor, _foreign_link = _operator("tenant-b")
    client = APIClient()
    client.force_authenticate(foreign_actor)

    response = client.get(
        reverse(
            "growth-live-readiness-materialization-detail",
            kwargs={"run_id": result.run_id},
        ),
        HTTP_X_ORGANIZATION_ID=str(foreign_organization.id),
    )

    assert response.status_code == 404


def test_capacity_is_evaluated_against_database_clock() -> None:
    organization, actor, link = _operator("db-clock")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )
    before = _database_now()
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="database-clock",
    )
    after = _database_now()

    assessment = LiveProductPromotionAssessment.objects.get(id=result.assessment_ids[0])
    assert assessment.status == "READY"
    assert before <= assessment.evaluated_at <= after


def test_full_snapshot_ready_cannot_be_forged_with_one_passing_gate() -> None:
    organization, actor, link = _operator("gate-integrity")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="gate-integrity",
    )
    assessment = LiveProductPromotionAssessment.objects.get(id=result.assessment_ids[0])
    assessment.gate_result_ids = assessment.gate_result_ids[:1]

    with pytest.raises(ValidationError, match="deterministic STRICT_V2 evaluation"):
        assessment.full_clean()


def test_completed_idempotent_replay_revalidates_canonical_hashes() -> None:
    # 0006 起 LIVE readiness ledger 是 append-only：DB 触发器拒绝任何 UPDATE
    # 篡改 canonical_document（CheckViolation），篡改到达不了重放路径。幂等
    # 重放是完整性读（重跑全部 canonical 校验），因此同时验证两层门禁：
    # (a) DB 拒绝篡改；(b) 重放成功且返回同一 assessment。
    organization, actor, link = _operator("canonical-replay")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="canonical-replay",
    )
    assessment_id = result.assessment_ids[0]
    if connection.vendor == "postgresql":
        with (
            pytest.raises(IntegrityError, match="append-only LIVE readiness ledger"),
            transaction.atomic(),
        ):
            LiveProductPromotionAssessment.objects.filter(id=assessment_id).update(
                canonical_document={"tampered": True}
            )

        replayed = _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=product_ids,
            key="canonical-replay",
        )
        assert replayed.created is False
        assert replayed.assessment_ids == (assessment_id,)
        assert LiveProductPromotionAssessment.objects.get(id=assessment_id).canonical_document != {
            "tampered": True
        }
    else:
        # sqlite（CI，无触发器）：篡改可以落库，幂等重放作为完整性读
        # 必须通过模型级 canonical 校验捕获，拒绝返回。
        LiveProductPromotionAssessment.objects.filter(id=assessment_id).update(
            canonical_document={"tampered": True}
        )
        with pytest.raises(LiveReadinessIntegrityError):
            _materialize(
                organization=organization,
                actor=actor,
                gateway=gateway,
                product_ids=product_ids,
                key="canonical-replay",
            )


def test_direct_service_rejects_suspended_supplier_even_with_active_operator() -> None:
    organization, actor, link = _operator("suspended")
    organization.status = OrganizationStatus.SUSPENDED
    organization.save(update_fields=["status", "updated_at"])
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )

    with pytest.raises(LiveReadinessPermissionDenied):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=product_ids,
            key="suspended",
        )
    assert LiveReadinessRun.objects.filter(organization=organization).count() == 0


def test_run_model_allows_safe_terminalization_but_rejects_retry_after_revocation() -> None:
    organization, actor, link = _operator("requester-membership")
    _gateway_instance, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key="requester-membership",
        product_ids=product_ids,
        allowed_regions=["CN-JS"],
    )
    Membership.objects.filter(organization=organization, user=actor).update(
        role=OrganizationRole.VIEWER
    )
    run = LiveReadinessRun.objects.get(id=lease.run_id)

    run.status = LiveReadinessRunStatus.FAILED
    run.last_error_code = "AUTHORITY_REVOKED"
    run.save()
    run.refresh_from_db()
    assert run.status == LiveReadinessRunStatus.FAILED

    run.status = LiveReadinessRunStatus.RUNNING
    run.attempt_generation += 1
    with pytest.raises(ValidationError, match="active Admin or Operator"):
        run.full_clean()


@pytest.mark.parametrize("revocation", ["membership", "organization"])
def test_midflight_authority_loss_rejects_completion_and_fails_closed_with_audit(
    revocation: str,
) -> None:
    organization, actor, link = _operator(f"midflight-{revocation}")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )

    from portfolio import live_readiness_services as service_module

    original_finalize = service_module._finalize_materialization

    def revoke_then_finalize(**kwargs):
        if revocation == "membership":
            Membership.objects.filter(organization=organization, user=actor).update(is_active=False)
        else:
            Organization.objects.filter(id=organization.id).update(
                status=OrganizationStatus.SUSPENDED
            )
        return original_finalize(**kwargs)

    with (
        patch(
            "portfolio.live_readiness_services._finalize_materialization",
            side_effect=revoke_then_finalize,
        ),
        pytest.raises(LiveReadinessPermissionDenied),
    ):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=product_ids,
            key=f"midflight-{revocation}",
        )

    run = LiveReadinessRun.objects.get(
        organization=organization,
        idempotency_key=f"midflight-{revocation}",
    )
    assert run.status == LiveReadinessRunStatus.FAILED
    assert run.last_error_code == "LIVE_READINESS_OPERATOR_REQUIRED"
    assert run.completed_at is None
    assert not LivePortfolioSnapshot.objects.filter(readiness_run=run).exists()
    assert not LiveProductSnapshot.objects.filter(portfolio_snapshot__readiness_run=run).exists()
    assert not LiveProductPromotionGateResult.objects.filter(readiness_run=run).exists()
    assert not LiveProductPromotionAssessment.objects.filter(readiness_run=run).exists()
    failure_audit = AuditEvent.objects.get(
        organization=organization,
        action="portfolio.live_readiness_failed",
        entity_id=run.id,
    )
    assert failure_audit.after == {
        "assessment_kind": "PRE_MANDATE",
        "authorization_effect": "NONE",
        "eligible_for_live_study": False,
        "error_code": "LIVE_READINESS_OPERATOR_REQUIRED",
        "stale": False,
    }


def test_error_after_database_clock_freeze_rolls_back_and_retry_refreezes() -> None:
    organization, actor, link = _operator("evaluation-freeze-rollback")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )

    with (
        patch(
            "portfolio.live_readiness_services._persist_product_snapshot",
            side_effect=RuntimeError("injected after evaluation freeze"),
        ),
        pytest.raises(RuntimeError, match="injected after evaluation freeze"),
    ):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=product_ids,
            key="evaluation-freeze-rollback",
        )

    failed = LiveReadinessRun.objects.get(
        organization=organization,
        idempotency_key="evaluation-freeze-rollback",
    )
    assert failed.status == LiveReadinessRunStatus.FAILED
    assert failed.attempt_generation == 1
    assert failed.evaluated_at is None
    assert failed.evaluation_transaction_id is None
    assert not LivePortfolioSnapshot.objects.filter(readiness_run=failed).exists()

    retried = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="evaluation-freeze-rollback",
    )
    completed = LiveReadinessRun.objects.get(id=retried.run_id)
    assert retried.created is True
    assert completed.status == LiveReadinessRunStatus.COMPLETED
    assert completed.attempt_generation == 2
    assert completed.evaluated_at is not None
    assert completed.evaluation_transaction_id is not None


def test_same_key_running_request_is_single_flight_and_does_not_steal_generation() -> None:
    organization, actor, link = _operator("single-flight")
    _gateway_instance, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    first = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key="single-flight",
        product_ids=product_ids,
        allowed_regions=["CN-JS"],
    )

    with pytest.raises(LiveReadinessInProgress) as raised:
        _begin_run(
            organization=organization,
            actor=actor,
            idempotency_key="single-flight",
            product_ids=product_ids,
            allowed_regions=["CN-JS"],
        )

    run = LiveReadinessRun.objects.get(id=first.run_id)
    assert raised.value.run_id == first.run_id
    assert run.status == LiveReadinessRunStatus.RUNNING
    assert run.attempt_generation == 1


def test_api_maps_invalid_catalog_gateway_configuration_to_503() -> None:
    organization, actor, _link = _operator("gateway-config")
    client = APIClient()
    client.force_authenticate(actor)

    with patch(
        "portfolio.views.catalog_portfolio_gateway_from_settings",
        side_effect=ValueError("missing signing key"),
    ):
        response = client.post(
            reverse("growth-live-readiness-materializations"),
            {
                "product_ids": [str(uuid4())],
                "allowed_regions": ["CN-JS"],
            },
            format="json",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
            HTTP_IDEMPOTENCY_KEY="gateway-config",
        )

    assert response.status_code == 503
    assert response.data["code"] == "catalog_portfolio_unavailable"


def test_failure_telemetry_error_never_replaces_original_catalog_error() -> None:
    organization, actor, link = _operator("original-error")
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers=set(),
    )
    gateway.fetch_portfolio_page = AsyncMock(
        side_effect=CatalogPortfolioConsistencyError("original catalog integrity error")
    )

    with (
        patch(
            "portfolio.live_readiness_services._mark_terminal_failure",
            side_effect=RuntimeError("secondary audit failure"),
        ),
        pytest.raises(CatalogPortfolioConsistencyError, match="original catalog integrity error"),
    ):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            product_ids=product_ids,
            key="preserve-original-error",
        )
