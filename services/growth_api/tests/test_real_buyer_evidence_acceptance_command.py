from __future__ import annotations

import json

import pytest
from django.core.management.base import CommandError

from growth_runtime.management.commands import (
    run_real_buyer_evidence_acceptance as command,
)


def _plan():
    return command.build_explicit_account_researcher_query_plan_v2(
        organization_id="organization:real-buyer-acceptance",
        product_snapshot_ref="growth-product-snapshot:pm-gerotor-001",
        product_snapshot_hash="4" * 64,
        product_terms=("内外转子",),
        application_terms=("机油泵", "变速箱油泵"),
        direct_account_role_terms=("油泵OEM",),
        negative_terms=("粉末冶金供应商", "贸易商"),
        allowed_regions=("CN",),
    )


def test_explicit_query_plan_has_no_company_or_source_url_seed() -> None:
    plan = _plan()

    assert plan.customer_side_effects is False
    assert plan.domain_write_count == 0
    assert plan.provider_send_count == 0
    assert plan.total_max_calls == 1
    assert plan.total_max_pages == 1
    assert plan.variants[0].intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"
    assert plan.variants[0].source_types[0].value == "REGULATORY_DISCLOSURE"
    serialized = json.dumps(plan.model_dump(mode="json"), ensure_ascii=False)
    assert "http://" not in serialized
    assert "https://" not in serialized
    assert "湖南美湖" not in serialized


def test_explicit_query_plan_is_deterministic() -> None:
    first = _plan()
    second = _plan()

    assert first == second
    assert command.canonical_live_research_agent_hash(first) == (
        command.canonical_live_research_agent_hash(second)
    )


def test_discovery_receipt_key_fails_closed_without_explicit_ephemeral_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(
        "GROWTH_PILOT_OFFICIAL_DISCLOSURE_RECEIPT_HMAC_KEY",
        raising=False,
    )

    with pytest.raises(CommandError, match="OFFICIAL_DISCLOSURE_RECEIPT_HMAC_KEY"):
        command.build_official_disclosure_provider(
            allow_ephemeral_receipt_key=False,
        )


def test_ephemeral_discovery_receipt_is_truthfully_non_durable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(
        "GROWTH_PILOT_OFFICIAL_DISCLOSURE_RECEIPT_HMAC_KEY",
        raising=False,
    )

    provider, durable = command.build_official_disclosure_provider(
        allow_ephemeral_receipt_key=True,
    )
    provider.close()

    assert durable is False
