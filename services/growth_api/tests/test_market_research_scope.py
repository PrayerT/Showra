from types import SimpleNamespace

import pytest

from market_research.services import (
    MarketResearchConflict,
    _assert_mandate_hypothesis_scope,
)
from portfolio.live_hypothesis_services import NO_OUTBOUND_CHANNEL


def _scope_fixture():
    mandate = SimpleNamespace(
        allowed_product_ids=None,
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        allowed_account_types=["电动工具整机厂"],
        allowed_channels=["CORPORATE_EMAIL"],
        blocked_regions=[],
        blocked_industries=[],
    )
    hypothesis = SimpleNamespace(
        geographic_region="CN-JS",
        target_account_type="电动工具整机厂",
        preferred_channel="CORPORATE_EMAIL",
        downstream_industry="电动工具",
    )
    product = SimpleNamespace(
        catalog_product_id="pm-gear-001",
        commercial_constraints={"allowed_regions": ["CN-JS"]},
    )
    return mandate, hypothesis, product


@pytest.mark.parametrize(
    ("scope_field", "expected_error"),
    (
        ("allowed_regions", "LIVE_SHADOW_REGION_OUTSIDE_MANDATE"),
        ("allowed_account_types", "LIVE_SHADOW_ACCOUNT_TYPE_OUTSIDE_MANDATE"),
        ("allowed_channels", "LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE"),
    ),
)
def test_empty_mandate_allow_list_grants_nothing(scope_field, expected_error) -> None:
    mandate, hypothesis, product = _scope_fixture()
    setattr(mandate, scope_field, [])

    with pytest.raises(MarketResearchConflict, match=expected_error):
        _assert_mandate_hypothesis_scope(
            mandate=mandate,
            hypothesis=hypothesis,
            product=product,
        )


def test_research_only_mandate_rejects_outbound_preferred_channel() -> None:
    mandate, hypothesis, product = _scope_fixture()
    mandate.allowed_channels = []
    hypothesis.preferred_channel = "CORPORATE_EMAIL"

    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE",
    ):
        _assert_mandate_hypothesis_scope(
            mandate=mandate,
            hypothesis=hypothesis,
            product=product,
        )


def test_research_only_mandate_accepts_only_explicit_non_outbound_sentinel() -> None:
    mandate, hypothesis, product = _scope_fixture()
    mandate.allowed_channels = []
    hypothesis.preferred_channel = NO_OUTBOUND_CHANNEL

    _assert_mandate_hypothesis_scope(
        mandate=mandate,
        hypothesis=hypothesis,
        product=product,
    )


def test_product_commercial_region_scope_grants_nothing_without_override() -> None:
    mandate, hypothesis, product = _scope_fixture()
    product.commercial_constraints = {"allowed_regions": []}

    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SHADOW_PRODUCT_NOT_DELIVERABLE_TO_MARKET",
    ):
        _assert_mandate_hypothesis_scope(
            mandate=mandate,
            hypothesis=hypothesis,
            product=product,
        )
