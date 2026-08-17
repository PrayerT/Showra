from __future__ import annotations

import hashlib

import httpx
import pytest

from market_research.b2b_directory_fetch import fetch_public_page
from market_research.models import B2bDirectoryEvidence
from market_research.services import record_b2b_directory_evidence_from_page
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db

_SAMPLE = (
    "济南元懿液压设备有限公司 实名认证 企业认证 工商信息 0151-54196819\n"
    "主营产品： 液压维修,液压泵,液压马达,液压配件\n"
    "公司地址： 北徐花园18号楼\n"
    "联系方式 电话： 0151-54196819 传真： 0156-28769571 手机： 15169082723 "
    "QQ： 2412127800 邮箱： a@qq.com"
)


def _hash(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


def test_fetch_public_page_returns_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>主营产品：液压泵</html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_public_page(client, "https://chanpin.gongchang.com/show/900576052/")
    assert result == "<html>主营产品：液压泵</html>"


def test_record_b2b_from_page_persists_parsed_evidence() -> None:
    org, _run, cand, _evidence, _entity, now = _search_graph("b2b-from-page")
    ev = record_b2b_directory_evidence_from_page(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        page_text=_SAMPLE,
        profile_url="https://qiye.gongchang.com/jinanyy/",
        fetched_at=now,
        source_hash=_hash("b2b-from-page"),
    )
    assert ev.industry_tags == ["液压维修", "液压泵", "液压马达", "液压配件"]
    assert ev.removed_contact_count == 3
    assert ev.personal_data_present is False
    assert B2bDirectoryEvidence.objects.count() == 1
