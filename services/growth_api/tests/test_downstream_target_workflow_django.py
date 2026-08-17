from __future__ import annotations

import asyncio

import pytest
from asgiref.sync import sync_to_async
from django.db import connections, transaction
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.downstream_target_contracts import DownstreamTargetRunInputV1
from growth_runtime.downstream_target_dispatcher import DownstreamTargetDispatcherV1
from growth_runtime.downstream_target_django_port import DjangoDownstreamTargetRuntimePortV1
from growth_runtime.downstream_target_runtime import build_downstream_target_worker_v1
from growth_runtime.downstream_target_workflows import DownstreamTargetWorkflowV1
from market_research.models import B2bDirectoryEvidence, DownstreamMatchReceipt
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db(transaction=True)

_SAMPLE = (
    "济南元懿液压设备有限公司 实名认证 企业认证 工商信息 0151-54196819\n"
    "主营产品： 液压维修,液压泵,液压马达,液压配件\n"
    "公司地址： 北徐花园18号楼\n"
    "联系方式 电话： 0151-54196819 传真： 0156-28769571 手机： 15169082723 "
    "QQ： 2412127800 邮箱： a@qq.com"
)


def _request(org_id, cand_id, now):
    return DownstreamTargetRunInputV1(
        organization_id=str(org_id),
        candidate_observation_id=str(cand_id),
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        produced_at=now,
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


async def _run_once(run_input):
    port = DjangoDownstreamTargetRuntimePortV1()
    plugin = PydanticAIPlugin()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        build_downstream_target_worker_v1(
            environment.client,
            port=port,
            build_id="downstream-target-e2e-v1",
        ),
    ):
        dispatcher = DownstreamTargetDispatcherV1(environment.client)
        handle = await dispatcher.start_run(run_input)
        result = await handle.result()
        history = await handle.fetch_history()
    await sync_to_async(connections.close_all, thread_sensitive=True)()
    replay = await Replayer(
        workflows=[DownstreamTargetWorkflowV1],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
    return result


def test_workflow_with_django_port_writes_ledger_and_replays(monkeypatch) -> None:
    monkeypatch.setattr(
        "growth_runtime.downstream_target_django_port.B2bDirectoryProvider",
        _FakeProvider,
    )
    with transaction.atomic():
        org, _run, cand, _evidence, _entity, now = _search_graph("ds-e2e")
    run_input = _request(org.id, cand.id, now)

    result = asyncio.run(_run_once(run_input))

    assert result.decision == "QUALIFIED"
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0
    assert B2bDirectoryEvidence.objects.count() == 1
    assert DownstreamMatchReceipt.objects.count() == 1


def test_workflow_with_django_port_is_idempotent_on_redelivery(monkeypatch) -> None:
    monkeypatch.setattr(
        "growth_runtime.downstream_target_django_port.B2bDirectoryProvider",
        _FakeProvider,
    )
    with transaction.atomic():
        org, _run, cand, _evidence, _entity, now = _search_graph("ds-e2e-idem")
    run_input = _request(org.id, cand.id, now)

    first = asyncio.run(_run_once(run_input))
    second = asyncio.run(_run_once(run_input))

    assert first.decision == second.decision == "QUALIFIED"
    assert first.evidence_ref == second.evidence_ref
    assert first.receipt_ref == second.receipt_ref
    assert B2bDirectoryEvidence.objects.count() == 1
    assert DownstreamMatchReceipt.objects.count() == 1
