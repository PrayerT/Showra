from __future__ import annotations

import pytest

from growth_runtime.live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
    assert_controlled_private_page_mandate_limits_v1,
    assert_live_official_research_cycle_consumption_v1,
    assert_official_public_document_fetch_request_v1,
    build_live_official_research_cycle_authority_v1,
    build_live_research_controlled_private_page_scope_v1,
    build_live_research_official_cycle_scope_v1,
    build_live_research_official_document_scope_v1,
    resolve_controlled_private_page_authority_v1,
    resolve_live_research_official_authorities_v1,
    resolve_public_web_source_fetch_authority_v1,
    validate_live_research_official_cycle_scope_v1,
    validate_live_research_official_document_scope_v1,
)


def _assert_page_mandate_scope(page, *, account_types: list[str]) -> None:
    assert_controlled_private_page_mandate_limits_v1(
        page,
        allowed_regions=list(page.allowed_regions),
        allowed_account_types=account_types,
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget=0,
        max_followups=0,
        allowed_claim_policy={"approved_claims_only": True},
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=0,
        max_active_programs=0,
        experiment_budget_cap=0,
        program_budget_cap=0,
    )


def test_closed_scope_preserves_generic_source_fetch_block() -> None:
    scope = build_live_research_official_document_scope_v1(max_fetches_per_search=6)

    authority = validate_live_research_official_document_scope_v1(scope)

    assert scope["source_fetch"] is False
    assert scope["customer_side_effects"] is False
    assert scope["page_publish"] is False
    assert authority.allowed_hosts == (OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,)
    assert authority.purpose == OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1
    assert authority.max_fetches_per_search == 6
    assert authority.persisted_personal_data is False
    assert authority.customer_write_operations is False
    assert authority.provider_send_operations is False


def test_page_authority_freezes_scope_account_type_vocabulary_without_aliasing() -> None:
    target_account_type = "液压设备 OEM"
    scope = build_live_research_controlled_private_page_scope_v1(
        allowed_regions=("CN-JS",),
        allowed_account_types=(target_account_type,),
    )
    page = resolve_controlled_private_page_authority_v1(scope)

    assert page is not None
    assert page.allowed_account_types == (target_account_type,)
    _assert_page_mandate_scope(page, account_types=[target_account_type])

    with pytest.raises(ValueError):
        _assert_page_mandate_scope(
            page,
            account_types=[target_account_type, "HYDRAULIC_EQUIPMENT_OEM"],
        )


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("allowed_regions", ["CN-JS", "CN-ZJ"]),
        ("allowed_account_types", ["液压设备 OEM", "UNKNOWN"]),
        ("allowed_channels", ["CORPORATE_EMAIL"]),
        ("daily_delivery_limit", 1),
        ("total_budget", "0.01"),
        ("max_followups", 1),
        ("allowed_claim_policy", {"approved_claims_only": False}),
        ("allow_auto_create_experiment", True),
        ("allow_auto_promote", True),
        ("max_active_experiments", 1),
        ("max_active_programs", 1),
        ("experiment_budget_cap", "0.01"),
        ("program_budget_cap", "0.01"),
    ),
)
def test_page_authority_rejects_every_traditional_budget_or_delivery_widening(
    field: str,
    value: object,
) -> None:
    scope = build_live_research_controlled_private_page_scope_v1(
        allowed_regions=("CN-JS",),
        allowed_account_types=("液压设备 OEM",),
    )
    page = resolve_controlled_private_page_authority_v1(scope)
    assert page is not None
    values = {
        "allowed_regions": list(page.allowed_regions),
        "allowed_account_types": list(page.allowed_account_types),
        "allowed_channels": [],
        "daily_delivery_limit": 0,
        "total_budget": "0.00",
        "max_followups": 0,
        "allowed_claim_policy": {"approved_claims_only": True},
        "allow_auto_create_experiment": False,
        "allow_auto_promote": False,
        "max_active_experiments": 0,
        "max_active_programs": 0,
        "experiment_budget_cap": "0.00",
        "program_budget_cap": "0.00",
    }
    values[field] = value

    with pytest.raises(ValueError):
        assert_controlled_private_page_mandate_limits_v1(page, **values)


@pytest.mark.parametrize(
    ("path", "value"),
    (
        (("source_fetch",), True),
        (("extra",), False),
        (("official_public_document_fetch", "enabled"), False),
        (("official_public_document_fetch", "allowed_hosts"), ["example.com"]),
        (("official_public_document_fetch", "purpose"), "general-crawling"),
        (("official_public_document_fetch", "max_fetches_per_search"), 7),
        (("official_public_document_fetch", "persisted_personal_data"), True),
        (("official_public_document_fetch", "customer_write_operations"), True),
        (("official_public_document_fetch", "provider_send_operations"), True),
        (("official_public_document_fetch", "extra"), False),
    ),
)
def test_scope_rejects_every_widening_or_unknown_field(
    path: tuple[str, ...],
    value: object,
) -> None:
    scope = build_live_research_official_document_scope_v1()
    target: dict[str, object] = scope
    for key in path[:-1]:
        child = target[key]
        assert isinstance(child, dict)
        target = child
    target[path[-1]] = value

    with pytest.raises(ValueError):
        validate_live_research_official_document_scope_v1(scope)


def test_execution_request_must_fit_exact_authority_and_hash() -> None:
    authority = validate_live_research_official_document_scope_v1(
        build_live_research_official_document_scope_v1(max_fetches_per_search=3)
    )
    assert_official_public_document_fetch_request_v1(
        authority,
        authority_hash=authority.content_hash,
        host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
        purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
        fetch_count=3,
    )
    # A completed discovery with no PDF targets consumed no authority; formal
    # execution requests still require a positive planned limit in their DTO.
    assert_official_public_document_fetch_request_v1(
        authority,
        authority_hash=authority.content_hash,
        host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
        purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
        fetch_count=0,
    )

    with pytest.raises(ValueError):
        assert_official_public_document_fetch_request_v1(
            authority,
            authority_hash=authority.content_hash,
            host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
            purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
            fetch_count=4,
        )


def test_closed_cycle_scope_freezes_all_aggregate_limits_and_zero_effects() -> None:
    scope = build_live_research_official_cycle_scope_v1()

    document, cycle = validate_live_research_official_cycle_scope_v1(scope)

    assert document.max_fetches_per_search == 5
    assert cycle.max_rounds == 3
    assert cycle.max_search_calls_total == 3
    assert cycle.max_documents_total == 30
    assert cycle.max_official_pdf_fetches_total == 15
    assert cycle.max_issuer_verifications_total == 15
    assert cycle.max_source_verifier_model_requests_total == 15
    assert cycle.generic_source_fetch_enabled is False
    assert cycle.monetary_cost_limit_micros == 0
    assert cycle.qualification_grant_limit == 0
    assert cycle.journey_write_limit == 0
    assert cycle.page_write_limit == 0
    assert cycle.channel_write_limit == 0
    assert cycle.provider_send_limit == 0
    assert cycle.customer_side_effect_limit == 0
    assert cycle.external_write_limit == 0
    assert cycle.authority_ref.startswith("official-research-cycle-authority:")
    assert len(cycle.content_hash) == 64


def test_cycle_scope_is_additive_and_legacy_scope_resolves_without_cycle() -> None:
    legacy = build_live_research_official_document_scope_v1()
    document, cycle = resolve_live_research_official_authorities_v1(legacy)
    assert document.max_fetches_per_search == 6
    assert cycle is None

    upgraded = build_live_research_official_cycle_scope_v1()
    upgraded_document, upgraded_cycle = resolve_live_research_official_authorities_v1(upgraded)
    assert upgraded_document.max_fetches_per_search == 5
    assert upgraded_cycle is not None

    with pytest.raises(ValueError):
        validate_live_research_official_document_scope_v1(upgraded)


def test_generic_public_web_scope_is_bounded_and_keeps_zero_side_effects() -> None:
    scope = build_live_research_controlled_private_page_scope_v1(
        allowed_regions=("CN-JS",),
        allowed_account_types=("电动工具 OEM",),
        enable_public_web_source_fetch=True,
        max_public_web_source_fetches_per_study=3,
        max_public_web_source_fetches_total=3,
    )

    authority = resolve_public_web_source_fetch_authority_v1(scope)
    page = resolve_controlled_private_page_authority_v1(scope)
    document, cycle = resolve_live_research_official_authorities_v1(scope)

    assert scope["source_fetch"] is True
    assert authority is not None
    assert authority.max_source_fetches_per_study == 3
    assert authority.max_source_fetches_total == 3
    assert authority.requires_login is False
    assert authority.allows_captcha_bypass is False
    assert authority.persisted_personal_data is False
    assert authority.provider_send_limit == 0
    assert authority.customer_side_effect_limit == 0
    assert authority.external_write_limit == 0
    assert page is not None
    assert document.max_fetches_per_search == 5
    assert cycle is not None


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("enabled", False),
        ("allowed_scheme", "http"),
        ("access_method", "PRIVATE_API"),
        ("max_source_fetches_per_study", 4),
        ("max_source_fetches_total", 6),
        ("requires_login", True),
        ("allows_captcha_bypass", True),
        ("persisted_personal_data", True),
        ("provider_send_limit", 1),
        ("customer_side_effect_limit", 1),
        ("external_write_limit", 1),
    ),
)
def test_generic_public_web_scope_rejects_authority_widening(
    field: str,
    value: object,
) -> None:
    scope = build_live_research_official_cycle_scope_v1(
        enable_public_web_source_fetch=True,
    )
    scope["public_web_source_fetch"][field] = value

    with pytest.raises(ValueError):
        resolve_public_web_source_fetch_authority_v1(scope)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("max_rounds", 4),
        ("max_search_calls_total", 4),
        ("max_documents_total", 31),
        ("max_official_pdf_fetches_total", 16),
        ("max_issuer_verifications_total", 16),
        ("max_source_verifier_model_requests_total", 16),
        ("generic_source_fetch_enabled", True),
        ("monetary_cost_limit_micros", 100_000_001),
        ("qualification_grant_limit", 1),
        ("journey_write_limit", 1),
        ("page_write_limit", 1),
        ("channel_write_limit", 1),
        ("provider_send_limit", 1),
        ("customer_side_effect_limit", 1),
        ("external_write_limit", 1),
        ("persisted_personal_data", True),
    ),
)
def test_cycle_authority_rejects_every_budget_or_effect_widening(
    field: str,
    value: object,
) -> None:
    values = build_live_official_research_cycle_authority_v1().model_dump(mode="json")
    values[field] = value

    with pytest.raises(ValueError):
        build_live_official_research_cycle_authority_v1().model_validate(values)


def test_cycle_authority_allows_a_positive_monetary_research_budget() -> None:
    cycle = build_live_official_research_cycle_authority_v1(monetary_cost_limit_micros=2_000_000)

    assert cycle.monetary_cost_limit_micros == 2_000_000


def test_cycle_authority_rejects_incoherent_aggregate_budgets() -> None:
    with pytest.raises(ValueError):
        build_live_official_research_cycle_authority_v1(
            max_rounds=3,
            max_search_calls_total=2,
        )
    with pytest.raises(ValueError):
        build_live_official_research_cycle_authority_v1(
            max_rounds=2,
            max_documents_total=21,
            max_official_pdf_fetches_total=10,
            max_issuer_verifications_total=10,
            max_source_verifier_model_requests_total=10,
        )
    with pytest.raises(ValueError):
        build_live_official_research_cycle_authority_v1(
            max_rounds=2,
            max_documents_total=20,
            max_official_pdf_fetches_total=10,
            max_issuer_verifications_total=9,
            max_source_verifier_model_requests_total=9,
        )
    with pytest.raises(ValueError):
        build_live_official_research_cycle_authority_v1(
            max_rounds=2,
            max_documents_total=20,
            max_official_pdf_fetches_total=10,
            max_issuer_verifications_total=10,
            max_source_verifier_model_requests_total=11,
        )


def test_cycle_consumption_accepts_exact_cap_and_rejects_each_overrun() -> None:
    authority = build_live_official_research_cycle_authority_v1()
    exact = {
        "round_count": 3,
        "search_call_count": 3,
        "document_count": 30,
        "official_pdf_fetch_count": 15,
        "issuer_verification_count": 15,
        "source_verifier_model_request_count": 15,
    }
    assert_live_official_research_cycle_consumption_v1(
        authority,
        authority_hash=authority.content_hash,
        **exact,
    )

    for field in exact:
        exceeded = dict(exact)
        exceeded[field] += 1
        with pytest.raises(ValueError):
            assert_live_official_research_cycle_consumption_v1(
                authority,
                authority_hash=authority.content_hash,
                **exceeded,
            )
    with pytest.raises(ValueError):
        assert_live_official_research_cycle_consumption_v1(
            authority,
            authority_hash="0" * 64,
            **exact,
        )
