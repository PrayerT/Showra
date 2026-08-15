from __future__ import annotations

import gzip
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from django.core import signing
from pydantic import ValidationError

from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_PROVIDER_ID,
    CATALOG_GROWTH_PAGE_TEMPLATE,
    CATALOG_GROWTH_PAGE_WRITE_SCOPE,
    CATALOG_SERVICE_AUDIENCE,
    CATALOG_SERVICE_ISSUER,
    CATALOG_SERVICE_TOKEN_SALT,
    CatalogShowraPageProvider,
    DjangoSigningCatalogGrowthPageTokenProvider,
)
from providers.contracts import (
    ControlledPrivatePageCreateRequestV1,
    ControlledPrivatePageProvider,
    ExecutionMode,
    PageCreateRequest,
    PageCtaIntent,
    PageModule,
    PageStatus,
    PageWebhookEnvelope,
    ProviderEventType,
    ShowraPageProvider,
    canonical_sha256,
)
from providers.errors import LiveProviderError, LiveProviderErrorCategory
from providers.registry import ProviderRegistry, ProviderRegistryError, RegistryPurpose

NOW = datetime(2026, 8, 8, 10, 0, tzinfo=UTC)
CATALOG_ORGANIZATION_ID = "12345678-1234-4234-9234-1234567890ab"
PRODUCT_SNAPSHOT_ID = "22345678-1234-4234-9234-1234567890ab"
PAGE_VERSION_ID = "32345678-1234-4234-9234-1234567890ab"
CONTENT_HASH = f"sha256:{'a' * 64}"
OTHER_CONTENT_HASH = f"sha256:{'b' * 64}"
PREVIEW_REF = f"/s/{'A' * 24}"
OTHER_PREVIEW_REF = f"/s/{'B' * 24}"
SIGNING_KEY = "catalog-page-provider-test-signing-key-32-bytes"
CONTROLLED_PLAN_ARTIFACT_ID = "42345678-1234-4234-9234-1234567890ab"
CONTROLLED_PLAN_APPLICATION_ID = "52345678-1234-4234-9234-1234567890ab"


class _TokenProvider:
    def __init__(self, token: object = "opaque-service-token") -> None:
        self.token = token
        self.organization_ids: list[str] = []

    def issue(self, *, catalog_organization_id: str):
        self.organization_ids.append(catalog_organization_id)
        return self.token


def _request(
    *,
    mode: ExecutionMode = ExecutionMode.LIVE,
    cta_intent: PageCtaIntent | None = None,
) -> PageCreateRequest:
    return PageCreateRequest(
        execution_mode=mode,
        scenario_id="sandbox-scenario-1" if mode is ExecutionMode.SANDBOX else None,
        organization_id="growth-organization-1",
        journey_id="journey-1",
        campaign_id="campaign-1",
        product_snapshot_id=PRODUCT_SNAPSHOT_ID,
        template_version=CATALOG_GROWTH_PAGE_TEMPLATE,
        approved_claim_refs=("claim-density-v1",),
        modules=(
            PageModule(
                module_key="application-fit",
                heading="适配建议",
                body="可能适配电动工具传动场景，建议验证图纸。",
                evidence_refs=("evidence-density-v1",),
            ),
        ),
        logical_operation_id="page-operation-1",
        action_version=1,
        idempotency_key="page-idempotency-1",
        recipient_name="江苏真实工具制造有限公司",
        recipient_label="电动工具 OEM",
        language="zh-CN",
        cta_intent=cta_intent,
        expires_at=NOW + timedelta(days=14),
    )


def _controlled_private_request() -> ControlledPrivatePageCreateRequestV1:
    return ControlledPrivatePageCreateRequestV1(
        organization_id="growth-organization-1",
        subject_id="controlled-private-page-case-1",
        subject_version=1,
        subject_content_hash=f"sha256:{'c' * 64}",
        authority_ref="controlled-private-page-authority:authority-1",
        authority_hash=f"sha256:{'d' * 64}",
        study_ref="study-1",
        study_research_scope_hash=f"sha256:{'e' * 64}",
        qualification_supplement_ref="supplement-1",
        qualification_supplement_hash=f"sha256:{'f' * 64}",
        content_plan_artifact_ref=f"agent-artifact:{CONTROLLED_PLAN_ARTIFACT_ID}",
        content_plan_artifact_hash=f"sha256:{'1' * 64}",
        content_plan_application_ref=(f"artifact-application:{CONTROLLED_PLAN_APPLICATION_ID}"),
        content_plan_application_hash=f"sha256:{'2' * 64}",
        admission_class="RESEARCH_REVIEW",
        review_intent="DRAWING_REVIEW",
        application_fit_gate_outcome="UNKNOWN",
        product_snapshot_id=PRODUCT_SNAPSHOT_ID,
        template_version=CATALOG_GROWTH_PAGE_TEMPLATE,
        approved_claim_refs=("claim-density-v1",),
        modules=(
            PageModule(
                module_key="controlled-private-fit",
                heading="内部适配预览",
                body="仅供内部研究，不授予联系许可。",
                evidence_refs=("evidence-density-v1",),
            ),
        ),
        logical_operation_id="controlled-private-page-operation-1",
        action_version=1,
        idempotency_key="controlled-private-page-idempotency-1",
        recipient_name="江苏真实工具制造有限公司",
        recipient_label="",
        expires_at=NOW + timedelta(days=7),
    )


def _create_result(
    *,
    simulation: bool = False,
    execution_mode: ExecutionMode = ExecutionMode.LIVE,
    catalog_organization_id: str = CATALOG_ORGANIZATION_ID,
    content_hash: str = CONTENT_HASH,
    preview_ref: str = PREVIEW_REF,
) -> dict[str, object]:
    return {
        "page_version_id": PAGE_VERSION_ID,
        "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
        "catalog_organization_id": catalog_organization_id,
        "execution_mode": execution_mode.value,
        "journey_id": "journey-1",
        "status": PageStatus.GENERATED.value,
        "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
        "content_hash": content_hash,
        "public_access": False,
        "controlled_preview_ref": preview_ref,
        "simulation": simulation,
        "created_at": NOW.isoformat(),
    }


def _controlled_private_create_result(**overrides) -> dict[str, object]:
    request = _controlled_private_request()
    result = {
        "page_version_id": PAGE_VERSION_ID,
        "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
        "catalog_organization_id": CATALOG_ORGANIZATION_ID,
        "execution_mode": ExecutionMode.LIVE.value,
        "subject_type": request.subject_type,
        "subject_id": request.subject_id,
        "subject_version": request.subject_version,
        "subject_content_hash": request.subject_content_hash,
        "authority_hash": request.authority_hash,
        "study_research_scope_hash": request.study_research_scope_hash,
        "qualification_supplement_hash": request.qualification_supplement_hash,
        "content_plan_artifact_ref": request.content_plan_artifact_ref,
        "content_plan_artifact_hash": request.content_plan_artifact_hash,
        "content_plan_application_ref": request.content_plan_application_ref,
        "content_plan_application_hash": request.content_plan_application_hash,
        "admission_class": request.admission_class,
        "unknown_gate_codes": list(request.unknown_gate_codes),
        "review_intent": request.review_intent,
        "application_fit_gate_outcome": request.application_fit_gate_outcome,
        "status": PageStatus.GENERATED.value,
        "template_version": CATALOG_GROWTH_PAGE_TEMPLATE,
        "content_hash": CONTENT_HASH,
        "public_access": False,
        "controlled_preview_ref": PREVIEW_REF,
        "delivery_authorization": "NONE",
        "buyer_label_authorization": "NONE",
        "customer_side_effects": False,
        "interaction_authorization": "NONE",
        "simulation": False,
        "created_at": NOW.isoformat(),
    }
    result.update(overrides)
    return result


def _publish_result(
    *,
    simulation: bool = False,
    execution_mode: ExecutionMode = ExecutionMode.LIVE,
    catalog_organization_id: str = CATALOG_ORGANIZATION_ID,
    content_hash: str = CONTENT_HASH,
    preview_ref: str = PREVIEW_REF,
) -> dict[str, object]:
    return {
        "page_version_id": PAGE_VERSION_ID,
        "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
        "catalog_organization_id": catalog_organization_id,
        "execution_mode": execution_mode.value,
        "status": PageStatus.VALIDATING.value,
        "controlled_preview_ref": preview_ref,
        "public_access": False,
        "published_at": NOW.isoformat(),
        "simulation": simulation,
        "content_hash": content_hash,
    }


def _validation_result(
    *,
    simulation: bool = False,
    execution_mode: ExecutionMode = ExecutionMode.LIVE,
    catalog_organization_id: str = CATALOG_ORGANIZATION_ID,
    status: PageStatus = PageStatus.READY,
    reachable: bool = True,
    content_hash: str = CONTENT_HASH,
    preview_ref: str = PREVIEW_REF,
) -> dict[str, object]:
    return {
        "page_version_id": PAGE_VERSION_ID,
        "provider_id": CATALOG_GROWTH_PAGE_PROVIDER_ID,
        "catalog_organization_id": catalog_organization_id,
        "execution_mode": execution_mode.value,
        "status": status.value,
        "reachable": reachable,
        "public_access": False,
        "controlled_preview_ref": preview_ref,
        "simulation": simulation,
        "reason_codes": ("CONTROLLED_PAGE_READY",),
        "validated_at": NOW.isoformat(),
        "content_hash": content_hash,
    }


def _json_response(status_code: int, payload: object) -> httpx.Response:
    return httpx.Response(status_code, json=payload)


def _provider(
    handler,
    *,
    mode: ExecutionMode = ExecutionMode.LIVE,
    token_provider: _TokenProvider | None = None,
    max_response_bytes: int = 2_000_000,
) -> CatalogShowraPageProvider:
    return CatalogShowraPageProvider(
        execution_mode=mode,
        catalog_organization_id=CATALOG_ORGANIZATION_ID,
        base_url="https://catalog.example.com/api/v1",
        token_provider=token_provider or _TokenProvider(),
        max_response_bytes=max_response_bytes,
        transport=httpx.MockTransport(handler),
    )


def test_service_token_is_short_lived_tenant_bound_and_write_scope_only() -> None:
    token_provider = DjangoSigningCatalogGrowthPageTokenProvider(
        signing_key=SIGNING_KEY,
        ttl_seconds=120,
        clock=lambda: 1_700_000_000.0,
        jti_factory=lambda: uuid.UUID("42345678-1234-4234-9234-1234567890ab"),
    )

    token = token_provider.issue(catalog_organization_id=CATALOG_ORGANIZATION_ID)
    payload = signing.loads(token, key=SIGNING_KEY, salt=CATALOG_SERVICE_TOKEN_SALT)

    assert payload == {
        "version": "1.0",
        "token_type": "catalog_service",
        "iss": CATALOG_SERVICE_ISSUER,
        "aud": CATALOG_SERVICE_AUDIENCE,
        "sub": CATALOG_SERVICE_ISSUER,
        "catalog_organization_id": CATALOG_ORGANIZATION_ID,
        "scopes": [CATALOG_GROWTH_PAGE_WRITE_SCOPE],
        "iat": 1_700_000_000,
        "exp": 1_700_000_120,
        "jti": "42345678-1234-4234-9234-1234567890ab",
    }


@pytest.mark.parametrize(
    "token",
    (None, "", "token with whitespace", "token\nheader", "x" * 8_193),
)
def test_invalid_service_token_never_reaches_http_transport(token: object) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _json_response(201, _create_result())

    with (
        _provider(handler, token_provider=_TokenProvider(token)) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.create(_request())

    assert calls == 0
    assert caught.value.code == "CATALOG_PAGE_TOKEN_INVALID"
    assert caught.value.category is LiveProviderErrorCategory.SAFETY
    assert caught.value.retryable is False


def test_create_publish_validate_disable_preserve_exact_lineage_and_http_contract() -> None:
    seen: list[httpx.Request] = []
    token_provider = _TokenProvider()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/catalog/growth-pages"):
            return _json_response(201, _create_result())
        if request.url.path.endswith("/publish"):
            return _json_response(200, _publish_result())
        if request.url.path.endswith("/validate"):
            return _json_response(200, _validation_result())
        if request.url.path.endswith("/disable"):
            return httpx.Response(204)
        raise AssertionError(f"unexpected URL: {request.url}")

    with _provider(handler, token_provider=token_provider) as provider:
        assert isinstance(provider, ShowraPageProvider)
        assert provider._client._trust_env is False
        assert provider._client.follow_redirects is False
        created = provider.create(_request())
        published = provider.publish(created.page_version_id)
        validation = provider.validate(created.page_version_id)
        provider.disable(created.page_version_id, "campaign stopped")

    assert created.content_hash == published.content_hash == validation.content_hash
    assert (
        created.controlled_preview_ref
        == published.controlled_preview_ref
        == validation.controlled_preview_ref
    )
    assert validation.status is PageStatus.READY and validation.reachable is True
    assert token_provider.organization_ids == [CATALOG_ORGANIZATION_ID] * 4
    assert len(seen) == 4
    create_request = seen[0]
    create_payload = json.loads(create_request.content)
    assert create_request.headers["authorization"] == "Bearer opaque-service-token"
    assert create_request.headers["idempotency-key"] == "page-idempotency-1"
    assert create_request.headers["accept-encoding"] == "identity"
    assert create_request.headers["content-type"].startswith("application/json")
    assert "organization_id" not in create_payload
    assert "idempotency_key" not in create_payload
    assert create_payload["growth_organization_id"] == "growth-organization-1"
    assert create_payload["recipient_name"] == "江苏真实工具制造有限公司"
    assert create_payload["recipient_label"] == "电动工具 OEM"
    assert create_payload["execution_mode"] == "LIVE"
    assert create_payload["scenario_id"] is None
    assert "cta_intent" not in create_payload
    for operation_request in seen[1:]:
        operation_payload = json.loads(operation_request.content)
        assert operation_payload["catalog_organization_id"] == CATALOG_ORGANIZATION_ID
        assert operation_payload["execution_mode"] == "LIVE"
    assert json.loads(seen[-1].content)["reason"] == "campaign stopped"


def test_controlled_private_page_contract_has_explicit_case_subject_and_no_send_identity() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response(201, _controlled_private_create_result())

    request = _controlled_private_request()
    with _provider(handler) as provider:
        assert isinstance(provider, ControlledPrivatePageProvider)
        created = provider.create_controlled_private_page(request)

    assert created.subject_id == request.subject_id
    assert created.subject_content_hash == request.subject_content_hash
    assert created.authority_hash == request.authority_hash
    assert created.delivery_authorization == "NONE"
    assert created.buyer_label_authorization == "NONE"
    assert created.customer_side_effects is False
    payload = json.loads(seen[0].content)
    assert payload["contract_version"] == "2.0"
    assert payload["subject_type"] == "CONTROLLED_PRIVATE_PAGE_CASE"
    assert payload["public_access"] is False
    assert payload["delivery_authorization"] == "NONE"
    assert payload["buyer_label_authorization"] == "NONE"
    assert payload["unknown_gate_codes"] == ["APPLICATION_TECHNICAL_FIT"]
    assert payload["customer_side_effects"] is False
    assert "journey_id" not in payload
    assert "campaign_id" not in payload


def test_controlled_private_page_contract_accepts_exact_evidence_review_unknowns() -> None:
    values = _controlled_private_request().model_dump()
    values.update(
        {
            "admission_class": "EVIDENCE_REVIEW",
            "unknown_gate_codes": (
                "ACCOUNT_TYPE",
                "APPLICATION_TECHNICAL_FIT",
                "EXCLUSION",
            ),
        }
    )
    request = ControlledPrivatePageCreateRequestV1.model_validate(values)
    response = _controlled_private_create_result(
        admission_class="EVIDENCE_REVIEW",
        unknown_gate_codes=list(request.unknown_gate_codes),
    )
    seen: list[httpx.Request] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        seen.append(http_request)
        return _json_response(201, response)

    with _provider(handler) as provider:
        created = provider.create_controlled_private_page(request)

    assert created.admission_class == "EVIDENCE_REVIEW"
    assert created.unknown_gate_codes == request.unknown_gate_codes
    payload = json.loads(seen[0].content)
    assert payload["unknown_gate_codes"] == list(request.unknown_gate_codes)
    assert payload["recipient_label"] == ""
    assert payload["interaction_authorization"] == "NONE"


@pytest.mark.parametrize(
    "response_update",
    (
        {"subject_id": "another-case"},
        {"subject_content_hash": OTHER_CONTENT_HASH},
        {"authority_hash": OTHER_CONTENT_HASH},
        {"study_research_scope_hash": OTHER_CONTENT_HASH},
        {"qualification_supplement_hash": OTHER_CONTENT_HASH},
    ),
)
def test_controlled_private_page_response_lineage_drift_fails_closed(response_update) -> None:
    with (
        _provider(
            lambda _request: _json_response(
                201,
                _controlled_private_create_result(**response_update),
            )
        ) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.create_controlled_private_page(_controlled_private_request())

    assert caught.value.code == "CONTROLLED_PRIVATE_PAGE_CREATE_LINEAGE_MISMATCH"


def test_provider_never_retries_transport_failures_internally() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection failed", request=request)

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.create(_request())

    assert calls == 1
    assert caught.value.code == "CATALOG_PAGE_UNAVAILABLE"
    assert caught.value.category is LiveProviderErrorCategory.UPSTREAM_TRANSIENT
    assert caught.value.retryable is True


@pytest.mark.parametrize(
    "base_url",
    (
        "https://catalog.example.com:not-a-port/api/v1",
        "https://catalog.example.com:99999/api/v1",
        "http://catalog.example.com/api/v1",
        "https://user:secret@catalog.example.com/api/v1",
        "https://catalog.example.com/api/v1?ambient=true",
    ),
)
def test_catalog_base_url_rejects_ambiguous_or_insecure_configuration(
    base_url: str,
) -> None:
    with pytest.raises(ValueError):
        CatalogShowraPageProvider(
            execution_mode=ExecutionMode.LIVE,
            catalog_organization_id=CATALOG_ORGANIZATION_ID,
            base_url=base_url,
            token_provider=_TokenProvider(),
            transport=httpx.MockTransport(lambda _request: _json_response(201, _create_result())),
        )


@pytest.mark.parametrize(
    ("response", "expected_code"),
    (
        (
            httpx.Response(302, headers={"location": "https://elsewhere.example/page"}),
            "CATALOG_PAGE_REDIRECT_FORBIDDEN",
        ),
        (
            httpx.Response(
                201,
                content=b"{}",
                headers={"content-type": "text/html"},
            ),
            "CATALOG_PAGE_CONTENT_TYPE_INVALID",
        ),
        (
            httpx.Response(
                201,
                content=gzip.compress(b"{}"),
                headers={"content-type": "application/json", "content-encoding": "gzip"},
            ),
            "CATALOG_PAGE_CONTENT_ENCODING_FORBIDDEN",
        ),
        (
            httpx.Response(
                201,
                content=b"{}",
                headers={"content-type": "application/json", "set-cookie": "session=ambient"},
            ),
            "CATALOG_PAGE_COOKIE_FORBIDDEN",
        ),
        (
            httpx.Response(
                201,
                content=b"{" + b"x" * 1_024 + b"}",
                headers={"content-type": "application/json"},
            ),
            "CATALOG_PAGE_RESPONSE_TOO_LARGE",
        ),
    ),
)
def test_redirect_cookie_encoding_content_type_and_response_bounds_fail_closed(
    response: httpx.Response,
    expected_code: str,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return response

    with (
        _provider(handler, max_response_bytes=1_024) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.create(_request())

    assert calls == 1
    assert caught.value.code == expected_code
    assert caught.value.retryable is False
    assert len(provider._client.cookies) == 0


def test_each_operation_requires_its_exact_success_status() -> None:
    with (
        _provider(lambda _request: _json_response(200, _create_result())) as provider,
        pytest.raises(LiveProviderError) as create_error,
    ):
        provider.create(_request())
    assert create_error.value.code == "CATALOG_PAGE_STATUS_INVALID"

    with (
        _provider(lambda _request: _json_response(200, {})) as provider,
        pytest.raises(LiveProviderError) as disable_error,
    ):
        provider.disable(PAGE_VERSION_ID, "campaign stopped")
    assert disable_error.value.code == "CATALOG_PAGE_STATUS_INVALID"


def test_untrusted_upstream_error_code_cannot_inject_log_lines() -> None:
    with (
        _provider(
            lambda _request: _json_response(400, {"code": "BAD\nFORGED_LOG_LINE"})
        ) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.create(_request())

    assert caught.value.code == "CATALOG_PAGE_REQUEST_REJECTED"
    assert "\n" not in str(caught.value)
    assert "FORGED_LOG_LINE" not in str(caught.value)


def test_mode_full_request_validation_and_response_simulation_fail_closed() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _json_response(201, _create_result())

    sandbox_request = _request(mode=ExecutionMode.SANDBOX)
    with _provider(handler) as provider, pytest.raises(LiveProviderError) as mismatch:
        provider.create(sandbox_request)
    assert mismatch.value.code == "PAGE_EXECUTION_MODE_MISMATCH"
    assert calls == 0

    malformed = _request().model_copy(update={"recipient_name": ""})
    with _provider(handler) as provider, pytest.raises(LiveProviderError) as invalid:
        provider.create(malformed)
    assert invalid.value.code == "PAGE_CREATE_REQUEST_INVALID"
    assert calls == 0

    with (
        _provider(
            lambda _request: _json_response(201, _create_result(simulation=True))
        ) as provider,
        pytest.raises(LiveProviderError) as response_mismatch,
    ):
        provider.create(_request())
    assert response_mismatch.value.code == "PAGE_SIMULATION_FLAG_MISMATCH"


def test_recipient_fields_are_bounded_for_catalog_contract() -> None:
    values = _request().model_dump(mode="python")

    with pytest.raises(ValidationError):
        PageCreateRequest.model_validate({**values, "recipient_name": "企" * 256})

    with pytest.raises(ValidationError):
        PageCreateRequest.model_validate_json(
            json.dumps({**_request().model_dump(mode="json"), "cta_intent": "AUTO_QUOTE"})
        )


def test_provider_forwards_explicit_cta_intent_to_catalog() -> None:
    seen_payload: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payload.update(json.loads(request.content))
        return _json_response(201, _create_result())

    with _provider(handler) as provider:
        provider.create(_request(cta_intent=PageCtaIntent.DRAWING_REVIEW))

    assert seen_payload["cta_intent"] == "DRAWING_REVIEW"


@pytest.mark.parametrize(
    ("create_updates", "expected_code"),
    (
        (
            {"catalog_organization_id": "52345678-1234-4234-9234-1234567890ab"},
            "PAGE_CATALOG_ORGANIZATION_MISMATCH",
        ),
        (
            {"execution_mode": ExecutionMode.SANDBOX},
            "PAGE_EXECUTION_MODE_MISMATCH",
        ),
    ),
)
def test_response_organization_and_execution_mode_are_always_revalidated(
    create_updates: dict[str, object],
    expected_code: str,
) -> None:
    with (
        _provider(
            lambda _request: _json_response(201, _create_result(**create_updates))
        ) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.create(_request())

    assert caught.value.code == expected_code


@pytest.mark.parametrize("mode", (ExecutionMode.SANDBOX, ExecutionMode.LIVE))
def test_publish_validate_and_disable_survive_provider_instance_restart(
    mode: ExecutionMode,
) -> None:
    seen: list[httpx.Request] = []
    simulation = mode is ExecutionMode.SANDBOX

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/catalog/growth-pages"):
            return _json_response(
                201,
                _create_result(simulation=simulation, execution_mode=mode),
            )
        if request.url.path.endswith("/publish"):
            return _json_response(
                200,
                _publish_result(simulation=simulation, execution_mode=mode),
            )
        if request.url.path.endswith("/validate"):
            return _json_response(
                200,
                _validation_result(simulation=simulation, execution_mode=mode),
            )
        if request.url.path.endswith("/disable"):
            return httpx.Response(204)
        raise AssertionError(f"unexpected URL: {request.url}")

    with _provider(handler, mode=mode) as create_provider:
        created = create_provider.create(_request(mode=mode))
    with _provider(handler, mode=mode) as publish_provider:
        published = publish_provider.publish(created.page_version_id)
    with _provider(handler, mode=mode) as validate_provider:
        validated = validate_provider.validate(created.page_version_id)
    with _provider(handler, mode=mode) as disable_provider:
        disable_provider.disable(created.page_version_id, "campaign stopped")

    assert created.content_hash == published.content_hash == validated.content_hash
    assert (
        created.controlled_preview_ref
        == published.controlled_preview_ref
        == validated.controlled_preview_ref
    )
    assert len(seen) == 4
    for request in seen[1:]:
        payload = json.loads(request.content)
        assert payload["catalog_organization_id"] == CATALOG_ORGANIZATION_ID
        assert payload["execution_mode"] == mode.value


@pytest.mark.parametrize(
    ("status", "reachable", "expected_code"),
    (
        (PageStatus.READY, False, "PAGE_VALIDATION_STATE_INVALID"),
        (PageStatus.VALIDATING, False, "PAGE_VALIDATION_STATUS_INVALID"),
    ),
)
def test_validation_status_and_reachability_must_be_coherent(
    status: PageStatus,
    reachable: bool,
    expected_code: str,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _json_response(201, _create_result())
        return _json_response(
            200,
            _validation_result(status=status, reachable=reachable),
        )

    with _provider(handler) as provider:
        created = provider.create(_request())
        with pytest.raises(LiveProviderError) as caught:
            provider.validate(created.page_version_id)

    assert caught.value.code == expected_code


def test_webhook_transform_revalidates_envelope_hash_page_id_and_mode() -> None:
    payload = {"journey_ref": "journey-1", "depth": "SPEC"}
    envelope = PageWebhookEnvelope(
        event_id="page-event-1",
        provider_id=CATALOG_GROWTH_PAGE_PROVIDER_ID,
        page_version_id=PAGE_VERSION_ID,
        event_type=ProviderEventType.SPEC_VIEWED,
        occurred_at=NOW,
        payload=payload,
        payload_hash=canonical_sha256(payload),
    )

    with _provider(lambda _request: _json_response(500, {})) as live_provider:
        live_event = live_provider.handle_webhook(envelope)
        with pytest.raises(LiveProviderError) as invalid_page:
            live_provider.handle_webhook(envelope.model_copy(update={"page_version_id": "bad"}))
    with _provider(
        lambda _request: _json_response(500, {}),
        mode=ExecutionMode.SANDBOX,
    ) as sandbox_provider:
        sandbox_event = sandbox_provider.handle_webhook(envelope)

    assert live_event.simulation is False
    assert sandbox_event.simulation is True
    expected_values = live_event.model_dump(mode="python", exclude={"content_hash"})
    assert live_event.content_hash == canonical_sha256(expected_values)
    assert invalid_page.value.code == "PAGE_VERSION_ID_INVALID"

    bad_hash = envelope.model_copy(update={"payload_hash": OTHER_CONTENT_HASH})
    with (
        _provider(lambda _request: _json_response(500, {})) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.handle_webhook(bad_hash)
    assert caught.value.code == "PAGE_WEBHOOK_HASH_MISMATCH"


def test_catalog_page_provider_registry_mode_and_shadow_conformance() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return _json_response(500, {})

    with (
        _provider(handler) as live_provider,
        _provider(handler, mode=ExecutionMode.SANDBOX) as sandbox_provider,
    ):
        live_registry = ProviderRegistry(execution_mode=ExecutionMode.LIVE)
        live_registry.register_page(live_provider)
        assert live_registry.page(CATALOG_GROWTH_PAGE_PROVIDER_ID) is live_provider

        sandbox_registry = ProviderRegistry(execution_mode=ExecutionMode.SANDBOX)
        sandbox_registry.register_page(sandbox_provider)
        assert sandbox_registry.page(CATALOG_GROWTH_PAGE_PROVIDER_ID) is sandbox_provider

        with pytest.raises(ProviderRegistryError) as wrong_mode:
            sandbox_registry.register_page(live_provider)
        assert wrong_mode.value.code == "PROVIDER_MODE_MISMATCH"

        shadow_registry = ProviderRegistry(
            execution_mode=ExecutionMode.LIVE,
            purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
            network_policy_hash=f"sha256:{'c' * 64}",
        )
        with pytest.raises(ProviderRegistryError) as shadow:
            shadow_registry.register_page(live_provider)
        assert shadow.value.code == "LIVE_SHADOW_NON_SEARCH_PROVIDER_FORBIDDEN"


def test_catalog_base_url_allows_explicit_plain_http_host() -> None:
    provider = CatalogShowraPageProvider(
        execution_mode=ExecutionMode.LIVE,
        catalog_organization_id=CATALOG_ORGANIZATION_ID,
        base_url="http://catalog-api:8000/api/v1",
        token_provider=_TokenProvider(),
        plain_http_allowed_hosts=frozenset(("catalog-api",)),
        transport=httpx.MockTransport(lambda _request: _json_response(201, _create_result())),
    )
    assert provider._base_url == "http://catalog-api:8000/api/v1"
    provider.close()
