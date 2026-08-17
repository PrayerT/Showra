from __future__ import annotations

import hashlib

import pytest

from market_research.downstream_target_qualification import TargetAccountDecision
from market_research.models import B2bDirectoryEvidence, DownstreamMatchReceipt
from market_research.services import run_downstream_target_chain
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


def _args(org, cand, now, *, verdict="DOWNSTREAM"):
    return dict(
        organization_id=org,
        candidate_observation_id=cand,
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        page_text=_SAMPLE,
        profile_url="https://qiye.gongchang.com/jinanyy/",
        fetched_at=now,
        source_hash=_hash("chain-1"),
        verdict=verdict,
        rationale="齿轮泵是粉末冶金件的典型下游应用。",
        model="qwen-plus",
        model_version="v1",
        prompt_version="downstream-match.v1",
        receipt_hash=_hash("chain-receipt"),
    )


def test_chain_qualifies_downstream_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("chain-ok")
    evidence, receipt, decision, reasons = run_downstream_target_chain(
        **_args(org.id, cand.id, now)
    )

    assert decision is TargetAccountDecision.QUALIFIED
    assert reasons == ()
    # 复取证据 + 匹配 receipt 都已落账，个人数据已脱敏
    assert B2bDirectoryEvidence.objects.count() == 1
    assert DownstreamMatchReceipt.objects.count() == 1
    assert evidence.removed_contact_count == 3
    assert evidence.personal_data_present is False


def test_chain_rejects_peer_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("chain-peer")
    _evidence, _receipt, decision, reasons = run_downstream_target_chain(
        **_args(org.id, cand.id, now, verdict="PEER")
    )

    assert decision is TargetAccountDecision.UNQUALIFIED
    assert "NOT_DOWNSTREAM" in reasons
