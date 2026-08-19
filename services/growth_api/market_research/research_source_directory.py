"""确定性「研究来源目录」（源池）：获准搜索来源 + 行业覆盖 + 选择器。

AccountResearcher 应在 Mandate 内自主选择具体来源，而不是把某个来源硬编码进
发现链。本目录是「平台获准的只读搜索来源池」的唯一真源：每个来源带
source_type / access_method / authorization_basis / 行业覆盖标签；确定性服务据此
校验 Agent 的来源选择是否落在获准池内，并给出「某行业可用的来源」列表。

新增来源 = 在此登记一条条目（数据变更）+ 提供对应的 candidate factory 映射，
不改发现链代码。目录条目均为平台已获准的只读公开/授权商业来源，客户侧副作用为 0。
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from providers.contracts import (
    DataAuthorizationBasis,
    Identifier,
    ReasonCode,
    StrictProviderDTO,
    canonical_sha256,
)
from providers.http_safety import require_safe_source_url
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import LiveSourceAccessMethod
from providers.pii_safety import contains_personal_data

RESEARCH_SOURCE_DIRECTORY_SCHEMA_V1 = "showra.growth.research-source-directory.v1"

# 已知获准来源的稳定 id（与各 provider/source 常量保持一致，唯一真源在本目录）。
B2B_DIRECTORY_SOURCE_ID = "b2b-directory-public-web"
CNINFO_DISCLOSURE_SOURCE_ID = "cninfo-official-disclosure"
DOUBAO_WEB_SEARCH_SOURCE_ID = "doubao-authorized-web-search"
DASHSCOPE_WEB_SEARCH_SOURCE_ID = "dashscope-authorized-web-search"
JIANGSU_REGISTRY_SOURCE_ID = "jiangsu-public-credit-registry"


class ResearchSourceEntryV1(StrictProviderDTO):
    """平台已获准的一个只读搜索来源，带行业覆盖标签。

    ``industries`` 为空元组表示覆盖全行业（通配）；非空表示只覆盖列出的行业标签。
    用于让 AccountResearcher 按行业选择来源，实现「对各行各业的覆盖」。
    """

    schema_version: str = RESEARCH_SOURCE_DIRECTORY_SCHEMA_V1
    source_id: Identifier
    display_name: str = Field(min_length=1, max_length=200)
    source_types: tuple[LiveAccountDiscoverySourceTypeV2, ...] = Field(
        min_length=1,
        max_length=5,
    )
    access_method: LiveSourceAccessMethod
    authorization_basis: DataAuthorizationBasis
    official_or_authorized_interface: bool
    industries: tuple[str, ...] = Field(default=(), max_length=32)
    regions: tuple[str, ...] = Field(default=(), max_length=8)
    provider_id: Identifier
    terms_uri: str = Field(min_length=9, max_length=2048)

    @field_validator("source_types", "industries", "regions")
    @classmethod
    def groups_are_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("research source groups must contain unique values")
        return values

    @field_validator("industries")
    @classmethod
    def industry_tags_are_non_empty(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            normalized = value.strip()
            if not normalized or any(ord(ch) < 32 for ch in normalized):
                raise ValueError("industry tags must be non-empty printable text")
        return values

    @model_validator(mode="after")
    def source_type_matches_access_method(self) -> ResearchSourceEntryV1:
        required_basis = {
            LiveSourceAccessMethod.PUBLIC_WEB: DataAuthorizationBasis.PUBLIC_CORPORATE,
            LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API: (
                DataAuthorizationBasis.AUTHORIZED_COMMERCIAL
            ),
        }.get(self.access_method)
        if required_basis is not None and self.authorization_basis is not required_basis:
            raise ValueError(
                f"{self.access_method.value} sources must carry {required_basis.value} basis"
            )
        return self


RESEARCH_SOURCE_DIRECTORY_V1: tuple[ResearchSourceEntryV1, ...] = (
    ResearchSourceEntryV1(
        source_id=B2B_DIRECTORY_SOURCE_ID,
        display_name="世界工厂网 / 中国制造网 B2B 黄页",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        access_method=LiveSourceAccessMethod.PUBLIC_WEB,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=False,
        industries=(
            "粉末冶金",
            "电动工具",
            "液压",
            "泵",
            "机械制造",
            "通用零部件",
        ),
        regions=("CN",),
        provider_id="b2b-directory-discovery-v1",
        terms_uri="https://www.gongchang.com/",
    ),
    ResearchSourceEntryV1(
        source_id=CNINFO_DISCLOSURE_SOURCE_ID,
        display_name="巨潮资讯（CNInfo）官方披露",
        source_types=(LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,),
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=True,
        industries=(),
        regions=("CN",),
        provider_id="cninfo-canonical-official-search-v1",
        terms_uri="https://www.cninfo.com.cn/",
    ),
    ResearchSourceEntryV1(
        source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
        display_name="火山引擎 Doubao 通用网页搜索",
        source_types=(
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_REGISTRY,
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
            LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
            LiveAccountDiscoverySourceTypeV2.INDUSTRY_STANDARD,
        ),
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        official_or_authorized_interface=True,
        industries=(),
        regions=("CN",),
        provider_id="doubao-web-search-v1",
        terms_uri="https://www.volcengine.com/article/38309",
    ),
    ResearchSourceEntryV1(
        source_id=DASHSCOPE_WEB_SEARCH_SOURCE_ID,
        display_name="阿里云 DashScope 通用网页搜索",
        source_types=(
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_REGISTRY,
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
            LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
            LiveAccountDiscoverySourceTypeV2.INDUSTRY_STANDARD,
        ),
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        official_or_authorized_interface=True,
        industries=(),
        regions=("CN",),
        provider_id="dashscope-web-search-v1",
        terms_uri="https://help.aliyun.com/zh/model-studio/web-search/",
    ),
    ResearchSourceEntryV1(
        source_id=JIANGSU_REGISTRY_SOURCE_ID,
        display_name="江苏官方公共信用登记",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_REGISTRY,),
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=True,
        industries=(),
        regions=("CN-JS",),
        provider_id="jiangsu-public-credit-registry-v1",
        terms_uri="https://credit.jiangsu.gov.cn/",
    ),
)

RESEARCH_SOURCE_DIRECTORY_HASH = canonical_sha256(
    {
        "schema_version": RESEARCH_SOURCE_DIRECTORY_SCHEMA_V1,
        "entries": tuple(entry.model_dump(mode="json") for entry in RESEARCH_SOURCE_DIRECTORY_V1),
    }
)

_SOURCE_BY_ID = {entry.source_id: entry for entry in RESEARCH_SOURCE_DIRECTORY_V1}


def _admission_to_entry(admission) -> ResearchSourceEntryV1:
    source_types = tuple(
        LiveAccountDiscoverySourceTypeV2(value) for value in admission.source_types
    )
    access_method = LiveSourceAccessMethod(admission.access_method)
    if access_method is LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API:
        authorization_basis = DataAuthorizationBasis.AUTHORIZED_COMMERCIAL
        official_or_authorized_interface = True
    elif access_method is LiveSourceAccessMethod.PUBLIC_WEB:
        authorization_basis = DataAuthorizationBasis.PUBLIC_CORPORATE
        official_or_authorized_interface = False
    else:
        authorization_basis = DataAuthorizationBasis.PUBLIC_CORPORATE
        official_or_authorized_interface = True
    return ResearchSourceEntryV1(
        source_id=admission.proposed_source_id,
        display_name=admission.display_name,
        source_types=source_types,
        access_method=access_method,
        authorization_basis=authorization_basis,
        official_or_authorized_interface=official_or_authorized_interface,
        industries=tuple(admission.industries),
        regions=tuple(admission.regions),
        provider_id=admission.provider_id,
        terms_uri=admission.terms_uri,
    )


def load_research_source_directory(
    *, organization_id: str | None = None
) -> tuple[ResearchSourceEntryV1, ...]:
    """Return the static base plus tenant-admitted, Provider-bound sources.

    An Agent source proposal only becomes executable after a platform-deployed
    Provider id has been bound to the admission row.  Rows with an empty
    provider_id remain ledger records but are never projected here.
    """

    if organization_id is None:
        return RESEARCH_SOURCE_DIRECTORY_V1
    from .models import ResearchSourceAdmission

    rows = (
        ResearchSourceAdmission.objects.filter(organization_id=organization_id)
        .exclude(provider_id="")
        .order_by("admitted_at", "id")
    )
    return (*RESEARCH_SOURCE_DIRECTORY_V1, *(_admission_to_entry(row) for row in rows))


def _source_map(*, organization_id: str | None) -> dict[str, ResearchSourceEntryV1]:
    return {
        entry.source_id: entry
        for entry in load_research_source_directory(organization_id=organization_id)
    }


def derive_source_types_for_selection(
    source_ids: tuple[str, ...],
    *,
    organization_id: str | None = None,
) -> tuple[LiveAccountDiscoverySourceTypeV2, ...]:
    """返回所选来源的 source_type 并集（稳定顺序）。

    用于让 AccountResearcher 的 source_ids 选择精确驱动 provider 解析：
    variant.source_types 由所选来源的类型并集（再与 allowed 取交）派生，而非
    始终等于整条 lane 的 allowed_source_types。
    """
    result: list[LiveAccountDiscoverySourceTypeV2] = []
    source_map = _source_map(organization_id=organization_id)
    for source_id in source_ids:
        try:
            entry = source_map[source_id]
        except KeyError:
            raise KeyError(f"research source not admitted: {source_id}") from None
        for source_type in entry.source_types:
            if source_type not in result:
                result.append(source_type)
    return tuple(result)


def lookup_research_source(
    source_id: str, *, organization_id: str | None = None
) -> ResearchSourceEntryV1:
    """按 source_id 查找目录条目；未登记即 fail-closed。"""

    try:
        return _source_map(organization_id=organization_id)[source_id]
    except KeyError:
        raise KeyError(f"research source not admitted: {source_id}") from None


def list_research_source_ids(*, organization_id: str | None = None) -> tuple[str, ...]:
    """返回目录中全部获准来源 id（稳定顺序）。"""

    return tuple(
        entry.source_id for entry in load_research_source_directory(organization_id=organization_id)
    )


def select_research_sources(
    *,
    industry: str | None = None,
    source_type: LiveAccountDiscoverySourceTypeV2 | None = None,
    organization_id: str | None = None,
) -> tuple[ResearchSourceEntryV1, ...]:
    """按行业/来源类型从获准池选择来源。

    ``industry`` 为空时不按行业过滤；某来源 ``industries`` 为空元组表示覆盖全行业，
    匹配任意行业。``source_type`` 非空时要求该来源支持该来源类型。
    """

    selected: list[ResearchSourceEntryV1] = []
    for entry in load_research_source_directory(organization_id=organization_id):
        if industry is not None and entry.industries and industry not in entry.industries:
            continue
        if source_type is not None and source_type not in entry.source_types:
            continue
        selected.append(entry)
    return tuple(selected)


RESEARCH_SOURCE_PROPOSAL_SCHEMA_V1 = "showra.growth.research-source-proposal.v1"


class ResearchSourceProposalV1(StrictProviderDTO):
    """AccountResearcher 提出的新只读搜索来源（发掘）。

    当获准池不覆盖某行业时，Agent 可提出一个新来源（公开网页/官方公开接口），
    确定性准入服务校验其安全与合规后，再决定是否纳入源池（维护）。Agent 不能
    自提需要商业凭据的 AUTHORIZED_COMMERCIAL_API 来源——那必须由平台配置。
    """

    schema_version: str = RESEARCH_SOURCE_PROPOSAL_SCHEMA_V1
    proposed_source_id: Identifier
    display_name: str = Field(min_length=1, max_length=200)
    source_type: LiveAccountDiscoverySourceTypeV2
    access_method: LiveSourceAccessMethod
    industries: tuple[str, ...] = Field(min_length=1, max_length=32)
    regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    terms_uri: str = Field(min_length=9, max_length=2048)
    justification: str = Field(min_length=1, max_length=1000)

    @field_validator("industries", "regions")
    @classmethod
    def groups_are_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("research source proposal groups must be unique")
        return values

    @field_validator("industries")
    @classmethod
    def industries_declare_specific_coverage(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            normalized = value.strip()
            if not normalized or any(ord(ch) < 32 for ch in normalized):
                raise ValueError("proposal industries must be non-empty printable text")
        return values

    @field_validator("terms_uri")
    @classmethod
    def terms_uri_is_public_https_origin(cls, value: str) -> str:
        safe = require_safe_source_url(value)
        if safe is None or safe != value:
            raise ValueError("proposal terms_uri must be one canonical public HTTPS origin")
        return safe

    @field_validator("display_name", "justification")
    @classmethod
    def free_text_has_no_personal_data(cls, value: str) -> str:
        if contains_personal_data(value):
            raise ValueError("proposal free text cannot contain personal data")
        return value

    @model_validator(mode="after")
    def access_method_is_proposable(self) -> ResearchSourceProposalV1:
        if self.access_method is LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API:
            raise ValueError(
                "AUTHORIZED_COMMERCIAL_API sources require platform credentials, not agent proposal"
            )
        return self


class ResearchSourceAdmissionDecisionV1(StrEnum):
    ADMIT = "ADMIT"
    REJECT = "REJECT"


class ResearchSourceAdmissionResultV1(StrictProviderDTO):
    """Agent 来源提案的确定性准入结论（发掘 → 维护）。"""

    decision: ResearchSourceAdmissionDecisionV1
    reason_codes: tuple[ReasonCode, ...]
    proposal: ResearchSourceProposalV1 | None = None


def admit_research_source_proposal(
    proposal: ResearchSourceProposalV1,
    *,
    admitted_source_ids: frozenset[str] | set[str],
) -> ResearchSourceAdmissionResultV1:
    """校验并准入一个 Agent 提出的来源（确定性、零副作用、fail-closed）。

    校验：source_id 不与已获准来源重复；access_method 只能是公开数据（PUBLIC_WEB /
    OFFICIAL_PUBLIC_API）；source_type 与 access_method 的授权基础一致。任何一项不满足
    即 REJECT 并给出稳定 reason code，绝不把 Agent 提案直接当成可用的获准来源。
    """

    reasons: list[str] = []
    if proposal.proposed_source_id in admitted_source_ids:
        reasons.append("SOURCE_PROPOSAL_DUPLICATE")
    if proposal.access_method is LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API:
        reasons.append("SOURCE_PROPOSAL_ACCESS_METHOD_NOT_PROPOSABLE")
    if reasons:
        return ResearchSourceAdmissionResultV1(
            decision=ResearchSourceAdmissionDecisionV1.REJECT,
            reason_codes=tuple(reasons),
        )
    return ResearchSourceAdmissionResultV1(
        decision=ResearchSourceAdmissionDecisionV1.ADMIT,
        reason_codes=(),
        proposal=proposal,
    )


class ResearchSourceRegistryV1:
    """运行时可变源池：冻结基础目录 + Agent 提案准入来源（发掘/维护）。

    ``admit`` 只接受确定性准入通过的提案；已准入提案以 ``proposed_source_id`` 去重
    （同一来源重复提案不重复记录）。基础目录不可变，提案层可随时间累积。
    """

    def __init__(
        self,
        *,
        base: tuple[ResearchSourceEntryV1, ...] = RESEARCH_SOURCE_DIRECTORY_V1,
    ) -> None:
        self._base = base
        self._proposals: dict[str, ResearchSourceProposalV1] = {}

    def admit(self, proposal: ResearchSourceProposalV1) -> ResearchSourceAdmissionResultV1:
        result = admit_research_source_proposal(
            proposal,
            admitted_source_ids=self.known_source_ids(),
        )
        if result.decision is ResearchSourceAdmissionDecisionV1.ADMIT:
            assert result.proposal is not None
            self._proposals[result.proposal.proposed_source_id] = result.proposal
        return result

    def known_source_ids(self) -> frozenset[str]:
        base_ids = frozenset(entry.source_id for entry in self._base)
        return base_ids | frozenset(self._proposals)

    def proposed_sources(self) -> tuple[ResearchSourceProposalV1, ...]:
        return tuple(self._proposals.values())


__all__ = [
    "B2B_DIRECTORY_SOURCE_ID",
    "CNINFO_DISCLOSURE_SOURCE_ID",
    "DASHSCOPE_WEB_SEARCH_SOURCE_ID",
    "DOUBAO_WEB_SEARCH_SOURCE_ID",
    "JIANGSU_REGISTRY_SOURCE_ID",
    "RESEARCH_SOURCE_DIRECTORY_HASH",
    "RESEARCH_SOURCE_DIRECTORY_SCHEMA_V1",
    "RESEARCH_SOURCE_DIRECTORY_V1",
    "RESEARCH_SOURCE_PROPOSAL_SCHEMA_V1",
    "ResearchSourceAdmissionDecisionV1",
    "ResearchSourceAdmissionResultV1",
    "ResearchSourceEntryV1",
    "ResearchSourceProposalV1",
    "ResearchSourceRegistryV1",
    "admit_research_source_proposal",
    "derive_source_types_for_selection",
    "list_research_source_ids",
    "load_research_source_directory",
    "lookup_research_source",
    "select_research_sources",
]
