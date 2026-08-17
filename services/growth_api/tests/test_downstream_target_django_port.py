from __future__ import annotations

import pytest

from growth_runtime.downstream_target_contracts import (
    DownstreamTargetEvaluateInputV1,
    DownstreamTargetFetchResultV1,
    DownstreamTargetMatchResultV1,
    DownstreamTargetRunInputV1,
    PublicContactChannelV1,
)
from growth_runtime.downstream_target_django_port import (
    evaluate_downstream_target_sync,
    fetch_downstream_target_sync,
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


def _run_input(org_id, cand_id, now):
    return DownstreamTargetRunInputV1(
        organization_id=str(org_id),
        candidate_observation_id=str(cand_id),
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        produced_at=now,
    )


def _fetch_result(run_input):
    return DownstreamTargetFetchResultV1(
        source_hash="sha256:" + "0" * 64,
        industry_tags=("液压维修", "液压泵", "液压马达", "液压配件"),
        public_contact=(
            PublicContactChannelV1(kind="LANDLINE", value="0151-54196819"),
            PublicContactChannelV1(kind="ADDRESS", value="北徐花园18号楼"),
        ),
        removed_contact_count=3,
        fetched_at=run_input.produced_at,
    )


def _evaluate_input(run_input, *, verdict="DOWNSTREAM"):
    return DownstreamTargetEvaluateInputV1(
        run_input=run_input,
        fetch_result=_fetch_result(run_input),
        match_result=DownstreamTargetMatchResultV1(
            verdict=verdict,
            rationale="齿轮泵是粉末冶金件的典型下游应用。",
        ),
    )


class _FakeProvider:
    def __init__(self):
        pass

    def fetch_profile(self, profile_url, *, now=None):
        from providers.b2b_directory import B2bDirectorySnapshot

        return B2bDirectorySnapshot(
            provider_id="b2b-directory-public-page-v1",
            source_uri=profile_url,
            source_host="qiye.gongchang.com",
            fetched_at=now,
            content_hash="sha256:" + "0" * 64,
            sanitized_text=_SAMPLE,
            removed_personal_data_count=0,
        )

    def close(self):
        pass


def test_fetch_parses_and_redacts_profile(monkeypatch):
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-port-fetch")
    monkeypatch.setattr(
        "growth_runtime.downstream_target_django_port.B2bDirectoryProvider",
        _FakeProvider,
    )
    run_input = _run_input(org.id, cand.id, now)

    fetch_result = fetch_downstream_target_sync(run_input)

    assert fetch_result.industry_tags == ("液压维修", "液压泵", "液压马达", "液压配件")
    assert fetch_result.removed_contact_count == 3
    assert fetch_result.source_hash == "sha256:" + "0" * 64


def test_django_port_qualifies_downstream_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port")
    run_input = _run_input(org.id, cand.id, now)
    result = evaluate_downstream_target_sync(_evaluate_input(run_input))

    assert result.decision == "QUALIFIED"
    assert result.reason_codes == ()
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0
    assert result.removed_contact_count == 3


def test_django_port_rejects_peer_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port-peer")
    run_input = _run_input(org.id, cand.id, now)
    result = evaluate_downstream_target_sync(_evaluate_input(run_input, verdict="PEER"))

    assert result.decision == "UNQUALIFIED"
    assert "NOT_DOWNSTREAM" in result.reason_codes


def test_django_port_is_idempotent_across_at_least_once_redelivery():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-django-port-idem")
    run_input = _run_input(org.id, cand.id, now)
    evaluate_input = _evaluate_input(run_input)

    first = evaluate_downstream_target_sync(evaluate_input)
    second = evaluate_downstream_target_sync(evaluate_input)

    assert first.decision == second.decision == "QUALIFIED"
    assert first.evidence_ref == second.evidence_ref
    assert first.receipt_ref == second.receipt_ref
    assert B2bDirectoryEvidence.objects.count() == 1
    assert DownstreamMatchReceipt.objects.count() == 1
