"""确定性「研究来源目录」（源池）：获准搜索来源 + 行业覆盖 + 选择器。

AccountResearcher 应在 Mandate 内自主选择具体来源，而不是把某个来源硬编码进
发现链。本目录是「平台获准的只读搜索来源池」的唯一真源：每个来源带
source_type / access_method / authorization_basis / 行业覆盖标签；确定性服务据此
校验 Agent 的来源选择是否落在获准池内，并给出「某行业可用的来源」列表。

新增来源 = 在此登记一条条目（数据变更）+ 提供对应的 candidate factory 映射，
不改发现链代码。目录条目均为平台已获准的只读公开/授权商业来源，客户侧副作用为 0。
"""

from __future__ import annotations

from pydantic import Field, field_validator, model_validator

from providers.contracts import (
    DataAuthorizationBasis,
    Identifier,
    StrictProviderDTO,
    canonical_sha256,
)
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import LiveSourceAccessMethod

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


def lookup_research_source(source_id: str) -> ResearchSourceEntryV1:
    """按 source_id 查找目录条目；未登记即 fail-closed。"""

    try:
        return _SOURCE_BY_ID[source_id]
    except KeyError:
        raise KeyError(f"research source not admitted: {source_id}") from None


def list_research_source_ids() -> tuple[str, ...]:
    """返回目录中全部获准来源 id（稳定顺序）。"""

    return tuple(entry.source_id for entry in RESEARCH_SOURCE_DIRECTORY_V1)


def select_research_sources(
    *,
    industry: str | None = None,
    source_type: LiveAccountDiscoverySourceTypeV2 | None = None,
) -> tuple[ResearchSourceEntryV1, ...]:
    """按行业/来源类型从获准池选择来源。

    ``industry`` 为空时不按行业过滤；某来源 ``industries`` 为空元组表示覆盖全行业，
    匹配任意行业。``source_type`` 非空时要求该来源支持该来源类型。
    """

    selected: list[ResearchSourceEntryV1] = []
    for entry in RESEARCH_SOURCE_DIRECTORY_V1:
        if industry is not None and entry.industries and industry not in entry.industries:
            continue
        if source_type is not None and source_type not in entry.source_types:
            continue
        selected.append(entry)
    return tuple(selected)


__all__ = [
    "B2B_DIRECTORY_SOURCE_ID",
    "CNINFO_DISCLOSURE_SOURCE_ID",
    "DASHSCOPE_WEB_SEARCH_SOURCE_ID",
    "DOUBAO_WEB_SEARCH_SOURCE_ID",
    "JIANGSU_REGISTRY_SOURCE_ID",
    "RESEARCH_SOURCE_DIRECTORY_HASH",
    "RESEARCH_SOURCE_DIRECTORY_SCHEMA_V1",
    "RESEARCH_SOURCE_DIRECTORY_V1",
    "ResearchSourceEntryV1",
    "list_research_source_ids",
    "lookup_research_source",
    "select_research_sources",
]
