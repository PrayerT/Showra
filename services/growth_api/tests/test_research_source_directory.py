"""研究来源目录（源池）测试。"""

from __future__ import annotations

import pytest

from market_research.research_source_directory import (
    B2B_DIRECTORY_SOURCE_ID,
    CNINFO_DISCLOSURE_SOURCE_ID,
    DASHSCOPE_WEB_SEARCH_SOURCE_ID,
    DOUBAO_WEB_SEARCH_SOURCE_ID,
    JIANGSU_REGISTRY_SOURCE_ID,
    RESEARCH_SOURCE_DIRECTORY_HASH,
    RESEARCH_SOURCE_DIRECTORY_V1,
    ResearchSourceAdmissionDecisionV1,
    ResearchSourceProposalV1,
    ResearchSourceRegistryV1,
    admit_research_source_proposal,
    list_research_source_ids,
    lookup_research_source,
    select_research_sources,
)
from providers.contracts import DataAuthorizationBasis
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import LiveSourceAccessMethod


def test_directory_has_unique_admitted_sources() -> None:
    ids = [entry.source_id for entry in RESEARCH_SOURCE_DIRECTORY_V1]
    assert len(ids) == len(set(ids)) == 5
    assert set(ids) == {
        B2B_DIRECTORY_SOURCE_ID,
        CNINFO_DISCLOSURE_SOURCE_ID,
        DOUBAO_WEB_SEARCH_SOURCE_ID,
        DASHSCOPE_WEB_SEARCH_SOURCE_ID,
        JIANGSU_REGISTRY_SOURCE_ID,
    }


def test_directory_hash_is_content_hash() -> None:
    assert RESEARCH_SOURCE_DIRECTORY_HASH.startswith("sha256:")
    assert len(RESEARCH_SOURCE_DIRECTORY_HASH) == 71


def test_list_research_source_ids_stable_order() -> None:
    assert list_research_source_ids() == tuple(
        entry.source_id for entry in RESEARCH_SOURCE_DIRECTORY_V1
    )


def test_lookup_research_source_fail_closed_on_unknown() -> None:
    with pytest.raises(KeyError, match="not admitted"):
        lookup_research_source("not-a-real-source")


def test_b2b_entry_is_public_web_corporate() -> None:
    entry = lookup_research_source(B2B_DIRECTORY_SOURCE_ID)
    assert entry.access_method is LiveSourceAccessMethod.PUBLIC_WEB
    assert entry.authorization_basis is DataAuthorizationBasis.PUBLIC_CORPORATE
    assert entry.official_or_authorized_interface is False
    assert LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE in entry.source_types
    assert entry.industries  # B2B 黄页覆盖具体制造行业，非全行业通配


def test_cninfo_entry_is_official_disclosure() -> None:
    entry = lookup_research_source(CNINFO_DISCLOSURE_SOURCE_ID)
    assert entry.access_method is LiveSourceAccessMethod.OFFICIAL_PUBLIC_API
    assert entry.official_or_authorized_interface is True
    assert entry.industries == ()  # 上市/挂牌全行业通配
    assert LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE in entry.source_types


def test_whole_web_entries_are_authorized_commercial() -> None:
    for source_id in (DOUBAO_WEB_SEARCH_SOURCE_ID, DASHSCOPE_WEB_SEARCH_SOURCE_ID):
        entry = lookup_research_source(source_id)
        assert entry.access_method is LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API
        assert entry.authorization_basis is DataAuthorizationBasis.AUTHORIZED_COMMERCIAL
        assert entry.industries == ()  # 全网通配


def test_select_by_industry_covers_manufacturing() -> None:
    ids = {e.source_id for e in select_research_sources(industry="电动工具")}
    # B2B 黄页命中制造行业 + 全行业通配来源（CNInfo/Doubao/DashScope/江苏）。
    assert B2B_DIRECTORY_SOURCE_ID in ids
    assert CNINFO_DISCLOSURE_SOURCE_ID in ids
    assert DOUBAO_WEB_SEARCH_SOURCE_ID in ids
    assert DASHSCOPE_WEB_SEARCH_SOURCE_ID in ids
    assert JIANGSU_REGISTRY_SOURCE_ID in ids


def test_select_by_industry_outside_b2b_coverage() -> None:
    ids = {e.source_id for e in select_research_sources(industry="金融服务")}
    # B2B 黄页不覆盖金融，只剩全行业通配来源。
    assert B2B_DIRECTORY_SOURCE_ID not in ids
    assert CNINFO_DISCLOSURE_SOURCE_ID in ids
    assert DOUBAO_WEB_SEARCH_SOURCE_ID in ids


def test_select_by_source_type() -> None:
    ids = {
        e.source_id
        for e in select_research_sources(
            source_type=LiveAccountDiscoverySourceTypeV2.OFFICIAL_REGISTRY
        )
    }
    assert JIANGSU_REGISTRY_SOURCE_ID in ids
    assert DOUBAO_WEB_SEARCH_SOURCE_ID in ids
    assert DASHSCOPE_WEB_SEARCH_SOURCE_ID in ids
    assert B2B_DIRECTORY_SOURCE_ID not in ids
    assert CNINFO_DISCLOSURE_SOURCE_ID not in ids


def test_select_industry_and_type_intersection() -> None:
    ids = {
        e.source_id
        for e in select_research_sources(
            industry="粉末冶金",
            source_type=LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
        )
    }
    assert B2B_DIRECTORY_SOURCE_ID in ids
    assert DOUBAO_WEB_SEARCH_SOURCE_ID in ids
    assert CNINFO_DISCLOSURE_SOURCE_ID not in ids  # 不支持 OFFICIAL_WEBSITE

def _proposal(**overrides):
    fields = {
        "proposed_source_id": "industry-directory-auto-parts",
        "display_name": "汽车零部件行业目录",
        "source_type": LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
        "access_method": LiveSourceAccessMethod.PUBLIC_WEB,
        "industries": ("汽车零部件",),
        "regions": ("CN",),
        "terms_uri": "https://www.example.com/",
        "justification": "覆盖汽车零部件行业的下游制造商发现",
    }
    fields.update(overrides)
    return ResearchSourceProposalV1(**fields)


def test_admit_valid_public_web_proposal() -> None:
    result = admit_research_source_proposal(
        _proposal(),
        admitted_source_ids=frozenset({B2B_DIRECTORY_SOURCE_ID}),
    )
    assert result.decision is ResearchSourceAdmissionDecisionV1.ADMIT
    assert result.reason_codes == ()
    assert result.proposal is not None
    assert result.proposal.proposed_source_id == "industry-directory-auto-parts"


def test_admit_rejects_duplicate_source_id() -> None:
    result = admit_research_source_proposal(
        _proposal(proposed_source_id=B2B_DIRECTORY_SOURCE_ID),
        admitted_source_ids=frozenset({B2B_DIRECTORY_SOURCE_ID}),
    )
    assert result.decision is ResearchSourceAdmissionDecisionV1.REJECT
    assert "SOURCE_PROPOSAL_DUPLICATE" in result.reason_codes
    assert result.proposal is None


def test_admit_rejects_commercial_api_proposal() -> None:
    with pytest.raises(ValueError, match="platform credentials"):
        _proposal(access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API)


def test_proposal_rejects_empty_industries() -> None:
    with pytest.raises(ValueError):
        _proposal(industries=())


def test_proposal_rejects_unsafe_terms_uri() -> None:
    with pytest.raises(ValueError, match="public HTTPS origin"):
        _proposal(terms_uri="http://insecure.example.com/")


def test_proposal_rejects_personal_data_in_free_text() -> None:
    with pytest.raises(ValueError, match="personal data"):
        _proposal(justification="联系邮箱 test@example.com")


def test_registry_admits_and_dedups_proposals() -> None:
    registry = ResearchSourceRegistryV1()
    assert registry.known_source_ids() == frozenset(
        entry.source_id for entry in RESEARCH_SOURCE_DIRECTORY_V1
    )

    first = registry.admit(_proposal())
    assert first.decision is ResearchSourceAdmissionDecisionV1.ADMIT
    assert "industry-directory-auto-parts" in registry.known_source_ids()
    assert len(registry.proposed_sources()) == 1

    duplicate = registry.admit(_proposal())
    assert duplicate.decision is ResearchSourceAdmissionDecisionV1.REJECT
    assert len(registry.proposed_sources()) == 1

@pytest.mark.django_db(transaction=True)
def test_record_research_source_admission_persists_and_is_idempotent() -> None:
    from market_research.models import ResearchSourceAdmission
    from market_research.services import record_research_source_admission
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-admission")
    proposal = _proposal()

    first = record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )
    second = record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    assert first.id == second.id
    assert ResearchSourceAdmission.objects.filter(organization=organization).count() == 1
    record = ResearchSourceAdmission.objects.get(organization=organization)
    assert record.proposed_source_id == "industry-directory-auto-parts"
    assert record.source_type == "OFFICIAL_WEBSITE"
    assert record.access_method == "PUBLIC_WEB"
    assert record.industries == ["汽车零部件"]
    assert record.customer_side_effects is False


