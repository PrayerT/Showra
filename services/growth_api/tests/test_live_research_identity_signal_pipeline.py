from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from growth_runtime.live_research_identity_signal_contracts import (
    CanonicalIdentitySignalStatusV1,
)
from growth_runtime.live_research_identity_signal_django_port import (
    apply_canonical_identity_signal_evidence,
    preview_canonical_identity_signal_application,
)
from growth_runtime.live_research_identity_signal_pipeline import (
    CanonicalCandidateProjectionV1,
    CanonicalResearchScopeV1,
    CanonicalSnapshotTextV1,
    IdentitySignalExtractionBlocked,
    extract_buyer_signal_facts_v1,
    extract_registry_identity_facts_v1,
)
from growth_runtime.live_shadow_encrypted_transfer import ImmutableEncryptedTransferStoreV1
from market_research.models import (
    BuyerSignalObservation,
    LegalEntityIdentity,
    SearchCandidateObservation,
)
from market_research.services import MarketResearchConflict, record_candidate_observation
from providers.live_source_fetch_contracts import SourceFetchSnapshotV1
from tests.test_live_shadow_production_ledger import _admission
from tests.test_market_research_ledger import (
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    _binding,
    _candidate_dto,
    _commit_page,
    _organization,
    _source_ref,
    _start_search,
    _study,
)
from tests.test_qualification_gate_admission import _reserve_fetch_ref
from tests.test_source_fetch_ledger import (
    _begin_fetch,
    _commit_fetch,
    _fetch_snapshot_payload,
    _FetchVerifier,
    _stage_snapshot,
)

pytestmark = pytest.mark.django_db


def _snapshot(text: str, *, suffix: str, captured_at: datetime) -> CanonicalSnapshotTextV1:
    return CanonicalSnapshotTextV1(
        snapshot_ref=f"source-evidence-snapshot:{suffix}",
        snapshot_hash="sha256:" + "1" * 64,
        content_hash="sha256:" + "2" * 64,
        sanitized_text=text,
        captured_at=captured_at,
    )


def _candidate(
    *,
    published_at: datetime,
    signal_type_hint: str = "PUBLIC_RFQ",
) -> CanonicalCandidateProjectionV1:
    return CanonicalCandidateProjectionV1(
        legal_name_hint="苏州示例电动工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint="example-tools.test",
        notice_identifier="notice-1",
        buyer_signal_type_hint=signal_type_hint,
        published_at_hint=published_at,
    )


def _registry_text() -> str:
    return (
        "企业名称：苏州示例电动工具有限公司\n"
        "统一社会信用代码：91310000677833266F\n"
        "注册地址：江苏省苏州市工业园区\n"
        "登记状态：存续\n"
        "官方网站：https://example-tools.test/"
    )


def _signal_text(*, published_date: str) -> str:
    return (
        "采购人：苏州示例电动工具有限公司\n"
        "公告类型：询价公告\n"
        "公告编号：notice-1\n"
        f"发布日期：{published_date}\n"
        "采购内容：粉末冶金齿轮，用于无刷电钻传动。"
    )


def test_pure_pipeline_extracts_explicit_registry_and_current_signal() -> None:
    evaluated_at = datetime(2026, 8, 11, 4, tzinfo=UTC)
    published_at = datetime(2026, 8, 10, 4, tzinfo=UTC)
    candidate = _candidate(published_at=published_at, signal_type_hint="UNKNOWN")
    identity = extract_registry_identity_facts_v1(
        snapshot=_snapshot(_registry_text(), suffix="registry", captured_at=evaluated_at),
        candidate=candidate,
    )

    signal = extract_buyer_signal_facts_v1(
        snapshot=_snapshot(
            _signal_text(published_date="2026-08-10"),
            suffix="origin",
            captured_at=evaluated_at,
        ),
        candidate=candidate,
        identity=identity,
        scope=CanonicalResearchScopeV1(
            product_terms=("粉末冶金齿轮",),
            application_terms=("无刷电钻传动",),
            published_after=datetime(2026, 7, 1, tzinfo=UTC),
            published_before=datetime(2026, 8, 12, tzinfo=UTC),
        ),
        evaluated_at=evaluated_at,
    )

    assert identity.legal_name == "苏州示例电动工具有限公司"
    assert identity.registration_identifier == "91310000677833266F"
    assert identity.jurisdiction == "CN-JS"
    assert identity.official_domain == "example-tools.test"
    assert identity.operating_status == "ACTIVE"
    assert signal.signal_type == "PUBLIC_RFQ"
    assert signal.published_at.astimezone(UTC).date().isoformat() == "2026-08-09"
    assert signal.expires_at > evaluated_at
    assert signal.matched_product_term == "粉末冶金齿轮"
    assert signal.matched_application_term == "无刷电钻传动"


@pytest.mark.parametrize(
    ("text", "code"),
    (
        (
            _registry_text().replace("注册地址：江苏省", "注册地址：湖南省"),
            "REGISTERED_REGION_HINT_CONFLICT",
        ),
        (
            _registry_text().replace("官方网站：", "相关网站："),
            "OFFICIAL_DOMAIN_REGISTRY_LABEL_MISSING",
        ),
        (
            _registry_text().replace("统一社会信用代码：", "参考编号："),
            "REGISTRATION_IDENTIFIER_REGISTRY_LABEL_MISSING",
        ),
        (
            _registry_text().replace("登记状态：存续\n", ""),
            "OPERATING_STATUS_REGISTRY_LABEL_MISSING",
        ),
        (
            _registry_text().replace("91310000677833266F", "913100006778332660"),
            "REGISTRATION_IDENTIFIER_INVALID",
        ),
    ),
)
def test_registry_parser_fails_closed_on_unproven_fields(text: str, code: str) -> None:
    with pytest.raises(IdentitySignalExtractionBlocked, match=code):
        extract_registry_identity_facts_v1(
            snapshot=_snapshot(
                text,
                suffix="registry-blocked",
                captured_at=datetime(2026, 8, 11, tzinfo=UTC),
            ),
            candidate=_candidate(published_at=datetime(2026, 8, 10, tzinfo=UTC)),
        )


def test_signal_parser_rejects_stale_and_unscoped_notices() -> None:
    evaluated_at = datetime(2026, 8, 11, tzinfo=UTC)
    candidate = _candidate(published_at=datetime(2026, 1, 1, tzinfo=UTC))
    identity = extract_registry_identity_facts_v1(
        snapshot=_snapshot(_registry_text(), suffix="registry", captured_at=evaluated_at),
        candidate=candidate,
    )
    scope = CanonicalResearchScopeV1(
        product_terms=("粉末冶金齿轮",),
        application_terms=("无刷电钻传动",),
        published_after=datetime(2025, 1, 1, tzinfo=UTC),
        published_before=evaluated_at,
    )
    with pytest.raises(IdentitySignalExtractionBlocked, match="BUYER_SIGNAL_NOT_CURRENT"):
        extract_buyer_signal_facts_v1(
            snapshot=_snapshot(
                _signal_text(published_date="2026-01-01"),
                suffix="stale",
                captured_at=evaluated_at,
            ),
            candidate=candidate,
            identity=identity,
            scope=scope,
            evaluated_at=evaluated_at,
        )

    fresh_candidate = _candidate(published_at=datetime(2026, 8, 10, tzinfo=UTC))
    with pytest.raises(IdentitySignalExtractionBlocked, match="BUYER_SIGNAL_INACTIVE"):
        extract_buyer_signal_facts_v1(
            snapshot=_snapshot(
                _signal_text(published_date="2026-08-10") + "\n项目状态：已终止",
                suffix="terminated",
                captured_at=evaluated_at,
            ),
            candidate=fresh_candidate,
            identity=identity,
            scope=scope,
            evaluated_at=evaluated_at,
        )

    with pytest.raises(IdentitySignalExtractionBlocked, match="APPLICATION_TERM_MISSING"):
        extract_buyer_signal_facts_v1(
            snapshot=_snapshot(
                _signal_text(published_date="2026-08-10").replace("无刷电钻传动", "其他用途"),
                suffix="unscoped",
                captured_at=evaluated_at,
            ),
            candidate=fresh_candidate,
            identity=identity,
            scope=scope,
            evaluated_at=evaluated_at,
        )


def _commit_text_evidence(
    *,
    organization,
    binding,
    study,
    run,
    candidate,
    source_ref: str,
    evidence_level: str,
    text: str,
    now: datetime,
    ordinal: int,
    tmp_path,
):
    attempt = _reserve_fetch_ref(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
        source_ref=source_ref,
        attempt_ordinal=ordinal,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt, started_at=now)
    verifier = _FetchVerifier(binding=binding, study=study)
    payload = _fetch_snapshot_payload(
        attempt=attempt,
        run=run,
        binding=binding,
        study=study,
        verifier=verifier,
        captured_at=now,
        overrides={
            "evidence_level": evidence_level,
            "sanitized_text": text,
            "sanitized_text_hash": f"sha256:{hashlib.sha256(text.encode()).hexdigest()}",
        },
    )
    snapshot = SourceFetchSnapshotV1.model_validate_json(json.dumps(payload))
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / f"transfer-store-{ordinal}")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)
    return _commit_fetch(
        organization=organization,
        attempt=attempt,
        store=store,
        verifier=verifier,
        staged_result=staged_result,
    )


def _canonical_graph(slug: str, tmp_path):
    organization = _organization(slug)
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    runtime_binding = study.runtime_binding
    team = runtime_binding.team
    team.active_runtime_binding = runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    notice_ref = _source_ref(suffix="1", now=now)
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
        buyer_signal_type_hint="PUBLIC_RFQ",
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref, registry_ref),
    )
    _admission(organization, binding, max_source_fetches=5)
    origin = _commit_text_evidence(
        organization=organization,
        binding=binding,
        study=study,
        run=run,
        candidate=candidate,
        source_ref=notice_ref.source_ref,
        evidence_level="ORIGIN_FETCH_RECEIPT",
        text=_signal_text(
            published_date=notice_ref.published_at.astimezone(ZoneInfo("Asia/Shanghai"))
            .date()
            .isoformat()
        ),
        now=now,
        ordinal=1,
        tmp_path=tmp_path,
    )
    registry = _commit_text_evidence(
        organization=organization,
        binding=binding,
        study=study,
        run=run,
        candidate=candidate,
        source_ref=registry_ref.source_ref,
        evidence_level="REGISTRY_RECORD",
        text=_registry_text(),
        now=now,
        ordinal=2,
        tmp_path=tmp_path,
    )
    return organization, run, candidate, registry, origin


def test_django_port_applies_and_replays_only_canonical_verified_snapshots(tmp_path) -> None:
    organization, run, candidate, registry, origin = _canonical_graph(
        "canonical-identity-signal",
        tmp_path,
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "candidate_observation_id": candidate.id,
        "registry_evidence_snapshot_id": registry.id,
        "origin_evidence_snapshot_id": origin.id,
        "expected_run_query_hash": run.query_hash,
        "expected_candidate_hash": candidate.observation_hash,
        "expected_registry_snapshot_hash": registry.snapshot_hash,
        "expected_origin_snapshot_hash": origin.snapshot_hash,
    }

    preview = preview_canonical_identity_signal_application(**arguments)
    assert preview.status is CanonicalIdentitySignalStatusV1.READY
    assert preview.canonical_write_count == 0

    applied = apply_canonical_identity_signal_evidence(**arguments)
    assert applied.status is CanonicalIdentitySignalStatusV1.APPLIED
    assert applied.canonical_write_count == 5
    assert applied.provider_call_count == 0
    assert applied.model_call_count == 0
    assert applied.page_write_count == 0
    assert applied.send_count == 0
    assert LegalEntityIdentity.objects.filter(organization=organization).count() == 1
    assert BuyerSignalObservation.objects.filter(organization=organization).count() == 1
    candidate.refresh_from_db()
    assert candidate.resolved_identity_id is not None

    replayed = apply_canonical_identity_signal_evidence(**arguments)
    assert replayed.status is CanonicalIdentitySignalStatusV1.REPLAYED
    assert replayed.canonical_write_count == 0
    assert replayed.legal_entity_ref == applied.legal_entity_ref
    assert replayed.buyer_signal_ref == applied.buyer_signal_ref


def test_django_port_hash_mismatch_is_blocked_with_zero_writes(tmp_path) -> None:
    organization, run, candidate, registry, origin = _canonical_graph(
        "canonical-identity-signal-hash-block",
        tmp_path,
    )
    result = apply_canonical_identity_signal_evidence(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        registry_evidence_snapshot_id=registry.id,
        origin_evidence_snapshot_id=origin.id,
        expected_run_query_hash=run.query_hash,
        expected_candidate_hash=candidate.observation_hash,
        expected_registry_snapshot_hash="sha256:" + "f" * 64,
        expected_origin_snapshot_hash=origin.snapshot_hash,
    )

    assert result.status is CanonicalIdentitySignalStatusV1.BLOCKED
    assert result.reason_codes == ("CANONICAL_EXPECTED_HASH_MISMATCH",)
    assert result.canonical_write_count == 0
    assert LegalEntityIdentity.objects.filter(organization=organization).count() == 0
    assert BuyerSignalObservation.objects.filter(organization=organization).count() == 0
    assert SearchCandidateObservation.objects.get(id=candidate.id).resolved_identity_id is None


def test_django_port_rolls_back_identity_when_signal_application_conflicts(
    tmp_path,
    monkeypatch,
) -> None:
    organization, run, candidate, registry, origin = _canonical_graph(
        "canonical-identity-signal-savepoint-block",
        tmp_path,
    )

    def refuse_signal(**_kwargs):
        raise MarketResearchConflict("TEST_SIGNAL_CONFLICT")

    monkeypatch.setattr(
        "growth_runtime.live_research_identity_signal_django_port.record_buyer_signal",
        refuse_signal,
    )
    result = apply_canonical_identity_signal_evidence(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        registry_evidence_snapshot_id=registry.id,
        origin_evidence_snapshot_id=origin.id,
        expected_run_query_hash=run.query_hash,
        expected_candidate_hash=candidate.observation_hash,
        expected_registry_snapshot_hash=registry.snapshot_hash,
        expected_origin_snapshot_hash=origin.snapshot_hash,
    )

    assert result.status is CanonicalIdentitySignalStatusV1.BLOCKED
    assert result.reason_codes == ("CANONICAL_IDENTITY_SIGNAL_APPLICATION_CONFLICT",)
    assert result.canonical_write_count == 0
    assert LegalEntityIdentity.objects.filter(organization=organization).count() == 0
    assert BuyerSignalObservation.objects.filter(organization=organization).count() == 0
    assert SearchCandidateObservation.objects.get(id=candidate.id).resolved_identity_id is None


def test_django_port_refuses_noncanonical_unverified_registry_snapshot(tmp_path) -> None:
    organization, run, candidate, registry, origin = _canonical_graph(
        "canonical-identity-signal-unverified-block",
        tmp_path,
    )
    # An origin receipt cannot be relabelled as an official registry record by
    # choosing it for the registry argument, even when every hash is correct.
    result = preview_canonical_identity_signal_application(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        registry_evidence_snapshot_id=origin.id,
        origin_evidence_snapshot_id=registry.id,
        expected_run_query_hash=run.query_hash,
        expected_candidate_hash=candidate.observation_hash,
        expected_registry_snapshot_hash=origin.snapshot_hash,
        expected_origin_snapshot_hash=registry.snapshot_hash,
        evaluated_at=timezone.now() + timedelta(seconds=1),
    )

    assert result.status is CanonicalIdentitySignalStatusV1.BLOCKED
    assert result.reason_codes == ("CANONICAL_FETCH_VERIFIED_SNAPSHOT_REQUIRED",)
    assert result.canonical_write_count == 0
    assert LegalEntityIdentity.objects.filter(organization=organization).count() == 0
    assert BuyerSignalObservation.objects.filter(organization=organization).count() == 0
