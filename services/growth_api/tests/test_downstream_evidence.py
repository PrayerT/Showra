from __future__ import annotations

import hashlib

import pytest

from market_research.models import (
    B2bDirectoryEvidence,
    WebsiteAttributionEvidence,
)
from market_research.services import (
    MarketResearchQualificationError,
    record_b2b_directory_evidence,
    record_website_attribution_evidence,
)
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


def _hash(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


def test_records_b2b_directory_evidence() -> None:
    org, _run, cand, _evidence, _entity, now = _search_graph("b2b-evid")
    ev = record_b2b_directory_evidence(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        industry_tags=["齿轮泵", "液压泵", "液压配件"],
        public_contact=[{"kind": "LANDLINE", "value": "0151-54196819"}],
        profile_url="https://qiye.gongchang.com/jinanyy/",
        fetched_at=now,
        source_hash=_hash("b2b-1"),
        removed_contact_count=2,
    )
    assert ev.platform == "GONGCHANG"
    assert ev.personal_data_present is False
    assert ev.removed_contact_count == 2
    assert B2bDirectoryEvidence.objects.count() == 1


def test_b2b_rejects_unknown_platform() -> None:
    org, _run, cand, _evidence, _entity, now = _search_graph("b2b-evid-bad")
    with pytest.raises(MarketResearchQualificationError):
        record_b2b_directory_evidence(
            organization_id=org.id,
            candidate_observation_id=cand.id,
            platform="ALIBABA",
            company_name="某公司",
            industry_tags=[],
            public_contact=[],
            profile_url="https://example.test/",
            fetched_at=now,
            source_hash=_hash("b2b-2"),
        )


def test_records_website_attribution_evidence() -> None:
    org, _run, cand, _evidence, _entity, now = _search_graph("site-evid")
    ev = record_website_attribution_evidence(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        official_domain="example-tools.test",
        attribution_basis="SITE_SELF_DECLARATION",
        product_lines=["齿轮泵", "液压泵"],
        public_channels=[{"kind": "WEBSITE", "value": "https://example-tools.test/"}],
        fetched_at=now,
        source_hash=_hash("site-1"),
    )
    assert ev.attribution_basis == "SITE_SELF_DECLARATION"
    assert WebsiteAttributionEvidence.objects.count() == 1


def test_website_rejects_unknown_basis() -> None:
    org, _run, cand, _evidence, _entity, now = _search_graph("site-evid-bad")
    with pytest.raises(MarketResearchQualificationError):
        record_website_attribution_evidence(
            organization_id=org.id,
            candidate_observation_id=cand.id,
            official_domain="example.test",
            attribution_basis="DNS_WHOIS",
            product_lines=[],
            public_channels=[],
            fetched_at=now,
            source_hash=_hash("site-2"),
        )
