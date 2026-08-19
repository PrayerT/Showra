"""研究来源目录（源池）测试。"""

from __future__ import annotations

import json

import pytest
from django.core.management import call_command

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
from providers.contracts import (
    DataAuthorizationBasis,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import (
    LiveEvidenceLevel,
    LiveSearchCapabilitiesV1,
    LiveSourceAccessMethod,
    LiveSourcePolicyV1,
)
from providers.registry import ProviderRegistry, RegistryPurpose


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


def _search_provider_registry_snapshot(
    *,
    provider_id: str = "generic-public-web-v1",
    provider_version: str = "adapter-v1",
    sealed: bool = True,
    purpose: RegistryPurpose = RegistryPurpose.LIVE_SHADOW_READ_ONLY,
    live_send_enabled: bool = False,
    execution_mode: ProviderExecutionMode = ProviderExecutionMode.LIVE,
):
    """Build a provider registry snapshot for one LIVE Shadow SEARCH provider."""

    policy = LiveSourcePolicyV1(
        source_id="dynamic-source",
        policy_version="policy-v1",
        access_method=LiveSourceAccessMethod.PUBLIC_WEB,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=False,
        terms_uri="https://example.test/terms",
        terms_content_hash=f"sha256:{'a' * 64}",
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("personal-contact-enrichment",),
        regions=("CN",),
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
        allowed_evidence_levels=(LiveEvidenceLevel.SEARCH_METADATA_HINT,),
    )
    capabilities = LiveSearchCapabilitiesV1(
        descriptor=ProviderDescriptor(
            provider_id=provider_id,
            provider_version=provider_version,
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ProviderExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(policy,),
        supports_fetch=False,
        customer_write_operations=False,
        response_receipt_key_id="test-search-receipt-key",
        response_receipt_key_version="v1",
    )

    class _Provider:
        def capabilities(self):
            return capabilities

        def search(self, query):  # pragma: no cover - binding-only test double
            raise NotImplementedError

        def verify_search_receipt(self, page):  # pragma: no cover - binding-only test double
            raise NotImplementedError

        def fetch(self, source):  # pragma: no cover - binding-only test double
            raise NotImplementedError

    registry = ProviderRegistry(
        execution_mode=execution_mode,
        live_send_enabled=live_send_enabled,
        purpose=purpose,
        network_policy_hash=(
            canonical_sha256({"contract_version": "test-network-policy-v1"})
            if purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY
            else None
        ),
    )
    registry.register_live_search(_Provider())
    if sealed:
        return registry.seal()
    return registry.snapshot()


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


@pytest.mark.django_db(transaction=True)
def test_tenant_directory_includes_only_provider_bound_admissions() -> None:
    from market_research.services import (
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-dynamic-directory")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    # 未绑定 Provider 前不能进入可执行租户目录。
    ids = list_research_source_ids(organization_id=str(organization.id))
    assert proposal.proposed_source_id not in ids

    bound = bind_research_source_provider(
        organization_id=str(organization.id),
        proposed_source_id=proposal.proposed_source_id,
        provider_id="generic-public-web-v1",
        provider_registry_snapshot=_search_provider_registry_snapshot(),
    )
    assert bound.provider_id == "generic-public-web-v1"

    ids = list_research_source_ids(organization_id=str(organization.id))
    assert proposal.proposed_source_id in ids
    entry = lookup_research_source(
        proposal.proposed_source_id,
        organization_id=str(organization.id),
    )
    assert entry.provider_id == "generic-public-web-v1"
    assert entry.access_method is LiveSourceAccessMethod.PUBLIC_WEB
    assert entry.official_or_authorized_interface is False


@pytest.mark.django_db(transaction=True)
def test_research_source_admission_rejects_hash_conflict() -> None:
    from market_research.services import (
        MarketResearchConflict,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-hash-conflict")
    first = record_research_source_admission(
        organization_id=str(organization.id),
        proposal=_proposal(),
    )
    assert first.proposed_source_id == "industry-directory-auto-parts"

    with pytest.raises(MarketResearchConflict, match="HASH_CONFLICT"):
        record_research_source_admission(
            organization_id=str(organization.id),
            proposal=_proposal(display_name="同名但不同内容"),
        )


@pytest.mark.django_db(transaction=True)
def test_research_source_provider_binding_is_immutable() -> None:
    from market_research.services import (
        MarketResearchConflict,
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-provider-rebind")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )
    bound = bind_research_source_provider(
        organization_id=str(organization.id),
        proposed_source_id=proposal.proposed_source_id,
        provider_id="provider-a-v1",
        provider_registry_snapshot=_search_provider_registry_snapshot(
            provider_id="provider-a-v1",
        ),
    )
    assert bound.provider_id == "provider-a-v1"

    with pytest.raises(MarketResearchConflict, match="ALREADY_BOUND"):
        bind_research_source_provider(
            organization_id=str(organization.id),
            proposed_source_id=proposal.proposed_source_id,
            provider_id="provider-b-v1",
            provider_registry_snapshot=_search_provider_registry_snapshot(
                provider_id="provider-b-v1",
            ),
        )


@pytest.mark.django_db(transaction=True)
def test_bind_research_source_provider_command() -> None:
    from market_research.models import ResearchSourceAdmission
    from market_research.services import record_research_source_admission
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-bind-command")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    call_command(
        "bind_research_source_provider",
        organization_id=str(organization.id),
        proposed_source_id=proposal.proposed_source_id,
        provider_id="generic-public-web-v1",
        registry_snapshot_json=_search_provider_registry_snapshot().model_dump_json(),
    )

    record = ResearchSourceAdmission.objects.get(organization=organization)
    assert record.provider_id == "generic-public-web-v1"


@pytest.mark.django_db(transaction=True)
def test_bind_research_source_provider_rejects_unknown_provider() -> None:
    from market_research.services import (
        MarketResearchConflict,
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-bind-unknown-provider")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    with pytest.raises(MarketResearchConflict, match="NOT_REGISTERED"):
        bind_research_source_provider(
            organization_id=str(organization.id),
            proposed_source_id=proposal.proposed_source_id,
            provider_id="unregistered-provider-v1",
            provider_registry_snapshot=_search_provider_registry_snapshot(
                provider_id="registered-provider-v1",
            ),
        )


@pytest.mark.django_db(transaction=True)
def test_bind_research_source_provider_rejects_unsealed_registry() -> None:
    from market_research.services import (
        MarketResearchConflict,
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-bind-unsealed")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    with pytest.raises(MarketResearchConflict, match="UNSEALED"):
        bind_research_source_provider(
            organization_id=str(organization.id),
            proposed_source_id=proposal.proposed_source_id,
            provider_id="generic-public-web-v1",
            provider_registry_snapshot=_search_provider_registry_snapshot(sealed=False),
        )


@pytest.mark.django_db(transaction=True)
def test_bind_research_source_provider_rejects_non_live_shadow_scope() -> None:
    from market_research.services import (
        MarketResearchConflict,
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-bind-wrong-scope")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )
    snapshot = _search_provider_registry_snapshot().model_copy(
        update={"registry_purpose": RegistryPurpose.EXECUTION}
    )

    with pytest.raises(MarketResearchConflict, match="SCOPE_INVALID"):
        bind_research_source_provider(
            organization_id=str(organization.id),
            proposed_source_id=proposal.proposed_source_id,
            provider_id="generic-public-web-v1",
            provider_registry_snapshot=snapshot,
        )


@pytest.mark.django_db(transaction=True)
def test_bind_research_source_provider_rejects_version_mismatch() -> None:
    from market_research.services import (
        MarketResearchConflict,
        bind_research_source_provider,
        record_research_source_admission,
    )
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-bind-version-mismatch")
    proposal = _proposal()
    record_research_source_admission(
        organization_id=str(organization.id),
        proposal=proposal,
    )

    with pytest.raises(MarketResearchConflict, match="VERSION_MISMATCH"):
        bind_research_source_provider(
            organization_id=str(organization.id),
            proposed_source_id=proposal.proposed_source_id,
            provider_id="generic-public-web-v1",
            provider_registry_snapshot=_search_provider_registry_snapshot(),
            provider_version="adapter-v2",
        )


@pytest.mark.django_db(transaction=True)
def test_record_research_source_admission_command() -> None:
    from market_research.models import ResearchSourceAdmission
    from tests.test_market_research_ledger import _organization

    organization = _organization("research-source-admission-command")
    proposal = _proposal()

    call_command(
        "record_research_source_admission",
        organization_id=str(organization.id),
        proposal_json=json.dumps(
            proposal.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
        ),
    )

    record = ResearchSourceAdmission.objects.get(organization=organization)
    assert record.proposed_source_id == proposal.proposed_source_id
    assert record.provider_id == ""
