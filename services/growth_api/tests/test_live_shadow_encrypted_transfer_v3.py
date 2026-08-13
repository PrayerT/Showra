from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from growth_runtime.live_shadow_encrypted_transfer import (
    AuthorizedEncryptedNetworkV3,
    CommittedNetworkDispatchStartV3,
    EncryptedTransferError,
    FrozenNetworkDispatchExecutionPayloadV3,
    LedgerAuthorizedEncryptedNetworkTransferV3,
    NetworkDispatchAuthorizationV3,
    NetworkDispatchBrokerAuthorityRegistryV3,
    NetworkDispatchOperationKindV3,
    NetworkDispatchOutcomeV3,
    NetworkDispatchProviderReceiptVerifierKeyringV3,
    NetworkDispatchProviderRegistryV3,
    NetworkDispatchProviderRuntimeV3,
    NetworkDispatchSearchOutcomeStatus,
    NetworkDispatchWorkflowPolicyV3,
    StagedNetworkDispatchRequestV3,
    StartedNetworkDispatchBindingEvidenceV3,
    TransferDirection,
    TransferObjectState,
    _frozen_network_dispatch_execution_payload_plaintext_v3,
    _open_authorized_execution_request_v3,
    _parse_frozen_network_dispatch_execution_payload_v3,
    account_discovery_source_policy_set_hash_v3,
    network_dispatch_authorization_hash_v3,
    search_execution_lineage_v3_from_authorization,
)
from providers.contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import (
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
    LiveSourceAccessMethod,
    LiveSourcePolicyV1,
)
from tests.test_live_shadow_encrypted_transfer_v2 import _fixture, _V2Fixture


def _account_discovery_capabilities(
    fixture: _V2Fixture,
) -> LiveAccountDiscoveryCapabilitiesV2:
    manifest = fixture.binding_manifest
    return LiveAccountDiscoveryCapabilitiesV2(
        descriptor=ProviderDescriptor(
            provider_id=manifest.provider_id,
            provider_version=manifest.provider_version,
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(
            LiveSourcePolicyV1(
                source_id=manifest.source_id,
                policy_version="account-discovery-source-policy-v2",
                access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
                authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
                terms_uri="https://example.test/account-discovery-terms",
                terms_content_hash=canonical_sha256({"terms": "account-discovery-v2"}),
                allowed_purposes=("account-discovery-research",),
                prohibited_purposes=("personal-contact-enrichment",),
                regions=("CN-JS",),
                languages=("zh-CN",),
                retention_days=30,
                max_requests_per_minute=10,
                max_page_size=10,
                max_response_bytes=100_000,
                upstream_may_return_personal_data=False,
                redaction_policy_version="redaction-v2",
            ),
        ),
        supported_source_types=(
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
        ),
        supported_languages=("zh-CN",),
        max_page_size=10,
        max_cost_micros_per_execution=100_000,
        response_receipt_key_id=manifest.response_receipt_key_id,
        response_receipt_key_version=manifest.response_receipt_key_version,
    )


def _execution_request(
    fixture: _V2Fixture,
    operation_kind: NetworkDispatchOperationKindV3,
    account_discovery_capabilities: LiveAccountDiscoveryCapabilitiesV2 | None = None,
) -> LiveSearchExecutionRequestV1 | LiveAccountDiscoveryExecutionRequestV2:
    if operation_kind is NetworkDispatchOperationKindV3.SEARCH:
        return fixture.execution_request
    assert account_discovery_capabilities is not None
    query = LiveAccountDiscoveryQueryV2(
        query_id="account-discovery-query:network-v3",
        query_plan_ref="account-query-plan:network-v3",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref="agent-artifact:network-v3",
        query_plan_artifact_hash="2" * 64,
        variant_id="query-variant:network-v3",
        intent_code="DIRECT_ACCOUNT_DISCOVERY",
        product_snapshot_ref="product-snapshot:network-v3",
        product_snapshot_hash="3" * 64,
        source_ids=(fixture.binding_manifest.source_id,),
        product_terms=("粉末冶金齿轮",),
        application_terms=("电动工具传动",),
        direct_account_role_terms=("电动工具OEM",),
        negative_terms=("贸易中间商",),
        regions=("CN-JS",),
        language="zh-CN",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        page_size=10,
        max_pages=1,
        max_calls=1,
        max_cost_micros=100_000,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        evidence_goal_codes=("DIRECT_ACCOUNT_ROLE",),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )
    return LiveAccountDiscoveryExecutionRequestV2(
        search_attempt_ref=fixture.execution_request.search_attempt_ref,
        provider_binding_ref=fixture.execution_request.provider_binding_ref,
        request_nonce=fixture.execution_request.request_nonce,
        provider_capabilities_hash=canonical_sha256(account_discovery_capabilities),
        query_hash=canonical_sha256(query),
        query=query,
    )


def _authorization(
    fixture: _V2Fixture,
    *,
    operation_kind: NetworkDispatchOperationKindV3,
    execution_request: (
        LiveSearchExecutionRequestV1
        | LiveAccountDiscoveryExecutionRequestV1
        | LiveAccountDiscoveryExecutionRequestV2
    ),
    account_discovery_capabilities: LiveAccountDiscoveryCapabilitiesV2 | None = None,
) -> NetworkDispatchAuthorizationV3:
    values = fixture.authorization.model_dump(exclude={"authorization_hash", "schema_version"})
    values.update(
        {
            "operation_kind": operation_kind,
            "execution_request_hash": canonical_sha256(execution_request),
            # Deliberately retain the V2 search-looking key. V3 routing must use
            # operation_kind and must never infer a route from this string.
            "operation_key": fixture.authorization.operation_key,
        }
    )
    if account_discovery_capabilities is not None:
        values.update(
            {
                "provider_capability_hash": canonical_sha256(account_discovery_capabilities),
                "query_hash": execution_request.query_hash,
                "source_policy_hash": canonical_sha256(
                    account_discovery_capabilities.source_policies[0]
                ),
                "source_policy_set_hash": account_discovery_source_policy_set_hash_v3(
                    account_discovery_capabilities
                ),
            }
        )
    hash_document = fixture.authorization.model_dump(
        mode="json",
        exclude={"authorization_hash", "schema_version"},
    )
    hash_document.update(
        {
            "schema_version": "showra.growth.network-dispatch-authorization.v3",
            "operation_kind": operation_kind.value,
            "execution_request_hash": canonical_sha256(execution_request),
            "operation_key": fixture.authorization.operation_key,
        }
    )
    if account_discovery_capabilities is not None:
        hash_document.update(
            {
                "provider_capability_hash": canonical_sha256(account_discovery_capabilities),
                "query_hash": execution_request.query_hash,
                "source_policy_hash": canonical_sha256(
                    account_discovery_capabilities.source_policies[0]
                ),
                "source_policy_set_hash": account_discovery_source_policy_set_hash_v3(
                    account_discovery_capabilities
                ),
            }
        )
    return NetworkDispatchAuthorizationV3(
        **values,
        authorization_hash=network_dispatch_authorization_hash_v3(hash_document),
    )


def _v3_runtime(
    tmp_path: Path,
    *,
    operation_kind: NetworkDispatchOperationKindV3,
) -> tuple[
    _V2Fixture,
    NetworkDispatchAuthorizationV3,
    LiveSearchExecutionRequestV1 | LiveAccountDiscoveryExecutionRequestV2,
    NetworkDispatchBrokerAuthorityRegistryV3,
    LedgerAuthorizedEncryptedNetworkTransferV3,
    AuthorizedEncryptedNetworkV3,
]:
    fixture = _fixture(tmp_path)
    discovery_capabilities = (
        _account_discovery_capabilities(fixture)
        if operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
        else None
    )
    request = _execution_request(fixture, operation_kind, discovery_capabilities)
    authorization = _authorization(
        fixture,
        operation_kind=operation_kind,
        execution_request=request,
        account_discovery_capabilities=discovery_capabilities,
    )
    authority_registry = NetworkDispatchBrokerAuthorityRegistryV3(
        authorities=fixture.registry.authorities,
        active_identity=fixture.registry.active_identity,
    )
    verifier_keyring = authority_registry.verifier_keyring()
    receipt_keyring = NetworkDispatchProviderReceiptVerifierKeyringV3(
        no_socket_keyring=fixture.receipt_keyring,
        account_discovery_capabilities_v2=(
            (discovery_capabilities,) if discovery_capabilities is not None else ()
        ),
    )
    provider_registry = NetworkDispatchProviderRegistryV3(
        registrations=(
            NetworkDispatchProviderRuntimeV3(
                binding_manifest=fixture.binding_manifest,
                provider=fixture.provider,
                account_discovery_capabilities_v2=discovery_capabilities,
            ),
        ),
        no_socket_registry=fixture.provider_registry,
    )
    ledger = LedgerAuthorizedEncryptedNetworkTransferV3(
        store=fixture.store,
        keys=fixture.ledger._keys,
        authority_registry=authority_registry,
        verifier_keyring=verifier_keyring,
        provider_receipt_keyring=receipt_keyring,
        clock=fixture.clock,
    )
    network = AuthorizedEncryptedNetworkV3(
        store=fixture.store,
        keys=fixture.network._keys,
        verifier_keyring=verifier_keyring,
        provider_registry=provider_registry,
        organization_id=fixture.organization_id,
        workload_identity=authorization.network_worker_identity,
        clock=fixture.clock,
    )
    return fixture, authorization, request, authority_registry, ledger, network


def _stage_and_start(
    *,
    fixture: _V2Fixture,
    authorization: NetworkDispatchAuthorizationV3,
    request: LiveSearchExecutionRequestV1 | LiveAccountDiscoveryExecutionRequestV2,
    authority_registry: NetworkDispatchBrokerAuthorityRegistryV3,
    ledger: LedgerAuthorizedEncryptedNetworkTransferV3,
) -> tuple[StagedNetworkDispatchRequestV3, StartedNetworkDispatchBindingEvidenceV3]:
    staged = ledger.stage_execution_request(
        authorization=authorization,
        execution_request=request,
        binding_id=UUID("a0000000-0000-4000-8000-000000000003"),
    )
    committed = CommittedNetworkDispatchStartV3(
        operation_kind=authorization.operation_kind,
        organization_id=authorization.organization_id,
        authorization_id=authorization.authorization_id,
        authorization_hash=authorization.authorization_hash,
        binding_id=staged.binding.binding_id,
        binding_hash=staged.binding.binding_hash,
        jti=authorization.jti,
        search_attempt_id=authorization.search_attempt_id,
        operation_key=authorization.operation_key,
        network_worker_identity=authorization.network_worker_identity,
        started_at=fixture.now,
        expires_at=authorization.expires_at,
        signer_key_id=authorization.signer_key_id,
        signer_key_version=authorization.signer_key_version,
        signing_epoch=authorization.signing_epoch,
    )
    started = authority_registry.sign_committed_start(
        authorization=authorization,
        binding=staged.binding,
        committed_start=committed,
    )
    return staged, started


def test_account_discovery_request_reaches_signed_explicit_result(
    tmp_path: Path,
) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    opened_request = _open_authorized_execution_request_v3(
        request_ref=staged.request_ref,
        binding=staged.binding,
        blob=fixture.store.read_verified(staged.request_ref),
        keys=fixture.network._keys,
        now=fixture.now,
    )

    outcome = network.execute_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    payload = ledger.open_result(
        staged_request=staged,
        started_binding=started,
        result_ref=outcome.result_ref,
    )

    assert outcome == NetworkDispatchOutcomeV3(
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
        status=NetworkDispatchSearchOutcomeStatus.RESULT_STAGED,
        result_ref=outcome.result_ref,
    )
    assert outcome.result_ref.direction is TransferDirection.SEARCH_RESULT
    assert type(opened_request) is LiveAccountDiscoveryExecutionRequestV2
    assert opened_request == request
    assert opened_request.query.model_dump(mode="json") == request.query.model_dump(mode="json")
    assert payload.operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
    assert type(payload.result_page) is LiveAccountDiscoveryResultPageV2
    assert payload.result_page.contract_version == "live-account-discovery-contract-v2"
    assert payload.result_page.query_plan_ref == request.query.query_plan_ref
    assert payload.result_page.query_plan_artifact_hash == (request.query.query_plan_artifact_hash)
    assert fixture.provider.search_call_count == 1
    assert fixture.provider.account_discovery_v2_call_count == 1
    assert network.production_network_hard_blocked is True
    ledger.commit_result(
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
        result_ref=outcome.result_ref,
    )
    assert fixture.store.state(outcome.result_ref.object_ref) is TransferObjectState.COMMITTED
    recovered = network.execute_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    assert recovered.status is NetworkDispatchSearchOutcomeStatus.RESULT_RECOVERED
    assert recovered.result_ref == outcome.result_ref
    assert fixture.provider.search_call_count == 1
    assert fixture.provider.account_discovery_v2_call_count == 1


def test_search_uses_search_registry_route_with_same_v3_contract(tmp_path: Path) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.SEARCH,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    outcome = network.execute_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    payload = ledger.open_result(
        staged_request=staged,
        started_binding=started,
        result_ref=outcome.result_ref,
    )

    assert payload.operation_kind is NetworkDispatchOperationKindV3.SEARCH
    assert type(payload.result_page) is LiveSearchResultPageV1
    assert payload.result_page.contract_version == "live-search-contract-v1"


def test_wrong_request_contract_is_rejected_before_staging(tmp_path: Path) -> None:
    fixture, authorization, _request, _registry, ledger, _network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )

    with pytest.raises(EncryptedTransferError, match="TRANSFER_V3_REQUEST_OPERATION_MISMATCH"):
        ledger.stage_execution_request(
            authorization=authorization,
            execution_request=fixture.execution_request,
            binding_id=UUID("a0000000-0000-4000-8000-000000000004"),
        )

    assert fixture.provider.search_call_count == 0


def test_legacy_v1_account_discovery_is_decode_only_and_rejected_for_new_dispatch(
    tmp_path: Path,
) -> None:
    fixture, _authorization_v2, _request_v2, _registry, ledger, _network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    legacy_request = LiveAccountDiscoveryExecutionRequestV1(
        search_attempt_ref=fixture.execution_request.search_attempt_ref,
        provider_binding_ref=fixture.execution_request.provider_binding_ref,
        request_nonce=fixture.execution_request.request_nonce,
        provider_capabilities_hash=fixture.execution_request.provider_capabilities_hash,
        query_hash=fixture.execution_request.query_hash,
        query=fixture.execution_request.query,
    )
    legacy_authorization = _authorization(
        fixture,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
        execution_request=legacy_request,
    )
    legacy_lineage = search_execution_lineage_v3_from_authorization(legacy_authorization)
    legacy_payload = FrozenNetworkDispatchExecutionPayloadV3(
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
        lineage=legacy_lineage,
        dispatch_authorization=legacy_authorization,
        dispatch_capability_token="A" * 43,
        execution_request=legacy_request,
    )
    parsed = _parse_frozen_network_dispatch_execution_payload_v3(
        _frozen_network_dispatch_execution_payload_plaintext_v3(legacy_payload)
    )

    assert parsed == legacy_payload
    assert type(parsed.execution_request) is LiveAccountDiscoveryExecutionRequestV1
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_REQUEST_OPERATION_MISMATCH",
    ):
        ledger.stage_execution_request(
            authorization=legacy_authorization,
            execution_request=legacy_request,
            binding_id=UUID("a0000000-0000-4000-8000-000000000009"),
        )
    assert fixture.provider.search_call_count == 0

    class _LegacyV1OnlyProvider:
        def search(self, *, request, captured_at):
            del request, captured_at
            raise AssertionError("must not execute")

        def discover_accounts(self, *, request, captured_at):
            del request, captured_at
            raise AssertionError("must not execute")

    with pytest.raises(ValueError, match="production Provider registration remains hard-blocked"):
        NetworkDispatchProviderRuntimeV3(
            binding_manifest=fixture.binding_manifest,
            provider=_LegacyV1OnlyProvider(),  # type: ignore[arg-type]
            account_discovery_capabilities_v2=_account_discovery_capabilities(fixture),
        )


@pytest.mark.parametrize("tamper_field", ("query", "provider_capabilities_hash"))
def test_v2_query_and_provider_capability_tamper_fail_before_staging(
    tmp_path: Path,
    tamper_field: str,
) -> None:
    fixture, authorization, request, _registry, ledger, _network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    assert type(request) is LiveAccountDiscoveryExecutionRequestV2
    if tamper_field == "query":
        tampered_query = request.query.model_copy(update={"negative_terms": ("伪造变体",)})
        tampered_request = request.model_copy(
            update={
                "query": tampered_query,
                "query_hash": canonical_sha256(tampered_query),
            }
        )
    else:
        tampered_request = request.model_copy(
            update={"provider_capabilities_hash": canonical_sha256({"tampered": True})}
        )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_EXECUTION_AUTHORITY_MISMATCH",
    ):
        ledger.stage_execution_request(
            authorization=authorization,
            execution_request=tampered_request,
            binding_id=UUID("a0000000-0000-4000-8000-000000000010"),
        )
    assert fixture.provider.account_discovery_v2_call_count == 0


def test_registry_rejects_v2_capability_drift_before_claim_or_provider_call(
    tmp_path: Path,
) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    runtime = network._provider_registry.registrations[0]
    capabilities = runtime.account_discovery_capabilities_v2
    assert capabilities is not None
    object.__setattr__(
        runtime,
        "account_discovery_capabilities_v2",
        capabilities.model_copy(update={"max_cost_micros_per_execution": 99_999}),
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_PROVIDER_EXECUTABLE_MISMATCH",
    ):
        network.execute_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.account_discovery_v2_call_count == 0


def test_authorization_operation_tamper_is_rejected_by_hash(tmp_path: Path) -> None:
    _fixture_v2, authorization, request, _registry, ledger, _network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    tampered = authorization.model_copy(
        update={"operation_kind": NetworkDispatchOperationKindV3.SEARCH}
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_DISPATCH_AUTHORIZATION_INVALID",
    ):
        ledger.stage_execution_request(
            authorization=tampered,
            execution_request=request,
            binding_id=UUID("a0000000-0000-4000-8000-000000000005"),
        )


def test_cross_operation_result_and_commit_routes_are_rejected(tmp_path: Path) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    outcome = network.execute_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    crossed = outcome.result_ref.model_copy(
        update={"operation_kind": NetworkDispatchOperationKindV3.SEARCH}
    )

    with pytest.raises(EncryptedTransferError, match="TRANSFER_V3_RESULT_OPERATION_MISMATCH"):
        ledger.open_result(
            staged_request=staged,
            started_binding=started,
            result_ref=crossed,
        )
    with pytest.raises(EncryptedTransferError, match="TRANSFER_V3_RESULT_OPERATION_MISMATCH"):
        ledger.commit_result(
            operation_kind=NetworkDispatchOperationKindV3.SEARCH,
            result_ref=outcome.result_ref,
        )


def test_started_binding_cross_operation_tamper_fails_before_provider_io(
    tmp_path: Path,
) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    tampered = started.model_copy(update={"operation_kind": NetworkDispatchOperationKindV3.SEARCH})

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_DISPATCH_START_EVIDENCE_INVALID",
    ):
        network.execute_once(
            request_ref=staged.request_ref,
            started_binding=tampered,
        )
    assert fixture.provider.search_call_count == 0


@pytest.mark.parametrize("lineage_field", ("query_hash", "provider_capabilities_hash"))
def test_start_binding_freezes_v2_query_and_capability_hashes_before_claim_or_io(
    tmp_path: Path,
    lineage_field: str,
) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    tampered_lineage = staged.request_ref.lineage.model_copy(
        update={lineage_field: canonical_sha256({"tampered": lineage_field})}
    )
    tampered_ref = staged.request_ref.model_copy(
        update={
            "lineage": tampered_lineage,
            "lineage_hash": canonical_sha256(tampered_lineage),
        }
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V3_DISPATCH_BINDING_MISMATCH",
    ):
        network.execute_once(
            request_ref=tampered_ref,
            started_binding=started,
        )
    assert fixture.provider.account_discovery_v2_call_count == 0


def test_workflow_retry_policy_is_explicitly_one_and_keeps_hard_block() -> None:
    policy = NetworkDispatchWorkflowPolicyV3(maximum_attempts=1)
    assert policy.maximum_attempts == 1
    assert policy.production_network_hard_blocked is True

    with pytest.raises(ValidationError):
        NetworkDispatchWorkflowPolicyV3(maximum_attempts=2)


@pytest.mark.parametrize(
    "value",
    ["live-search:anything", "account-discovery:anything", "totally-unrelated"],
)
def test_operation_key_text_never_changes_account_discovery_route(
    tmp_path: Path,
    value: str,
) -> None:
    fixture, authorization, request, registry, ledger, network = _v3_runtime(
        tmp_path,
        operation_kind=NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY,
    )
    values = authorization.model_dump(exclude={"authorization_hash"})
    values["operation_key"] = value
    hash_document = authorization.model_dump(mode="json", exclude={"authorization_hash"})
    hash_document["operation_key"] = value
    routed_authorization = NetworkDispatchAuthorizationV3(
        **values,
        authorization_hash=network_dispatch_authorization_hash_v3(hash_document),
    )
    staged, started = _stage_and_start(
        fixture=fixture,
        authorization=routed_authorization,
        request=request,
        authority_registry=registry,
        ledger=ledger,
    )
    outcome = network.execute_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    payload = ledger.open_result(
        staged_request=staged,
        started_binding=started,
        result_ref=outcome.result_ref,
    )

    assert payload.operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
    assert type(payload.result_page) is LiveAccountDiscoveryResultPageV2
    assert isinstance(payload.result_page.captured_at, datetime)
