from __future__ import annotations

import pytest

from growth_runtime.downstream_target_contracts import DownstreamTargetRunInputV1
from growth_runtime.downstream_target_django_port import (
    evaluate_downstream_target_sync,
)
from market_research.models import B2bDirectoryEvidence, DownstreamMatchReceipt
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db

_SAMPLE = (
    "济南元懿液压设备有限公司 实名认证 企业认证 工商信息 0151-54196819\n"
    "主营产品： 液压维修,液压泵,液压马达,液压配件\n"
    "公司地址： 北徐花园18号楼\n"
    "联系方式 电话： 0151-54196819 传真： 0156-28769571 手机： 15169082723 "
    "QQ： 2412127800 邮箱： a@qq.com"
)


def _request(org_id, cand_id, now, *, verdict="DOWNSTREAM"):
    return DownstreamTargetRunInputV1(
        organization_id=str(org_id),
        candidate_observation_id=str(cand_id),
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        page_text=_SAMPLE,
        verdict=verdict,
        rationale="齿轮泵是粉末冶金件的典型下游应用。",
        model="qwen-plus",
        prompt_version="downstream-match.v1",
        produced_at=now,
    )


def test_django_port_qualifies_downstream_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port")
    result = evaluate_downstream_target_sync(_request(org.id, cand.id, now))

    assert result.decision == "QUALIFIED"
    assert result.reason_codes == ()
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0
    assert result.removed_contact_count == 3


def test_django_port_rejects_peer_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port-peer")
    result = evaluate_downstream_target_sync(_request(org.id, cand.id, now, verdict="PEER"))

    assert result.decision == "UNQUALIFIED"
    assert "NOT_DOWNSTREAM" in result.reason_codes


def test_django_port_is_idempotent_across_at_least_once_redelivery():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port-idem")
    request = _request(org.id, cand.id, now)

    first = evaluate_downstream_target_sync(request)
    second = evaluate_downstream_target_sync(request)

    # The committed result is returned verbatim; the ledger is not re-written.
    assert first.decision == second.decision == "QUALIFIED"
    assert first.evidence_ref == second.evidence_ref
    assert first.receipt_ref == second.receipt_ref
    assert first.removed_contact_count == second.removed_contact_count == 3
    assert B2bDirectoryEvidence.objects.count() == 1
    assert DownstreamMatchReceipt.objects.count() == 1
