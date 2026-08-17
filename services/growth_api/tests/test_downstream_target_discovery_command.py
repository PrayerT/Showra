from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


def _fake_intent():
    return SimpleNamespace(
        id=uuid4(),
        workflow_id="downstream-target:fake",
    )


def test_command_requires_execute_approval(settings):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    org, _run, cand, _evidence, _entity, _now = _search_graph("cmd-gate")

    with pytest.raises(CommandError, match="DOWNSTREAM_DISCOVERY_NEEDS_EXECUTE_APPROVAL"):
        call_command(
            "run_downstream_target_discovery",
            organization_id=str(org.id),
            candidate_id=str(cand.id),
            company_name="济南元懿液压设备有限公司",
            profile_url="https://qiye.gongchang.com/jinanyy/",
        )


def test_command_requires_feature_gate(settings):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = False
    org, _run, cand, _evidence, _entity, _now = _search_graph("cmd-disabled")

    with pytest.raises(CommandError, match="DOWNSTREAM_TARGET_DISABLED"):
        call_command(
            "run_downstream_target_discovery",
            organization_id=str(org.id),
            candidate_id=str(cand.id),
            company_name="济南元懿液压设备有限公司",
            profile_url="https://qiye.gongchang.com/jinanyy/",
            execute_approved_read_only=True,
        )


def test_command_stages_and_dispatches(settings, monkeypatch):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    org, _run, cand, _evidence, _entity, _now = _search_graph("cmd-dispatch")
    calls = []
    monkeypatch.setattr(
        "market_research.management.commands.run_downstream_target_discovery.dispatch_downstream_target_v1",
        lambda **kwargs: calls.append(kwargs) or _fake_intent(),
    )

    call_command(
        "run_downstream_target_discovery",
        organization_id=str(org.id),
        candidate_id=str(cand.id),
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        execute_approved_read_only=True,
    )

    assert len(calls) == 1
    assert calls[0]["company_name"] == "济南元懿液压设备有限公司"
    assert calls[0]["candidate_observation_id"] == str(cand.id)
    assert calls[0]["platform"] == "GONGCHANG"
