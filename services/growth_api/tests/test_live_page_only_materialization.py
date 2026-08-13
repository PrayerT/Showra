from __future__ import annotations

import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from django.test import override_settings
from django.utils import timezone

import journeys.live_page_services as live_page_services
from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from journeys.canonical_mandate_evidence import (
    canonical_mandate_scope_document_v1,
    is_exact_current_mandate_scope_evidence_v1,
)
from journeys.contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from journeys.live_page_services import (
    LIVE_PAGE_OPERATION,
    LivePageMaterializationError,
    disable_live_page_only,
    materialize_live_page_only,
    reconcile_live_page_only_orphans,
)
from journeys.models import (
    AutomationStopLatch,
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryReadiness,
    EpistemicType,
    EvidenceObject,
    EvidenceScope,
    GateOutcome,
    GateResult,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    StopReason,
)
from journeys.models import (
    PageStatus as StoredPageStatus,
)
from journeys.serializers import PersonalizedPageVersionSerializer
from journeys.services import create_prospect_journey_from_decision
from journeys.state_machines import assert_journey_transition
from portfolio.contracts import canonical_sha256 as portfolio_sha256
from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_PROVIDER_ID,
    CATALOG_GROWTH_PAGE_TEMPLATE,
    CatalogShowraPageProvider,
)
from providers.contracts import (
    DataAuthorizationBasis,
    PageStatus,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from team_runtime.models import (
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    TeamRuntimeBinding,
)
from tests.test_journey_services import _account_and_decision
from tests.test_live_journey_preparation_services import _live_prepared_subject

pytestmark = pytest.mark.django_db

PREVIEW_ORIGIN = "https://showroom.example.com"
PAGE_HASH = f"sha256:{'c' * 64}"


@pytest.fixture(autouse=True)
def _configured_showroom_authority():
    with override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN=PREVIEW_ORIGIN):
        yield


class _TokenProvider:
    def issue(self, *, catalog_organization_id: str) -> str:
        del catalog_organization_id
        return "live-page-only-test-service-token"


def _real_eligible_subject(slug: str) -> dict[str, object]:
    prepared = _live_prepared_subject(f"page-only-{slug}")
    campaign = prepared["journey"].campaign
    mandate = campaign.mandate
    mandate.allowed_account_types = ["电动工具 OEM"]
    mandate.allowed_claim_policy = {"approved_claims_only": True}
    mandate.portfolio_scope = {
        **mandate.portfolio_scope,
        "page_publish": True,
    }
    mandate.save(
        update_fields=[
            "allowed_account_types",
            "allowed_claim_policy",
            "portfolio_scope",
            "updated_at",
        ]
    )
    now = timezone.now()
    account_key = f"verified-buyer-{slug}-{uuid4().hex[:8]}"
    _sim_account, decision, sim_evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key=account_key,
    )
    account = JourneyAccountInputV1(
        normalized_account_key=account_key,
        legal_entity_key=f"legal-entity:{uuid4()}",
        legal_name="江苏恒达电动工具制造有限公司",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        downstream_industry="电动工具",
        website="https://buyer.example.com/company",
        provider_result_ref=f"official-registry:{account_key}",
        provider_version="official-registry-v1",
        discovered_at=now - timedelta(hours=1),
        source_labels=("OFFICIAL_REGISTRY", "PUBLIC_CORPORATE"),
    )
    evidence_ref = sim_evidence[0].evidence_ref
    evidence = EvidenceObjectInputV1(
        evidence_ref=evidence_ref,
        scope=EvidenceScope.ENTITY_IDENTITY,
        source_type="OFFICIAL_REGISTRY_RECORD",
        source_tier="PRIMARY",
        provider_name="official-registry",
        provider_version="v1",
        source_url="https://buyer.example.com/company",
        canonical_url="https://buyer.example.com/company",
        external_source_id=f"enterprise:{account_key}",
        fetched_at=now - timedelta(hours=1),
        observed_at=now - timedelta(hours=1),
        content_hash=portfolio_sha256(
            {"legal_name": account.legal_name, "relationship": "DIRECT_BUYER"}
        ),
        locator="official-company-profile",
        excerpt="企业登记存续，且公开采购信息显示为直接采购方。",
        legal_basis=DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        retention_policy="PUBLIC_SOURCE_90_DAYS",
        language="zh-CN",
        country="CN",
        subject_entity_ref=f"account:{account_key}",
        predicate="account_research_bundle",
        object_value={
            "legal_name": account.legal_name,
            "active": True,
            "entity_identity_status": "VERIFIED_ACTIVE",
            "procurement_relationship": "VERIFIED_EXTERNAL_BUYER",
        },
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=now + timedelta(days=30),
    )
    created = create_prospect_journey_from_decision(
        organization_id=campaign.organization_id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=(evidence,),
        request_id=f"live-page-only-account-{slug}",
    )
    journey = ProspectJourney.objects.get(id=created.journey_id)
    assert journey.status == JourneyStatus.ELIGIBLE
    product = journey.product_snapshot
    claim = product.approved_claims[0]
    return {
        "organization": journey.organization,
        "campaign": campaign,
        "journey": journey,
        "product": product,
        "claim_ref": claim["claim_id"],
        "claim_evidence_ref": claim["evidence_ids"][0],
        "journey_evidence_ref": evidence_ref,
        "expires_at": now + timedelta(days=14),
        "logical_operation_id": uuid4(),
        "idempotency_key": f"live-page-only-{uuid4().hex}",
    }


def _attach_current_mandate_scope_evidence(subject: dict[str, object]) -> EvidenceObject:
    journey = ProspectJourney.objects.select_related("mandate").get(id=subject["journey"].id)
    mandate = journey.mandate
    document = canonical_mandate_scope_document_v1(mandate)
    mandate_id = str(mandate.id)
    authority_url = f"https://growth.showra.internal/mandates/{mandate_id}"
    evidence_ref = f"growth-mandate:{mandate_id}:v{mandate.version}"
    evidence = EvidenceObject.objects.create(
        organization=journey.organization,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=False,
        scenario_id=None,
        journey=journey,
        evidence_ref=evidence_ref,
        scope=EvidenceScope.DIRECT_CHAIN,
        source_type="GROWTH_MANDATE",
        source_tier="CONTROL_PLANE",
        provider_name="showra-growth-control-plane",
        provider_version="growth-mandate-v1",
        source_url=authority_url,
        canonical_url=authority_url,
        external_source_id=mandate_id,
        fetched_at=mandate.updated_at,
        observed_at=mandate.updated_at,
        content_hash=portfolio_sha256(document),
        locator=f"mandate:{mandate_id}:v{mandate.version}",
        excerpt="",
        legal_basis="INTERNAL_CONTROL_PLANE",
        retention_policy="MANDATE_LIFETIME",
        subject_entity_ref=f"growth-mandate:{mandate_id}",
        predicate="mandate_account_scope",
        object_value=document,
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=mandate.expires_at,
    )
    for gate in journey.gate_results.filter(gate_code__in=("REGION", "ACCOUNT_TYPE", "EXCLUSION")):
        refs = list(gate.evidence_refs)
        if evidence_ref not in refs:
            refs.append(evidence_ref)
        GateResult.objects.filter(id=gate.id).update(evidence_refs=refs)
    return evidence


def _provider(
    subject: dict[str, object],
    *,
    create_hook=None,
    publish_hash: str = PAGE_HASH,
    validate_hash: str = PAGE_HASH,
    disable_status: int = 204,
    publish_crash: bool = False,
) -> tuple[CatalogShowraPageProvider, list[httpx.Request], UUID]:
    calls: list[httpx.Request] = []
    page_id = uuid4()
    hook_called = False
    catalog_organization_id = str(
        subject["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
    )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal hook_called
        calls.append(request)
        now = timezone.now()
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
                    "catalog_organization_id": catalog_organization_id,
                    "execution_mode": ProviderExecutionMode.LIVE.value,
                    "journey_id": payload["journey_id"],
                    "status": PageStatus.GENERATED.value,
                    "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
                    "content_hash": PAGE_HASH,
                    "public_access": False,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "simulation": False,
                    "created_at": now.isoformat(),
                },
            )
        if request.url.path.endswith("/publish"):
            if publish_crash:
                raise KeyboardInterrupt("simulated process crash after create was recorded")
            return httpx.Response(
                200,
                json={
                    "page_version_id": str(page_id),
                    "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": catalog_organization_id,
                    "execution_mode": ProviderExecutionMode.LIVE.value,
                    "status": PageStatus.VALIDATING.value,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "public_access": False,
                    "published_at": now.isoformat(),
                    "simulation": False,
                    "content_hash": publish_hash,
                },
            )
        if request.url.path.endswith("/validate"):
            return httpx.Response(
                200,
                json={
                    "page_version_id": str(page_id),
                    "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": catalog_organization_id,
                    "execution_mode": ProviderExecutionMode.LIVE.value,
                    "status": PageStatus.READY.value,
                    "reachable": True,
                    "public_access": False,
                    "controlled_preview_ref": f"/s/{'A' * 24}",
                    "reason_codes": ["CONTROLLED_PAGE_READY"],
                    "validated_at": now.isoformat(),
                    "simulation": False,
                    "content_hash": validate_hash,
                },
            )
        if request.url.path.endswith("/disable"):
            if disable_status == 204:
                return httpx.Response(204)
            return httpx.Response(
                disable_status,
                json={"error": {"code": "UPSTREAM_DISABLE_FAILED"}},
            )
        raise AssertionError(f"unexpected Catalog page request: {request.url}")

    provider = CatalogShowraPageProvider(
        execution_mode=ProviderExecutionMode.LIVE,
        catalog_organization_id=catalog_organization_id,
        base_url="https://catalog.showra.example.com/api/v1",
        token_provider=_TokenProvider(),
        tls_required=True,
        transport=httpx.MockTransport(handler),
    )
    return provider, calls, page_id


def _arguments(subject: dict[str, object], *, provider, **overrides) -> dict[str, object]:
    values = {
        "organization_id": subject["organization"].id,
        "journey_id": subject["journey"].id,
        "page_provider": provider,
        "controlled_preview_origin": PREVIEW_ORIGIN,
        "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
        "approved_claim_refs": (subject["claim_ref"],),
        "expires_at": subject["expires_at"],
        "logical_operation_id": subject["logical_operation_id"],
        "action_version": 1,
        "idempotency_key": subject["idempotency_key"],
        "request_id": "live-page-only-request-1",
    }
    values.update(overrides)
    return values


def _assert_zero_send_state(journey: ProspectJourney) -> None:
    assert ChannelEndpoint.objects.filter(journey=journey).count() == 0
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert PolicyDecisionRecord.objects.filter(journey=journey).count() == 0
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0


@override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://showroom.example.com")
def test_live_catalog_page_only_materializes_and_replays_without_send_state() -> None:
    subject = _real_eligible_subject("success")
    provider, calls, provider_page_id = _provider(subject)
    try:
        created = materialize_live_page_only(**_arguments(subject, provider=provider))
        replay = materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    page = PersonalizedPageVersion.objects.get(id=created.page_version_id)
    journey = ProspectJourney.objects.get(id=created.journey_id)
    create_payload = json.loads(calls[0].content)
    module = create_payload["modules"][0]
    assert created.created is True
    assert replay.created is False
    assert replay.page_version_id == created.page_version_id
    assert created.provider_page_version_ref == str(provider_page_id)
    assert len(calls) == 3
    assert [request.url.path.rsplit("/", 1)[-1] for request in calls] == [
        "growth-pages",
        "publish",
        "validate",
    ]
    assert create_payload["expires_at"] == subject["expires_at"].isoformat().replace("+00:00", "Z")
    assert [item["module_key"] for item in create_payload["modules"]] == ["application-fit"]
    assert module["evidence_refs"] == [subject["claim_evidence_ref"]]
    assert "江苏恒达电动工具制造有限公司" in module["body"]
    assert "仅作初步评估" in module["body"]
    assert "需基于图纸与工况验证" in module["body"]
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert journey.personalized_page_version_id == page.id
    assert page.status == StoredPageStatus.READY
    assert page.execution_mode == "LIVE"
    assert page.simulation is False and page.scenario_id is None
    assert page.public_access is False
    assert page.content_ref == f"{PREVIEW_ORIGIN}/s/{'A' * 24}"
    assert page.expires_at == subject["expires_at"]
    assert page.approved_claim_refs == [subject["claim_ref"]]
    serialized = PersonalizedPageVersionSerializer(page).data
    assert serialized["preview_allowed"] is True
    assert serialized["preview_url"] == page.content_ref
    _assert_zero_send_state(journey)
    record = IdempotencyRecord.objects.get(
        organization=subject["organization"],
        idempotency_key=subject["idempotency_key"],
    )
    assert record.operation_type == LIVE_PAGE_OPERATION
    assert record.status == IdempotencyStatus.SUCCEEDED
    assert record.target_entity_id == page.id


def test_exact_current_mandate_scope_evidence_is_admitted_without_broadening_authority() -> None:
    subject = _real_eligible_subject("current-mandate-authority")
    authority = _attach_current_mandate_scope_evidence(subject)
    provider, calls, _provider_page_id = _provider(subject)
    try:
        created = materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert created.created is True
    assert authority.legal_basis == "INTERNAL_CONTROL_PLANE"
    assert len(calls) == 3
    _assert_zero_send_state(subject["journey"])


@pytest.mark.parametrize("tamper", ("falsy_contradictions", "numeric_object_drift"))
def test_current_mandate_scope_helper_rejects_structurally_falsy_or_numeric_drift(
    tamper: str,
) -> None:
    subject = _real_eligible_subject(f"mandate-helper-{tamper}")
    authority = _attach_current_mandate_scope_evidence(subject)
    mandate = subject["journey"].mandate
    assert is_exact_current_mandate_scope_evidence_v1(authority, mandate)

    if tamper == "falsy_contradictions":
        EvidenceObject.objects.filter(id=authority.id).update(contradiction_refs={})
    else:
        document = dict(authority.object_value)
        document["mandate_version"] = float(document["mandate_version"])
        EvidenceObject.objects.filter(id=authority.id).update(object_value=document)
    authority.refresh_from_db()

    assert not is_exact_current_mandate_scope_evidence_v1(authority, mandate)


@pytest.mark.parametrize(
    "tamper",
    (
        "mandate_hash",
        "ordinary_internal_evidence",
        "mandate_identity_gate",
        "mandate_direct_gate",
        "mandate_application_gate",
        "mandate_only_region",
    ),
)
def test_drifted_or_non_mandate_control_evidence_fails_before_catalog_io(tamper: str) -> None:
    subject = _real_eligible_subject(f"control-evidence-{tamper}")
    if tamper == "mandate_hash":
        authority = _attach_current_mandate_scope_evidence(subject)
        EvidenceObject.objects.filter(id=authority.id).update(
            content_hash=portfolio_sha256({"mandate_id": "drifted"})
        )
    elif tamper == "ordinary_internal_evidence":
        EvidenceObject.objects.filter(journey=subject["journey"]).update(
            legal_basis="INTERNAL_CONTROL_PLANE"
        )
    else:
        authority = _attach_current_mandate_scope_evidence(subject)
        gate_code = {
            "mandate_identity_gate": "ENTITY_IDENTITY",
            "mandate_direct_gate": "DIRECT_PROCUREMENT_CHAIN",
            "mandate_application_gate": "APPLICATION_TECHNICAL_FIT",
            "mandate_only_region": "REGION",
        }[tamper]
        factual_gate = GateResult.objects.get(
            journey=subject["journey"],
            gate_code=gate_code,
        )
        GateResult.objects.filter(id=factual_gate.id).update(evidence_refs=[authority.evidence_ref])
    provider, calls, _provider_page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as captured:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert captured.value.reason_code == "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID"
    assert calls == []
    _assert_zero_send_state(subject["journey"])


@override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://showroom.example.com")
def test_preview_serializer_blocks_host_query_state_and_expiry_drift() -> None:
    subject = _real_eligible_subject("serializer-fences")
    provider, _calls, _provider_page_id = _provider(subject)
    try:
        created = materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    page = PersonalizedPageVersion.objects.get(id=created.page_version_id)

    def serialized_preview() -> tuple[object, object]:
        page.refresh_from_db()
        payload = PersonalizedPageVersionSerializer(page).data
        return payload["preview_url"], payload["preview_allowed"]

    PersonalizedPageVersion.objects.filter(id=page.id).update(
        content_ref=f"https://evil.example.com/s/{'A' * 24}"
    )
    assert serialized_preview() == (None, False)
    PersonalizedPageVersion.objects.filter(id=page.id).update(
        content_ref=f"{PREVIEW_ORIGIN}/s/{'A' * 24}?token=leaked"
    )
    assert serialized_preview() == (None, False)
    PersonalizedPageVersion.objects.filter(id=page.id).update(
        content_ref=f"{PREVIEW_ORIGIN}/s/{'A' * 24}",
        status=StoredPageStatus.BLOCKED,
    )
    assert serialized_preview() == (None, False)
    PersonalizedPageVersion.objects.filter(id=page.id).update(
        status=StoredPageStatus.READY,
        expires_at=timezone.now() - timedelta(seconds=1),
    )
    assert serialized_preview() == (None, False)
    PersonalizedPageVersion.objects.filter(id=page.id).update(
        expires_at=subject["expires_at"],
    )
    AutopilotCampaign.objects.filter(id=subject["campaign"].id).update(
        status=AutopilotCampaignStatus.PAUSED
    )
    assert serialized_preview() == (None, False)
    AutopilotCampaign.objects.filter(id=subject["campaign"].id).update(
        status=AutopilotCampaignStatus.RUNNING
    )
    TeamRuntimeBinding.objects.filter(id=subject["journey"].runtime_binding_id).update(
        desired_state=RuntimeDesiredState.STOPPED
    )
    assert serialized_preview() == (None, False)


@pytest.mark.parametrize(
    ("configured_origin", "reason_code"),
    (
        ("", "LIVE_PAGE_PREVIEW_ORIGIN_INVALID"),
        ("https://other-showroom.example.com", "LIVE_PAGE_PREVIEW_ORIGIN_MISMATCH"),
    ),
)
def test_missing_or_drifted_showroom_authority_fails_before_http(
    settings,
    configured_origin: str,
    reason_code: str,
) -> None:
    subject = _real_eligible_subject(f"origin-{reason_code.lower()}")
    provider, calls, _page_id = _provider(subject)
    settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN = configured_origin
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == reason_code
    assert calls == []
    assert not PersonalizedPageVersion.objects.filter(journey=subject["journey"]).exists()


def test_standard_journey_page_requires_current_mandate_page_authority_before_http() -> None:
    subject = _real_eligible_subject("mandate-page-authority")
    mandate = subject["journey"].mandate
    mandate.portfolio_scope = {"page_publish": False}
    mandate.save(update_fields=["portfolio_scope", "updated_at"])
    provider, calls, _page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == "LIVE_PAGE_MANDATE_PAGE_AUTHORITY_INVALID"
    assert calls == []
    assert not PersonalizedPageVersion.objects.filter(journey=subject["journey"]).exists()
    _assert_zero_send_state(subject["journey"])


def test_unverified_live_candidate_fails_before_catalog_io() -> None:
    prepared = _live_prepared_subject("page-only-simulation-rejected")
    mandate = prepared["journey"].mandate
    mandate.allowed_account_types = [prepared["journey"].account_type]
    mandate.portfolio_scope = {**mandate.portfolio_scope, "page_publish": True}
    mandate.save(update_fields=["allowed_account_types", "portfolio_scope", "updated_at"])
    subject = {
        "organization": prepared["organization"],
        "journey": prepared["journey"],
        "product": prepared["journey"].product_snapshot,
        "claim_ref": prepared["claim_ref"],
        "expires_at": timezone.now() + timedelta(days=14),
        "logical_operation_id": uuid4(),
        "idempotency_key": f"live-page-only-{uuid4().hex}",
    }
    provider, calls, _page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == "LIVE_PAGE_ACCOUNT_EVIDENCE_INVALID"
    assert calls == []
    _assert_zero_send_state(subject["journey"])


def test_eight_pass_qualification_bundle_is_never_a_standard_page_gate() -> None:
    subject = _real_eligible_subject("eight-gate-state")
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    evidence = journey.evidence_objects.get()
    original_gate = journey.gate_results.order_by("gate_code", "id").first()
    assert original_gate is not None
    journey.gate_results.all().delete()
    verified_gate_codes = (
        "LEGAL_ENTITY_STATUS",
        "REGISTRATION_IDENTITY",
        "OFFICIAL_DOMAIN_OWNERSHIP",
        "DIRECT_ACCOUNT_ROLE",
        "ONE_HOP_DOWNSTREAM",
        "MAKE_OR_BUY",
        "ACTIVE_BUYER_SIGNAL",
        "SIGNAL_FRESHNESS",
    )
    for code in verified_gate_codes:
        GateResult.objects.create(
            organization=journey.organization,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=False,
            scenario_id=None,
            journey=journey,
            gate_code=code,
            critical=True,
            outcome=GateOutcome.PASS,
            required_predicates=[code],
            evidence_refs=[evidence.evidence_ref],
            contrary_evidence_refs=[],
            reason_codes=[f"{code}_PASS"],
            rule_version="verified-live-qualification-v1",
            input_hash=original_gate.input_hash,
            evaluated_at=timezone.now(),
        )
    verified_profile = {
        "identity_hash": portfolio_sha256({"legal_entity_key": journey.legal_entity_key}),
        "jurisdiction": "CN-JS",
        "legal_name": "江苏恒达电动工具制造有限公司",
        "normalized_legal_name": "江苏恒达电动工具制造有限公司",
        "official_domain": "https://buyer.example.com/",
        "operating_status": "ACTIVE",
        "registration_identifier": "91320000123456789X",
        "verified_at": timezone.now().isoformat(),
    }
    ProspectJourney.objects.filter(id=journey.id).update(
        account_profile=verified_profile,
        account_type="LEGAL_ENTITY",
        status=JourneyStatus.DISCOVERED,
    )
    mandate = journey.mandate
    mandate.allowed_account_types = ["LEGAL_ENTITY"]
    mandate.save(update_fields=["allowed_account_types", "updated_at"])
    journey.refresh_from_db()
    provider, calls, _page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as discovered:
            materialize_live_page_only(**_arguments(subject, provider=provider))
        assert discovered.value.reason_code == "LIVE_PAGE_JOURNEY_NOT_ELIGIBLE"
        assert calls == []

        for target in (
            JourneyStatus.ENRICHING,
            JourneyStatus.SCREENING,
            JourneyStatus.ELIGIBLE,
        ):
            transition = assert_journey_transition(
                journey.status,
                target,
                reason_code="VERIFIED_QUALIFICATION_APPLIED",
            )
            journey.status = transition.target
            journey.version += 1
            journey.save(update_fields=["status", "version", "updated_at"])
        with pytest.raises(LivePageMaterializationError) as nonstandard:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    journey.refresh_from_db()
    assert nonstandard.value.reason_code == "LIVE_PAGE_ACCOUNT_GATES_INVALID"
    assert calls == []
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert journey.personalized_page_version_id is None
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    _assert_zero_send_state(journey)


def test_pause_after_create_disables_upstream_and_leaves_no_local_page() -> None:
    subject = _real_eligible_subject("post-create-pause")

    def pause_campaign() -> None:
        AutopilotCampaign.objects.filter(id=subject["campaign"].id).update(
            status=AutopilotCampaignStatus.PAUSED
        )

    provider, calls, provider_page_id = _provider(subject, create_hook=pause_campaign)
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
    assert caught.value.reason_code == "LIVE_PAGE_LINEAGE_INVALID"
    assert caught.value.provider_call_count == 2
    assert [request.url.path.rsplit("/", 1)[-1] for request in calls] == [
        "growth-pages",
        "disable",
    ]
    assert record.status == IdempotencyStatus.FAILED
    assert record.target_entity_id == provider_page_id
    assert record.result_ref == f"catalog-page-version-disabled:{provider_page_id}"
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.personalized_page_version_id is None
    _assert_zero_send_state(journey)


def test_stop_latch_blocks_private_page_before_catalog_io() -> None:
    subject = _real_eligible_subject("stop-latch")
    journey = subject["journey"]
    AutomationStopLatch.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=False,
        scenario_id=None,
        journey=journey,
        normalized_account_key=journey.normalized_account_key,
        source_event_id=uuid4(),
        reason=StopReason.REPLY,
        latched_at=timezone.now(),
    )
    provider, calls, _page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == "LIVE_PAGE_JOURNEY_STOPPED"
    assert caught.value.provider_call_count == 0
    assert calls == []
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    _assert_zero_send_state(journey)


def test_runtime_stop_committed_before_io_claim_makes_zero_provider_calls(monkeypatch) -> None:
    subject = _real_eligible_subject("pre-io-runtime-stop")
    original = live_page_services._fence_and_record_provider_attempt
    stopped = False

    def stop_before_fence(**kwargs) -> None:
        nonlocal stopped
        if not stopped and kwargs["attempt_count"] == 1:
            stopped = True
            TeamRuntimeBinding.objects.filter(id=subject["journey"].runtime_binding_id).update(
                desired_state=RuntimeDesiredState.STOPPED
            )
        original(**kwargs)

    monkeypatch.setattr(
        live_page_services,
        "_fence_and_record_provider_attempt",
        stop_before_fence,
    )
    provider, calls, _page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
    assert caught.value.reason_code == "LIVE_PAGE_RUNTIME_FENCE_INVALID"
    assert caught.value.provider_call_count == 0
    assert record.status == IdempotencyStatus.FAILED
    assert record.error_code == "LIVE_PAGE_RUNTIME_FENCE_INVALID"
    assert calls == []
    assert not subject["journey"].page_versions.exists()
    _assert_zero_send_state(subject["journey"])


def test_provider_hash_drift_is_disabled_and_never_persisted() -> None:
    subject = _real_eligible_subject("provider-drift")
    provider, calls, provider_page_id = _provider(
        subject,
        publish_hash=f"sha256:{'d' * 64}",
    )
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
    assert caught.value.reason_code == "LIVE_PAGE_RESULT_DRIFT"
    assert caught.value.provider_call_count == 3
    assert [request.url.path.rsplit("/", 1)[-1] for request in calls] == [
        "growth-pages",
        "publish",
        "disable",
    ]
    assert record.status == IdempotencyStatus.FAILED
    assert record.target_entity_id == provider_page_id
    assert record.result_ref == f"catalog-page-version-disabled:{provider_page_id}"
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.personalized_page_version_id is None
    _assert_zero_send_state(journey)


def test_validate_drift_uses_the_reserved_fourth_compensation_call() -> None:
    subject = _real_eligible_subject("provider-validate-drift")
    provider, calls, provider_page_id = _provider(
        subject,
        validate_hash=f"sha256:{'d' * 64}",
    )
    try:
        with pytest.raises(LivePageMaterializationError) as caught:
            materialize_live_page_only(**_arguments(subject, provider=provider))
    finally:
        provider.close()

    assert caught.value.reason_code == "LIVE_PAGE_RESULT_DRIFT"
    assert caught.value.provider_call_count == 4
    assert caught.value.external_write_count == 1
    assert [request.url.path.rsplit("/", 1)[-1] for request in calls] == [
        "growth-pages",
        "publish",
        "validate",
        "disable",
    ]
    record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
    assert record.status == IdempotencyStatus.FAILED
    assert record.target_entity_id == provider_page_id
    _assert_zero_send_state(subject["journey"])


def test_failed_cleanup_is_ledgered_and_reconciled_without_local_or_send_rows() -> None:
    subject = _real_eligible_subject("reconcile")
    failing_provider, failed_calls, provider_page_id = _provider(
        subject,
        publish_hash=f"sha256:{'d' * 64}",
        disable_status=503,
    )
    try:
        with pytest.raises(LivePageMaterializationError):
            materialize_live_page_only(**_arguments(subject, provider=failing_provider))
    finally:
        failing_provider.close()

    record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
    assert record.status == IdempotencyStatus.UNKNOWN
    assert record.target_entity_id == provider_page_id
    assert record.result_ref == f"catalog-page-version:{provider_page_id}"
    assert failed_calls[-1].url.path.endswith("/disable")

    reconcile_provider, reconcile_calls, _unused_page_id = _provider(subject)
    try:
        reconciled = reconcile_live_page_only_orphans(
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
            page_provider=reconcile_provider,
        )
    finally:
        reconcile_provider.close()

    record.refresh_from_db()
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    assert reconciled.disabled_orphans == 1
    assert reconciled.unresolved_operations == 0
    assert len(reconcile_calls) == 1
    assert reconcile_calls[0].url.path.endswith("/disable")
    assert record.status == IdempotencyStatus.FAILED
    assert record.result_ref == f"catalog-page-version-disabled:{provider_page_id}"
    assert record.error_code == "PAGE_IO_4:LIVE_PAGE_ORPHAN_DISABLED"
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    _assert_zero_send_state(journey)


def test_recorded_upstream_page_is_never_created_again_after_process_crash() -> None:
    subject = _real_eligible_subject("recorded-crash")
    provider, calls, provider_page_id = _provider(subject, publish_crash=True)
    try:
        with pytest.raises(KeyboardInterrupt):
            materialize_live_page_only(**_arguments(subject, provider=provider))
        record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
        assert record.status == IdempotencyStatus.IN_PROGRESS
        assert record.target_entity_id == provider_page_id
        assert record.result_ref == f"catalog-page-version:{provider_page_id}"
        active_reconcile = reconcile_live_page_only_orphans(
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
            page_provider=provider,
        )
        assert active_reconcile.disabled_orphans == 0
        assert active_reconcile.unresolved_operations == 0
        assert not any(request.url.path.endswith("/disable") for request in calls)

        expired_at = timezone.now() - timedelta(minutes=1)
        IdempotencyRecord.objects.filter(id=record.id).update(
            started_at=expired_at - timedelta(minutes=10),
            expires_at=expired_at,
        )
        with pytest.raises(LivePageMaterializationError) as retry:
            materialize_live_page_only(**_arguments(subject, provider=provider))
        assert retry.value.reason_code == "LIVE_PAGE_RECOVERY_REQUIRED"
        assert sum(request.url.path.endswith("/catalog/growth-pages") for request in calls) == 1

        with pytest.raises(LivePageMaterializationError) as new_action_retry:
            materialize_live_page_only(
                **_arguments(
                    subject,
                    provider=provider,
                    logical_operation_id=uuid4(),
                    action_version=2,
                    idempotency_key=f"live-page:{uuid4().hex}",
                )
            )
        assert new_action_retry.value.reason_code == "LIVE_PAGE_RECOVERY_REQUIRED"
        assert sum(request.url.path.endswith("/catalog/growth-pages") for request in calls) == 1

        reconciled = reconcile_live_page_only_orphans(
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
            page_provider=provider,
        )
    finally:
        provider.close()

    record.refresh_from_db()
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    assert reconciled.disabled_orphans == 1
    assert reconciled.unresolved_operations == 0
    assert sum(request.url.path.endswith("/catalog/growth-pages") for request in calls) == 1
    assert calls[-1].url.path.endswith("/disable")
    assert record.status == IdempotencyStatus.FAILED
    assert record.result_ref == f"catalog-page-version-disabled:{provider_page_id}"
    assert not PersonalizedPageVersion.objects.filter(journey=journey).exists()
    _assert_zero_send_state(journey)


def test_unknown_create_outcome_blocks_same_and_new_action_recreate() -> None:
    subject = _real_eligible_subject("unknown-create-outcome")

    def create_response_loss() -> None:
        raise RuntimeError("create response unavailable")

    provider, calls, _provider_page_id = _provider(
        subject,
        create_hook=create_response_loss,
    )
    try:
        with pytest.raises(LivePageMaterializationError):
            materialize_live_page_only(**_arguments(subject, provider=provider))
        record = IdempotencyRecord.objects.get(idempotency_key=subject["idempotency_key"])
        assert record.status == IdempotencyStatus.UNKNOWN
        assert record.target_entity_id is None
        assert record.error_code.startswith("PAGE_IO_1:")

        with pytest.raises(LivePageMaterializationError) as same_action:
            materialize_live_page_only(**_arguments(subject, provider=provider))
        assert same_action.value.reason_code == "LIVE_PAGE_RECOVERY_REQUIRED"

        with pytest.raises(LivePageMaterializationError) as new_action:
            materialize_live_page_only(
                **_arguments(
                    subject,
                    provider=provider,
                    logical_operation_id=uuid4(),
                    action_version=2,
                    idempotency_key=f"live-page:{uuid4().hex}",
                )
            )
        assert new_action.value.reason_code == "LIVE_PAGE_RECOVERY_REQUIRED"
    finally:
        provider.close()

    assert sum(request.url.path.endswith("/catalog/growth-pages") for request in calls) == 1
    _assert_zero_send_state(subject["journey"])


def test_explicit_disable_unlinks_page_without_advancing_journey() -> None:
    subject = _real_eligible_subject("disable")
    provider, calls, _provider_page_id = _provider(subject)
    try:
        created = materialize_live_page_only(**_arguments(subject, provider=provider))
        AutopilotCampaign.objects.filter(id=subject["campaign"].id).update(
            status=AutopilotCampaignStatus.PAUSED
        )
        disabled = disable_live_page_only(
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
            page_provider=provider,
            reason_code="CAMPAIGN_PAUSED",
            request_id="live-page-only-disable-1",
        )
    finally:
        provider.close()

    page = PersonalizedPageVersion.objects.get(id=created.page_version_id)
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    assert disabled.disabled is True
    assert calls[-1].url.path.endswith("/disable")
    assert page.status == StoredPageStatus.DISABLED
    assert page.disabled_at is not None
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert journey.personalized_page_version_id is None
    _assert_zero_send_state(journey)


def test_stale_disable_candidate_cannot_disable_replacement_page() -> None:
    subject = _real_eligible_subject("disable-stale-candidate")
    provider, calls, _provider_page_id = _provider(subject)
    try:
        created = materialize_live_page_only(**_arguments(subject, provider=provider))
        original = PersonalizedPageVersion.objects.get(id=created.page_version_id)
        replacement = PersonalizedPageVersion.objects.create(
            organization=original.organization,
            execution_mode=original.execution_mode,
            correlation_id=original.correlation_id,
            simulation=False,
            scenario_id=None,
            journey=original.journey,
            campaign=original.campaign,
            product_snapshot=original.product_snapshot,
            version=original.version + 1,
            provider_binding_version=original.provider_binding_version,
            provider_page_version_ref=str(uuid4()),
            template_version=original.template_version,
            approved_claim_refs=original.approved_claim_refs,
            content_ref=f"{PREVIEW_ORIGIN}/s/{'B' * 24}",
            content_hash=original.content_hash,
            public_access=False,
            token_digest="replacement-private-token",
            status=StoredPageStatus.READY,
            ready_at=timezone.now(),
            expires_at=original.expires_at,
        )
        ProspectJourney.objects.filter(id=original.journey_id).update(
            personalized_page_version=replacement
        )
        AutopilotCampaign.objects.filter(id=subject["campaign"].id).update(
            status=AutopilotCampaignStatus.PAUSED
        )

        with pytest.raises(LivePageMaterializationError) as caught:
            disable_live_page_only(
                organization_id=subject["organization"].id,
                journey_id=subject["journey"].id,
                page_provider=provider,
                reason_code="CAMPAIGN_PAUSED",
                request_id="stale-disable-candidate",
                expected_page_version_id=original.id,
                expected_provider_page_version_ref=original.provider_page_version_ref,
            )
    finally:
        provider.close()

    original.refresh_from_db()
    replacement.refresh_from_db()
    subject["journey"].refresh_from_db()
    assert caught.value.reason_code == "LIVE_PAGE_DISABLE_TARGET_CHANGED"
    assert len(calls) == 3
    assert original.status == StoredPageStatus.READY
    assert replacement.status == StoredPageStatus.READY
    assert subject["journey"].personalized_page_version_id == replacement.id
    _assert_zero_send_state(subject["journey"])
