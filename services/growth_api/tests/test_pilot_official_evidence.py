from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from growth_runtime.pilot_account_discovery import PilotOfficialEvidenceTarget
from growth_runtime.pilot_official_evidence import (
    PilotOfficialEvidenceError,
    _matching_page_texts,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.source_verifier_contracts import (
    SourceVerifierEvidenceStatusV3,
    SourceVerifierQualificationPredicateV3,
)
from providers.contracts import canonical_sha256
from providers.live_source_fetch_contracts import (
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_public_document import OfficialPublicDocumentProvider

NOW = datetime(2026, 8, 10, 9, 0, tzinfo=UTC)
OFFICIAL_URL = "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"


def _pdf(*page_texts: str) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _provider(raw_pdf: bytes) -> OfficialPublicDocumentProvider:
    return OfficialPublicDocumentProvider(
        provider_id="official-public-document-v2",
        origin_source_id="official-public-documents",
        terms_uri="https://static.cninfo.com.cn/terms/",
        terms_content_hash=f"sha256:{'1' * 64}",
        source_policy_version="pilot-official-pdf-policy-v1",
        source_policy_hash=f"sha256:{'2' * 64}",
        network_policy_version="pilot-read-only-egress-v1",
        network_policy_hash=f"sha256:{'3' * 64}",
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=(
            SourceFetchRoutePolicyV2(
                host="static.cninfo.com.cn",
                allowed_path_prefixes=("/finalpage/",),
                allowed_query_keys=(),
            ),
        ),
        receipt_hmac_key=b"pilot-official-document-receipt-key-32bytes",
        receipt_key_id="pilot-official-document-key",
        receipt_key_version="v1",
        max_pdf_pages=10,
        max_projection_pages=10,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=raw_pdf,
            )
        ),
        now=lambda: NOW,
    )


def _target() -> PilotOfficialEvidenceTarget:
    locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": OFFICIAL_URL,
        }
    )
    return PilotOfficialEvidenceTarget(
        candidate_ref=f"dashcandidate:{'a' * 64}",
        legal_name_hint="湖南美湖智造股份有限公司",
        issuer_name_hint=None,
        source_uri=OFFICIAL_URL,
        source_host="static.cninfo.com.cn",
        source_document_hash=f"sha256:{'4' * 64}",
        source_locator_hash=locator_hash,
        discovery_provider_id="dashscope-web-search-v1",
        discovery_provider_kind="AI_WEB_SEARCH",
        discovery_provider_version="dashscope-web-search-provider-v1",
        discovery_query_hash=f"sha256:{'6' * 64}",
        discovery_receipt_ref="dashscope-search-receipt:pilot",
        discovery_receipt_hash=f"sha256:{'7' * 64}",
        discovery_result_set_hash=f"sha256:{'8' * 64}",
        discovery_prompt_hash=f"sha256:{'9' * 64}",
        discovery_query_plan_ref="account-discovery-query-plan:pilot",
        discovery_query_plan_hash="c" * 64,
        discovery_query_plan_artifact_ref="agent-artifact:pilot-query-plan",
        discovery_query_plan_artifact_hash="d" * 64,
        discovery_variant_id="query-variant:official-filing",
        discovery_source_ref=f"dashdoc:{'b' * 64}",
    )


def test_fetch_builds_receipt_and_route_verified_status_free_v3_index() -> None:
    raw_pdf = _pdf(
        "Company mass produces oil pump products.",
        "The company purchases major raw materials including inner and outer rotors.",
    )
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=("inner and outer rotors",),
        application_terms=("oil pump",),
    )
    # The generic marker list is Chinese; use an explicit bilingual purchase
    # selector for this ASCII PDF fixture.
    queries = tuple(
        item.model_copy(update={"term_groups": (("purchases",), ("inner and outer rotors",))})
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
        else item
        for item in queries
    )
    with _provider(raw_pdf) as provider:
        bundle = fetch_pilot_official_evidence_v1(
            _target(),
            provider=provider,
            queries=queries,
            verified_at=NOW,
        )

    assert bundle.provider_receipt_verified is True
    assert bundle.official_route_verified is True
    assert bundle.candidate_identity_status == "UNVERIFIED"
    assert bundle.source_fetch_provider_call_count == 1
    assert bundle.model_call_count == 0
    assert len(bundle.citations) == 1
    populated = [entry for entry in bundle.evidence_index.predicate_evidence if entry.evidence]
    assert {entry.predicate for entry in populated} == {
        SourceVerifierQualificationPredicateV3.DIRECT_ACCOUNT_ROLE,
        SourceVerifierQualificationPredicateV3.MAKE_OR_BUY,
    }
    assert all(
        entry.evidence_status is SourceVerifierEvidenceStatusV3.UNKNOWN
        for entry in bundle.evidence_index.predicate_evidence
    )
    make_or_buy = next(
        item
        for item in populated
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    assert "purchases major raw materials" in (
        make_or_buy.evidence[0].official_excerpt.excerpt_text
    )
    assert make_or_buy.evidence[0].fetch_receipt_verified is True
    active_signal = next(
        item
        for item in bundle.evidence_index.predicate_evidence
        if item.predicate is SourceVerifierQualificationPredicateV3.ACTIVE_BUYER_SIGNAL
    )
    freshness = next(
        item
        for item in bundle.evidence_index.predicate_evidence
        if item.predicate is SourceVerifierQualificationPredicateV3.SIGNAL_FRESHNESS
    )
    assert active_signal.evidence_status is SourceVerifierEvidenceStatusV3.UNKNOWN
    assert active_signal.evidence == ()
    assert freshness.evidence_status is SourceVerifierEvidenceStatusV3.UNKNOWN
    assert freshness.evidence == ()
    assert bundle.qualification_grant_count == 0
    assert bundle.journey_write_count == 0
    assert bundle.external_send_count == 0


def test_make_or_buy_selector_accepts_only_bounded_catalog_cjk_suffix_alias() -> None:
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=("粉末冶金内外转子",),
        application_terms=("油泵",),
    )
    make_or_buy = next(
        item
        for item in queries
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )

    assert make_or_buy.term_groups == (
        ("采购", "购入", "主要原材料", "外购"),
        ("粉末冶金内外转子", "内外转子"),
    )

    english = build_real_buyer_evidence_queries_v1(
        product_terms=("sintered-pump-rotors",),
        application_terms=("oil pump",),
    )
    english_make_or_buy = next(
        item
        for item in english
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    assert english_make_or_buy.term_groups[1] == ("sintered-pump-rotors",)


def test_make_or_buy_selector_preserves_eight_original_terms_with_bounded_aliases() -> None:
    product_terms = (
        "粉末冶金内外转子",
        "精密烧结齿轮组件",
        "汽车动力传动零件",
        "工业液压执行部件",
        "高强耐磨结构组件",
        "低噪容积泵转子",
        "新能源热管理部件",
        "智能装备传动组件",
    )
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=product_terms,
        application_terms=("油泵",),
    )
    make_or_buy = next(
        item
        for item in queries
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    product_or_group = make_or_buy.term_groups[1]

    assert len(product_or_group) == 12
    assert set(product_terms).issubset(product_or_group)
    assert "内外转子" in product_or_group


def test_make_or_buy_suffix_alias_must_share_a_page_with_procurement_marker() -> None:
    query = next(
        item
        for item in build_real_buyer_evidence_queries_v1(
            product_terms=("粉末冶金内外转子",),
            application_terms=("油泵",),
        )
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
    )
    matching_page = "公司采购的主要原材料包括内外转子。"
    unrelated_page = "公司持续扩大油泵产品生产。"
    combined = matching_page + unrelated_page
    snapshot = SimpleNamespace(
        sanitized_text=combined,
        text_spans=(
            SimpleNamespace(
                start_char_offset=0,
                end_char_offset=len(matching_page),
                page_number=21,
            ),
            SimpleNamespace(
                start_char_offset=len(matching_page),
                end_char_offset=len(combined),
                page_number=22,
            ),
        ),
    )
    assert _matching_page_texts(snapshot, query) == ((21, matching_page),)

    split_text = "公司采购主要原材料。内外转子用于油泵。"
    split_at = split_text.index("内外转子")
    split_snapshot = SimpleNamespace(
        sanitized_text=split_text,
        text_spans=(
            SimpleNamespace(
                start_char_offset=0,
                end_char_offset=split_at,
                page_number=20,
            ),
            SimpleNamespace(
                start_char_offset=split_at,
                end_char_offset=len(split_text),
                page_number=21,
            ),
        ),
    )
    assert _matching_page_texts(split_snapshot, query) == ()


def test_buyer_evidence_query_rejects_more_than_agent_plan_term_limit() -> None:
    with pytest.raises(PilotOfficialEvidenceError) as exc_info:
        build_real_buyer_evidence_queries_v1(
            product_terms=tuple(f"product-{index}" for index in range(9)),
            application_terms=("oil pump",),
        )

    assert exc_info.value.reason_code == "PILOT_BUYER_EVIDENCE_TERMS_OUT_OF_BOUNDS"


def test_no_matching_excerpt_returns_empty_index_without_inventing_evidence() -> None:
    with _provider(_pdf("Unrelated public disclosure.")) as provider:
        bundle = fetch_pilot_official_evidence_v1(
            _target(),
            provider=provider,
            queries=build_real_buyer_evidence_queries_v1(
                product_terms=("inner and outer rotors",),
                application_terms=("oil pump",),
            ),
            verified_at=NOW,
        )

    assert bundle.citations == ()
    assert all(not entry.evidence for entry in bundle.evidence_index.predicate_evidence)
    assert bundle.evidence_index.reason_codes == ("NO_MATCHING_OFFICIAL_EXCERPT",)
