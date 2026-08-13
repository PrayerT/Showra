from __future__ import annotations

import json
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command

from market_research.jiangsu_registry_identity_orchestration import (
    apply_jiangsu_registry_identity_from_receipt_v1,
    build_jiangsu_registry_identity_application_plan_v1,
)
from market_research.models import (
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    SourceEvidenceSnapshot,
)
from tests.test_jiangsu_registry_identity_application import _committed_registry

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)


def test_receipt_only_plan_contains_no_caller_supplied_company_fact(tmp_path) -> None:
    graph, _profile, _candidate, attempt, _registry, calls = _committed_registry(
        tmp_path, "jiangsu-identity-plan"
    )

    plan = build_jiangsu_registry_identity_application_plan_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=attempt.id,
    )
    serialized = json.dumps(plan.as_document(), ensure_ascii=False, sort_keys=True)

    assert plan.receipt_lineage_kind == "JIANGSU_OFFICIAL_REGISTRY"
    assert plan.provider_call_count == plan.network_call_count == 0
    assert len(calls) == 2
    assert "示例液压" not in serialized
    assert "9132" not in serialized
    assert "http" not in serialized
    assert not SourceEvidenceSnapshot.objects.filter(official_registry_attempt=attempt).exists()


def test_receipt_only_application_creates_once_and_replays_without_network(
    tmp_path,
) -> None:
    graph, _profile, _candidate, attempt, _registry, calls = _committed_registry(
        tmp_path, "jiangsu-identity-orchestration"
    )

    first = apply_jiangsu_registry_identity_from_receipt_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=attempt.id,
    )
    repeated = apply_jiangsu_registry_identity_from_receipt_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=attempt.id,
    )

    assert first.state == "APPLIED"
    assert first.canonical_application_created is True
    assert repeated.state == "REPLAYED"
    assert repeated.canonical_application_created is False
    assert repeated.applied == first.applied
    assert first.plan == repeated.plan
    assert first.provider_call_count == first.network_call_count == 0
    assert len(calls) == 2
    assert SourceEvidenceSnapshot.objects.count() == 1
    assert LegalEntityIdentity.objects.count() == 1
    assert LegalEntityIdentityEvidenceBundle.objects.count() == 1


def test_command_check_and_apply_accept_only_receipt_refs(tmp_path) -> None:
    graph, _profile, _candidate, attempt, _registry, calls = _committed_registry(
        tmp_path, "jiangsu-identity-command"
    )
    common = {
        "organization_id": str(graph["organization"].id),
        "registry_attempt_id": str(attempt.id),
    }
    checked = StringIO()
    applied = StringIO()

    call_command(
        "apply_jiangsu_registry_identity_evidence",
        check_only=True,
        stdout=checked,
        **common,
    )
    call_command(
        "apply_jiangsu_registry_identity_evidence",
        apply_approved_canonical=True,
        stdout=applied,
        **common,
    )

    check_document = json.loads(checked.getvalue())
    apply_document = json.loads(applied.getvalue())
    assert check_document["application_plan_hash"] == apply_document["application_plan_hash"]
    assert apply_document["state"] == "APPLIED"
    assert apply_document["canonical_application_created"] is True
    assert apply_document["provider_call_count"] == 0
    assert apply_document["network_call_count"] == 0
    assert apply_document["customer_side_effect_count"] == 0
    assert apply_document["external_write_count"] == 0
    assert len(calls) == 2
