"""Credential-free sealed authority for one Jiangsu name-only identifier lookup."""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, model_validator

from .contracts import ContentHash, Identifier, StrictProviderDTO, canonical_sha256
from .jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_JURISDICTION,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
)
from .jiangsu_registry_identifier_discovery import (
    JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID,
    JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION,
)

JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_ID = "jiangsu-public-credit-identifier-discovery"
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_DOCUMENT = {
    "schema_version": "showra.jiangsu-registry-identifier-provider-config.v1",
    "provider_id": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID,
    "provider_version": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION,
    "index_url": JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    "query_url": JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
    "http_methods": ["GET", "GET"],
    "request_count": 2,
    "query_fields": ["QYMC"],
    "registration_identifier_input_allowed": False,
    "redirects_allowed": False,
    "anonymous_session_cookie_scope": "PROCESS_MEMORY_ONLY",
    "raw_html_persisted": False,
    "customer_side_effect_count": 0,
}
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_HASH = canonical_sha256(
    JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_DOCUMENT
)
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_DOCUMENT = {
    "schema_version": "showra.jiangsu-registry-identifier-source-policy.v1",
    "source_id": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_ID,
    "jurisdictions": [JIANGSU_OFFICIAL_REGISTRY_JURISDICTION],
    "purpose": "registration-identifier-discovery",
    "authorization_basis": "PUBLIC_CORPORATE",
    "access_method": "OFFICIAL_PUBLIC_API",
    "requires_login": False,
    "requires_captcha": False,
    "persisted_personal_data": False,
    "allowed_evidence_levels": ["OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"],
    "qualification_grants": [],
    "semantic_grants": [],
}
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_HASH = canonical_sha256(
    JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_DOCUMENT
)
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_DOCUMENT = {
    "schema_version": "showra.jiangsu-registry-identifier-network-policy.v1",
    "scheme": "https",
    "host": "credit.jiangsu.gov.cn",
    "paths": [
        "/credit/credit/p/common/ucc/webIndex.do",
        "/credit/credit/p/common/ucc/webPageList.do",
    ],
    "methods": ["GET"],
    "max_requests_per_operation": 2,
    "redirects_allowed": False,
    "customer_write_operations": False,
}
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_HASH = canonical_sha256(
    JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_DOCUMENT
)


def _authority_payload(value: object) -> dict[str, object]:
    return {
        "schema_version": "showra.jiangsu-registry-identifier-authority.v1",
        "provider_id": value.provider_id,
        "provider_version": value.provider_version,
        "source_id": value.source_id,
        "jurisdiction": value.jurisdiction,
        "purpose": value.purpose,
        "provider_config_hash": value.provider_config_hash,
        "source_policy_hash": value.source_policy_hash,
        "network_policy_hash": value.network_policy_hash,
        "receipt_key_id": value.receipt_key_id,
        "receipt_key_version": value.receipt_key_version,
        "admitted_at": value.admitted_at,
        "expires_at": value.expires_at,
        "customer_side_effect_count": value.customer_side_effect_count,
        "customer_write_operations": value.customer_write_operations,
    }


class JiangsuRegistryIdentifierDiscoveryAuthorityV1(StrictProviderDTO):
    schema_version: Literal["showra.jiangsu-registry-identifier-authority.v1"] = (
        "showra.jiangsu-registry-identifier-authority.v1"
    )
    authority_ref: Identifier
    authority_hash: ContentHash
    provider_id: Literal["jiangsu-public-credit-identifier-discovery-v1"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID
    )
    provider_version: Literal["ucc-name-only-unique-table-v1"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION
    )
    source_id: Literal["jiangsu-public-credit-identifier-discovery"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_ID
    )
    jurisdiction: Literal["CN-JS"] = JIANGSU_OFFICIAL_REGISTRY_JURISDICTION
    purpose: Literal["registration-identifier-discovery"] = "registration-identifier-discovery"
    provider_config_hash: Literal[JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_HASH] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_HASH
    )
    source_policy_hash: Literal[JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_HASH] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_HASH
    )
    network_policy_hash: Literal[JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_HASH] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_HASH
    )
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    admitted_at: AwareDatetime
    expires_at: AwareDatetime
    customer_side_effect_count: Literal[0] = 0
    customer_write_operations: Literal[False] = False

    @model_validator(mode="after")
    def authority_is_bounded_and_hash_closed(
        self,
    ) -> JiangsuRegistryIdentifierDiscoveryAuthorityV1:
        if not self.admitted_at < self.expires_at:
            raise ValueError("identifier authority expiry must follow admission")
        if self.expires_at - self.admitted_at > timedelta(hours=24):
            raise ValueError("identifier authority lifetime cannot exceed 24 hours")
        expected_hash = canonical_sha256(_authority_payload(self))
        if self.authority_hash != expected_hash:
            raise ValueError("identifier authority hash mismatch")
        if self.authority_ref != f"jiangsu-identifier-authority:{expected_hash[7:]}":
            raise ValueError("identifier authority ref mismatch")
        return self


def build_jiangsu_registry_identifier_discovery_authority_v1(
    *,
    receipt_key_id: str,
    receipt_key_version: str,
    admitted_at,
    expires_at,
) -> JiangsuRegistryIdentifierDiscoveryAuthorityV1:
    values = {
        "provider_id": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID,
        "provider_version": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION,
        "source_id": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_ID,
        "jurisdiction": JIANGSU_OFFICIAL_REGISTRY_JURISDICTION,
        "purpose": "registration-identifier-discovery",
        "provider_config_hash": (JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_HASH),
        "source_policy_hash": JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_HASH,
        "network_policy_hash": (JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_HASH),
        "receipt_key_id": receipt_key_id,
        "receipt_key_version": receipt_key_version,
        "admitted_at": admitted_at,
        "expires_at": expires_at,
        "customer_side_effect_count": 0,
        "customer_write_operations": False,
    }
    authority_hash = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-identifier-authority.v1",
            **values,
        }
    )
    return JiangsuRegistryIdentifierDiscoveryAuthorityV1(
        authority_ref=f"jiangsu-identifier-authority:{authority_hash[7:]}",
        authority_hash=authority_hash,
        **values,
    )


__all__ = [
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_NETWORK_POLICY_HASH",
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_CONFIG_HASH",
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_ID",
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_SOURCE_POLICY_HASH",
    "JiangsuRegistryIdentifierDiscoveryAuthorityV1",
    "build_jiangsu_registry_identifier_discovery_authority_v1",
]
