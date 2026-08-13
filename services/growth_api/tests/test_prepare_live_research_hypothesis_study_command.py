from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from providers.contracts import canonical_sha256


def _handoff_document() -> dict[str, object]:
    organization_id = uuid4()
    run_id = uuid4()
    binding_id = uuid4()
    mandate_id = uuid4()
    now = datetime(2026, 8, 12, 2, 0, tzinfo=UTC)
    document: dict[str, object] = {
        "schema_version": "showra.growth.live-research-hypothesis-study-handoff.v1",
        "organization_id": str(organization_id),
        "actor_id": 1,
        "request_id": "v8-hypothesis-study-command",
        "research_team_run_ref": f"team-run:{run_id}",
        "exact_preparation_ref": "exact-search-preparation:" + "1" * 32,
        "exact_preparation_receipt_hash": "1" * 64,
        "exact_preparation_request_hash": "2" * 64,
        "product_truth_receipt_hash": "3" * 64,
        "product_truth_materialization_team_run_ref": f"team-run:{uuid4()}",
        "successor_mandate_ref": f"growth-mandate:{mandate_id}:v8",
        "successor_mandate_version": 8,
        "successor_mandate_content_hash": "4" * 64,
        "runtime_binding_ref": f"runtime-binding:{binding_id}",
        "runtime_activation_epoch": 8,
        "runtime_generation": 1,
        "portfolio_snapshot_ref": f"portfolio-snapshot:{uuid4()}",
        "portfolio_snapshot_hash": "sha256:" + "5" * 64,
        "catalog_product_ref": f"catalog-product:{uuid4()}",
        "product_snapshot_ref": f"growth-product-snapshot:{uuid4()}",
        "product_snapshot_hash": "6" * 64,
        "promotion_assessment_ref": f"product-promotion-assessment:{uuid4()}",
        "promotion_assessment_hash": "7" * 64,
        "target_account_type": "液压设备 OEM",
        "geographic_regions": ["CN-JS"],
        "proposal_artifact_ref": f"agent-artifact:{uuid4()}",
        "proposal_artifact_hash": "8" * 64,
        "proposal_application_ref": f"artifact-application:{uuid4()}",
        "proposal_application_hash": "9" * 64,
        "growth_selection_artifact_ref": f"agent-artifact:{uuid4()}",
        "growth_selection_artifact_hash": "a" * 64,
        "growth_selection_application_ref": f"artifact-application:{uuid4()}",
        "growth_selection_application_hash": "b" * 64,
        "study_variant_id": "query-variant:v8:1",
        "study_plan_ref": "live-study-plan:" + "c" * 32,
        "study_plan_hash": "c" * 64,
        "query_plan_artifact_ref": f"agent-artifact:{uuid4()}",
        "query_plan_artifact_hash": "d" * 64,
        "query_plan_application_ref": f"artifact-application:{uuid4()}",
        "query_plan_application_hash": "e" * 64,
        "risk_review_artifact_ref": f"agent-artifact:{uuid4()}",
        "risk_review_hash": "f" * 64,
        "risk_review_application_ref": f"artifact-application:{uuid4()}",
        "risk_review_application_hash": "0" * 64,
        "provider_binding_ref": f"search-provider-binding:{uuid4()}",
        "provider_binding_fingerprint": "sha256:" + "1" * 64,
        "preparation_provider_admission_ref": (f"search-provider-admission:{uuid4()}"),
        "preparation_provider_admission_hash": "sha256:" + "2" * 64,
        "provider_registry_hash": "sha256:" + "3" * 64,
        "provider_capabilities_hash": "sha256:" + "4" * 64,
        "source_policy_hash": "sha256:" + "5" * 64,
        "network_policy_hash": "sha256:" + "6" * 64,
        "response_receipt_key_id": "cninfo-search-receipt-key",
        "response_receipt_key_version": "v1",
        "terms_content_hash": "sha256:" + "7" * 64,
        "study_admission_key": "v8-cninfo-study-admission-v1",
        "study_admission_issuer_id": "showra-v8-study-policy-v1",
        "study_admission_expires_at": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "study_request_limit_per_minute": 10,
        "study_reservation_ttl_seconds": 30,
        "study_key": "v8-cninfo-study-ref-bound-v1",
        "study_admitted_at": now.isoformat().replace("+00:00", "Z"),
        "study_expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        "scheduled_for": now.isoformat().replace("+00:00", "Z"),
        "initial_query_strategy_hash": "sha256:" + "8" * 64,
        "superseded_lineage": None,
    }
    document["handoff_hash"] = canonical_sha256(document)
    return document


def test_command_loads_only_explicit_provider_config_and_emits_ref_receipt(monkeypatch):
    handoff = _handoff_document()
    provider = object()
    observed: dict[str, object] = {}

    @contextmanager
    def fake_loader(**kwargs):
        observed["loader"] = kwargs
        yield SimpleNamespace(provider=provider)

    expected = {
        "schema_version": "showra.growth.live-research-hypothesis-study-preparation-receipt.v1",
        "hypothesis_ref": f"product-market-hypothesis:{uuid4()}",
        "study_ref": f"live-shadow-study:{uuid4()}",
        "provider_call_count": 0,
        "customer_side_effect_count": 0,
    }

    def fake_prepare(*, handoff, provider):
        observed["handoff"] = handoff
        observed["provider"] = provider
        return SimpleNamespace(as_document=lambda: expected)

    monkeypatch.setattr(
        "growth_runtime.management.commands.prepare_live_research_hypothesis_study."
        "load_cninfo_canonical_search_v1",
        fake_loader,
    )
    monkeypatch.setattr(
        "growth_runtime.management.commands.prepare_live_research_hypothesis_study."
        "prepare_live_research_hypothesis_study_v1",
        fake_prepare,
    )
    stdout = StringIO()
    call_command(
        "prepare_live_research_hypothesis_study",
        handoff_json=json.dumps(handoff, ensure_ascii=False),
        stdout=stdout,
    )

    assert json.loads(stdout.getvalue()) == expected
    assert observed["provider"] is provider
    assert observed["handoff"].handoff_hash == handoff["handoff_hash"]
    loader = observed["loader"]
    assert loader["terms_content_hash"] == handoff["terms_content_hash"]
    assert loader["network_policy_hash"] == handoff["network_policy_hash"]
    assert loader["response_receipt_key_id"] == handoff["response_receipt_key_id"]
    assert loader["response_receipt_key_version"] == handoff["response_receipt_key_version"]


def test_v3_command_loads_canonical_plan_not_virtual_preparation_lineage(monkeypatch):
    provider = object()
    observed: dict[str, object] = {}
    canonical_plan = SimpleNamespace(
        response_receipt_key_id="canonical-receipt-key",
        response_receipt_key_version="canonical-v1",
        terms_content_hash="sha256:" + "a" * 64,
        network_policy_hash="sha256:" + "b" * 64,
        geographic_regions=("CN-JS",),
    )

    class FakeV3:
        response_receipt_key_id = "virtual-receipt-key"
        response_receipt_key_version = "virtual-v1"
        terms_content_hash = "sha256:" + "c" * 64
        network_policy_hash = "sha256:" + "d" * 64
        canonical_study_provider_plan = canonical_plan

        @classmethod
        def model_validate(cls, _document):
            return cls()

    @contextmanager
    def fake_loader(**kwargs):
        observed["loader"] = kwargs
        yield SimpleNamespace(provider=provider)

    expected = {"schema_version": "focused-v3-result"}

    def fake_prepare(*, handoff, provider):
        observed["handoff"] = handoff
        observed["provider"] = provider
        return SimpleNamespace(as_document=lambda: expected)

    command_module = "growth_runtime.management.commands.prepare_live_research_hypothesis_study"
    monkeypatch.setattr(f"{command_module}.LiveResearchHypothesisStudyHandoffV3", FakeV3)
    monkeypatch.setattr(f"{command_module}.load_cninfo_canonical_search_v1", fake_loader)
    monkeypatch.setattr(f"{command_module}.prepare_live_research_hypothesis_study_v3", fake_prepare)
    stdout = StringIO()
    call_command(
        "prepare_live_research_hypothesis_study",
        handoff_json=json.dumps(
            {"schema_version": ("showra.growth.live-research-hypothesis-study-handoff.v3")}
        ),
        stdout=stdout,
    )

    assert json.loads(stdout.getvalue()) == expected
    assert observed["provider"] is provider
    loader = observed["loader"]
    assert loader["response_receipt_key_id"] == "canonical-receipt-key"
    assert loader["response_receipt_key_version"] == "canonical-v1"
    assert loader["terms_content_hash"] == canonical_plan.terms_content_hash
    assert loader["network_policy_hash"] == canonical_plan.network_policy_hash
    assert loader["regions"] == ("CN-JS",)


@pytest.mark.parametrize("value", ["[]", "null", "not-json"])
def test_command_rejects_non_object_or_invalid_json_before_loader(value: str) -> None:
    with pytest.raises(CommandError, match="--handoff-json must be one JSON object"):
        call_command("prepare_live_research_hypothesis_study", handoff_json=value)
