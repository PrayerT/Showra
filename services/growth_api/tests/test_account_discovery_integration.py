"""P2-2 acceptance: account discovery exact-operation ledger and persistence.

Covers the frozen operation discriminator on SearchAttempt, the discovery
control-plane dispatch, loader operation separation, and the discovery commit sink that
persists permanently UNVERIFIED candidates without any Journey/Delivery
side effects.  Buyer-evidence (V1) behaviour must be untouched.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
from datetime import timedelta
from uuid import UUID, uuid5

import psycopg
import pytest
from django.db import connection, transaction
from django.utils import timezone

from journeys.models import ProspectJourney
from market_research import live_shadow_dispatch_rpc as broker_rpc
from market_research.models import (
    LiveShadowOperationPhase,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchOperationKind,
    SearchRunStatus,
    canonical_sha256,
)
from market_research.services import (
    MarketResearchConflict,
    begin_live_shadow_tenant_scope,
    begin_search_attempt_network,
    canonical_account_discovery_operation_key,
    canonical_search_operation_key,
    commit_account_discovery_receipt,
    create_search_provider_binding,
    issue_search_provider_admission,
    load_frozen_account_discovery_execution_request,
    load_frozen_search_execution_request,
    record_candidate_observation,
    reserve_production_search_dispatch,
    start_search_run,
)
from providers.contracts import (
    DataAuthorizationBasis,
    ProviderDescriptor,
    ProviderKind,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.contracts import (
    canonical_sha256 as provider_canonical_sha256,
)
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoverySourceRefV1,
)
from providers.live_search_contracts import (
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveSearchCapabilitiesV1,
    LiveSourceAccessMethod,
    LiveSourcePolicyV1,
)
from providers.registry import (
    ProviderRegistry,
    RegistryPurpose,
)
from teams.models import ExecutionMode
from tests.test_market_research_ledger import (
    HASH_A,
    HASH_B,
    RECEIPT_HMAC_DOMAIN,
    RECEIPT_HMAC_KEY,
    RECEIPT_KEY_ID,
    RECEIPT_KEY_VERSION,
    _organization,
    _query,
    _study,
)

pytestmark = pytest.mark.django_db(transaction=True)

_DISCOVERY_VERIFIERS: dict = {}

NETWORK_WORKER_IDENTITY = "live-shadow-network-worker-v2"
_TEST_BINDING_NAMESPACE = UUID("c163cc4e-647b-5a0d-8681-87aa96291fdc")


def _direct_broker_connection():
    settings = connection.settings_dict
    return psycopg.connect(
        dbname=settings["NAME"],
        user="showra_growth_live_shadow_broker",
        password="showra_growth_live_shadow_broker",
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )


def _wait_for_dispatch_headroom(*, minimum_seconds: float = 20.0) -> None:
    """Keep wall-clock quota windows from making unrelated tests timing-sensitive."""

    now = timezone.now()
    remaining_seconds = 60.0 - now.second - (now.microsecond / 1_000_000)
    if remaining_seconds < minimum_seconds:
        threading.Event().wait(remaining_seconds + 0.1)


def _discovery_binding(organization, *, supports_fetch: bool = True):
    """Binding whose provider also implements the discovery protocol."""

    now = timezone.now()
    policy = LiveSourcePolicyV1(
        source_id="official-procurement",
        policy_version="policy-v1",
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        official_or_authorized_interface=True,
        terms_uri="https://example.test/terms",
        terms_content_hash=HASH_A,
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("personal-contact-enrichment",),
        regions=("CN-JS",),
        languages=("zh-CN",),
        retention_days=30,
        max_requests_per_minute=10,
        max_page_size=20,
        max_response_bytes=100_000,
        requires_login=False,
        requires_captcha=False,
        upstream_may_return_personal_data=True,
        persisted_personal_data=False,
        redaction_policy_version="test-redaction-v1",
        allowed_evidence_levels=(
            (
                LiveEvidenceLevel.SEARCH_METADATA_HINT,
                LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
            )
            if supports_fetch
            else (LiveEvidenceLevel.SEARCH_METADATA_HINT,)
        ),
    )
    capabilities = LiveSearchCapabilitiesV1(
        descriptor=ProviderDescriptor(
            provider_id="approved-search",
            provider_version="adapter-v1",
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ProviderExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(policy,),
        supports_fetch=supports_fetch,
        customer_write_operations=False,
        response_receipt_key_id=RECEIPT_KEY_ID,
        response_receipt_key_version=RECEIPT_KEY_VERSION,
    )

    class _DiscoveryProvider:
        def capabilities(self):
            return capabilities

        def search(self, query):  # pragma: no cover - binding-only test double
            raise NotImplementedError

        def verify_search_receipt(self, page):  # pragma: no cover - test double
            raise NotImplementedError

        def fetch(self, source):  # pragma: no cover - binding-only test double
            raise NotImplementedError

        def discover_accounts(
            self,
            request: LiveAccountDiscoveryExecutionRequestV1,
        ) -> LiveAccountDiscoveryResultPageV1:  # pragma: no cover - test double
            raise NotImplementedError

        def verify_account_discovery_receipt(
            self,
            page: LiveAccountDiscoveryResultPageV1,
        ) -> bool:
            expected = (
                "hmac-sha256:"
                + hmac.new(
                    RECEIPT_HMAC_KEY,
                    RECEIPT_HMAC_DOMAIN + page.provider_receipt_payload_hash.encode("ascii"),
                    hashlib.sha256,
                ).hexdigest()
            )
            return hmac.compare_digest(expected, page.provider_receipt_hmac)

    registry = ProviderRegistry(
        execution_mode=ProviderExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=HASH_B,
    )
    registry.register_live_search(_DiscoveryProvider())
    snapshot = registry.seal()
    binding = create_search_provider_binding(
        organization_id=organization.id,
        registry_snapshot=snapshot,
        registration=snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=policy,
        binding_version="discovery-binding-v1",
        admitted_at=now - timedelta(minutes=10),
        expires_at=now + timedelta(days=30),
    )
    _DISCOVERY_VERIFIERS[binding.id] = registry.live_search(capabilities.descriptor.provider_id)
    return binding


def _start_discovery_search(*, organization, binding, study, scheduled_for, now):
    # The run freezes the V1 research scope; the operation discriminator
    # lives on the attempt (operation_kind + execution contract), not the run.
    return start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-discovery-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query_document=_query(
            study,
            source_id=binding.source_id,
            now=now,
        ),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
    )


def _require_production_dispatch() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("Atomic dispatch capabilities require PostgreSQL")


def _production_discovery_graph(slug: str):
    _require_production_dispatch()
    organization = _organization(slug)
    binding = _discovery_binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_discovery_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:discovery:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=2,
        cost_limit_micros_per_minute=2_000,
        max_cost_micros_per_request=1_000,
        reservation_ttl_seconds=30,
    )
    _wait_for_dispatch_headroom()
    return organization, binding, study, run, admission


def _discovery_candidate(
    *,
    source_id: str,
    candidate_ref: str,
    now,
    published_at=None,
) -> LiveAccountDiscoveryCandidateObservationV1:
    source_ref = LiveAccountDiscoverySourceRefV1(
        source_ref=f"source-ref-{candidate_ref}",
        source_id=source_id,
        document_id=f"document-{candidate_ref}",
        source_uri="https://www.example.com",
        source_locator_receipt=(
            "hmac-sha256:" + hashlib.sha256(candidate_ref.encode()).hexdigest()
        ),
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        terms_content_hash=HASH_A,
        published_at=published_at,
        expires_at=None,
        captured_at=now,
        search_metadata_hash=HASH_B,
    )
    return LiveAccountDiscoveryCandidateObservationV1(
        candidate_ref=candidate_ref,
        source_id=source_id,
        legal_name_hint="江苏恒立液压股份有限公司",
        jurisdiction_hint="CN",
        registration_identifier_hint=None,
        notice_identifier=f"notice-{candidate_ref}",
        buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
        published_at=published_at,
        expires_at=None,
        source_refs=(source_ref,),
    )


def _signed_discovery_page_document(*, attempt, observations, captured_at, next_cursor):
    run = attempt.search_run
    result_set_projection = {
        "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
        "query_id": run.query_document["query_id"],
        "provider_id": run.provider_id,
        "execution_mode": "LIVE",
        "scenario_id": None,
        "observations": [item.model_dump(mode="json") for item in observations],
        "next_cursor": next_cursor,
        "raw_hit_count": len(observations),
        "accepted_hit_count": len(observations),
        "rejected_hit_count": 0,
        "rejection_reason_counts": [],
        "provider_response_hash": HASH_A,
    }
    page_payload = {
        **result_set_projection,
        "search_attempt_ref": str(attempt.id),
        "provider_binding_ref": str(run.provider_binding_id),
        "request_nonce": attempt.request_nonce,
        "provider_capabilities_hash": run.provider_binding.capability_hash,
        "query_hash": run.query_hash,
        "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
        "response_receipt_key_id": run.provider_binding.response_receipt_key_id,
        "response_receipt_key_version": run.provider_binding.response_receipt_key_version,
        "result_set_hash": provider_canonical_sha256(result_set_projection),
    }
    receipt_payload_hash = provider_canonical_sha256(page_payload)
    return {
        **page_payload,
        "provider_receipt_payload_hash": receipt_payload_hash,
        "provider_receipt_hmac": (
            "hmac-sha256:"
            + hmac.new(
                RECEIPT_HMAC_KEY,
                RECEIPT_HMAC_DOMAIN + receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        ),
    }


def _begin_dispatch_scope(dispatch) -> None:
    """Consume the ATTEMPT_DISPATCH capability exactly as the ledger does.

    The broker claim RPC requires exactly one committed dispatch intent, so
    the ledger role must begin the tenant scope (capability -> committed
    intent) in its own transaction before the broker can claim the authority.
    """

    lease = dispatch.dispatch_lease
    assert lease is not None
    assert lease.operation_phase == LiveShadowOperationPhase.ATTEMPT_DISPATCH
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_live_shadow_ledger"')
        begin_live_shadow_tenant_scope(
            raw_token=lease.raw_token,
            worker_identity=lease.worker_identity,
            purpose=lease.purpose,
            operation_ref=lease.operation_ref,
            operation_phase=lease.operation_phase,
        )


def _begin_attempt_network_as_broker(*, attempt):
    """Flip RESERVED -> RUNNING exactly as the network broker does.

    Attempt START is broker-exclusive by database contract: the broker only
    ever reaches the attempt through its three pinned SECURITY DEFINER RPCs
    (CLAIM -> ISSUE -> START) in a direct broker login.  These tests exercise
    the ledger side, so replay the exact broker RPC sequence with the trusted
    attestation authority installed by migration 0012.
    """

    authority, authority_error = broker_rpc._try_trusted_broker_attestation_authority()
    assert authority_error is None
    assert authority is not None

    def attestation_parameters(*, rpc_fqn: str, request_arguments: dict) -> tuple:
        challenge = secrets.token_hex(32)
        request_hash = broker_rpc._canonical_rpc_request_hash(
            rpc_fqn=rpc_fqn,
            arguments=request_arguments,
        )
        return (
            authority.installation_id,
            authority.key_id,
            authority.key_epoch,
            authority.key_version,
            challenge,
            request_hash,
        )

    def verified_payload(*, value: object, rpc_fqn: str, params: tuple) -> dict:
        payload, error = broker_rpc._try_verify_attested_rpc_response(
            value,
            authority=authority,
            rpc_fqn=rpc_fqn,
            challenge=params[-2],
            request_hash=params[-1],
        )
        assert error is None
        assert payload is not None
        return payload

    direct = _direct_broker_connection()
    direct.autocommit = True
    try:
        with direct.cursor() as cursor:
            cursor.execute("SELECT current_user, session_user")
            assert cursor.fetchone() == (
                "showra_growth_live_shadow_broker",
                "showra_growth_live_shadow_broker",
            )
            claim_arguments = {
                "organization_id": attempt.organization_id,
                "operation_key": attempt.operation_key,
                "ledger_worker_identity": "test-control-plane-worker-v1",
                "signer_key_id": "test-broker-signing-key",
                "signer_key_version": "v1",
                "signing_epoch": 1,
                "network_worker_identity": NETWORK_WORKER_IDENTITY,
                "temporal_namespace": "showra-live-shadow",
                "temporal_workflow_id": f"workflow:{attempt.id}",
                "temporal_workflow_run_id": f"run:{attempt.search_run_id}",
                "temporal_activity_id": "dispatch-network-request",
                "temporal_activity_attempt": 1,
                "temporal_scheduled_at": attempt.reserved_at,
                "ttl_seconds": 60,
            }
            claim_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_CLAIM,
                request_arguments=claim_arguments,
            )
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_claim_network_dispatch_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s, %s)",
                (*claim_arguments.values(), *claim_attestation),
            )
            claimed = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_CLAIM,
                params=claim_attestation,
            )
            assert claimed["state"] in {"CLAIMED", "ALREADY_CLAIMED"}
            authorization = claimed["authorization"]
            authorization_id = UUID(authorization["authorization_id"])
            binding_id = uuid5(
                _TEST_BINDING_NAMESPACE,
                f"{authorization_id}:epoch:{authorization['signing_epoch']}",
            )
            request_object_hash = canonical_sha256(
                {"authorization_id": str(authorization_id), "kind": "encrypted-object"}
            )
            request_plaintext_hash = canonical_sha256(
                {"authorization_id": str(authorization_id), "kind": "plaintext"}
            )
            request_lineage_hash = canonical_sha256(
                {"authorization_hash": authorization["authorization_hash"], "kind": "lineage"}
            )
            capability_token_sha256 = canonical_sha256(
                {
                    "authorization_hash": authorization["authorization_hash"],
                    "request_lineage_hash": request_lineage_hash,
                    "kind": "bound-capability",
                }
            )
            request_object_ref = "transfer-object:" + request_object_hash.removeprefix("sha256:")
            binding_document = {
                "authorization_hash": authorization["authorization_hash"],
                "authorization_id": authorization["authorization_id"],
                "authorization_ref": authorization["authorization_ref"],
                "binding_id": str(binding_id),
                "binding_ref": (
                    f"network-dispatch-envelope:{authorization_id}:"
                    f"epoch:{authorization['signing_epoch']}"
                ),
                "capability_token_sha256": capability_token_sha256,
                "expires_at": authorization["expires_at"],
                "initial_status": "ISSUED",
                "issued_at": authorization["issued_at"],
                "jti": authorization["jti"],
                "network_worker_identity": authorization["network_worker_identity"],
                "request_lineage_hash": request_lineage_hash,
                "request_object_hash": request_object_hash,
                "request_object_ref": request_object_ref,
                "request_plaintext_hash": request_plaintext_hash,
                "schema_version": "showra.growth.network-dispatch-envelope-binding.v2",
                "signer_key_id": authorization["signer_key_id"],
                "signer_key_version": authorization["signer_key_version"],
                "signing_epoch": authorization["signing_epoch"],
            }
            binding_hash = canonical_sha256(binding_document)
            issue_arguments = {
                "organization_id": attempt.organization_id,
                "authorization_id": authorization_id,
                "binding_id": binding_id,
                "request_object_ref": request_object_ref,
                "request_object_hash": request_object_hash,
                "request_plaintext_hash": request_plaintext_hash,
                "request_lineage_hash": request_lineage_hash,
                "capability_token_sha256": capability_token_sha256,
                "binding_hash": binding_hash,
                "signature_b64": "A" * 86 + "==",
            }
            issue_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_ISSUE,
                request_arguments=issue_arguments,
            )
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_issue_network_dispatch_envelope_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s, %s)",
                (*issue_arguments.values(), *issue_attestation),
            )
            issued_binding = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_ISSUE,
                params=issue_attestation,
            )
            assert issued_binding["state"] in {"ISSUED", "ALREADY_ISSUED"}
            assert issued_binding["binding"]["binding_hash"] == binding_hash
            start_arguments = {
                "organization_id": attempt.organization_id,
                "jti": UUID(authorization["jti"]),
                "authorization_hash": authorization["authorization_hash"],
                "binding_hash": binding_hash,
                "capability_token_sha256": capability_token_sha256,
            }
            start_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_START,
                request_arguments=start_arguments,
            )
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_start_network_dispatch_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*start_arguments.values(), *start_attestation),
            )
            started = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_START,
                params=start_attestation,
            )
            assert started["disposition"] in {"STARTED", "ALREADY_STARTED"}
            assert started["committed_start"]["binding_id"] == str(binding_id)
    finally:
        direct.close()


def _reserve_and_begin_discovery(*, run, now):
    _require_production_dispatch()
    dispatch = reserve_production_search_dispatch(
        organization_id=run.organization_id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        ledger_worker_identity="test-control-plane-worker-v1",
        operation_kind=SearchOperationKind.ACCOUNT_DISCOVERY,
    )
    attempt = dispatch.attempt
    if dispatch.state == "ALREADY_COMMITTED":
        # Terminal retry: the attempt already produced its frozen page
        # receipt; the broker must not replay START on a settled attempt, so
        # the caller proceeds straight to the idempotent commit.
        return attempt
    if connection.vendor == "postgresql":
        _begin_dispatch_scope(dispatch)
        _begin_attempt_network_as_broker(attempt=attempt)
        attempt.refresh_from_db()
        return attempt
    begin_search_attempt_network(
        organization_id=run.organization_id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )
    return attempt


def _commit_discovery_page(*, organization, run, now, candidate):
    attempt = _reserve_and_begin_discovery(run=run, now=now)
    # The provider page is captured after the broker START commit: the page
    # timestamp must follow the database-side network start time recorded by
    # the START RPC, not the pre-START application clock (a page that
    # predates network start is rejected as a live-ledger violation).
    captured_at = attempt.network_started_at + timedelta(microseconds=1)
    # The frozen page contract requires every observation source ref to
    # share the page captured_at, so re-stamp the refs onto the page time.
    candidate = candidate.model_copy(
        update={
            "source_refs": tuple(
                ref.model_copy(update={"captured_at": captured_at}) for ref in candidate.source_refs
            )
        }
    )
    result_page = LiveAccountDiscoveryResultPageV1.model_validate_json(
        json.dumps(
            _signed_discovery_page_document(
                attempt=attempt,
                observations=[candidate],
                captured_at=captured_at,
                next_cursor=None,
            ),
            ensure_ascii=False,
        )
    )
    return commit_account_discovery_receipt(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        result_page=result_page,
        receipt_verifier=_DISCOVERY_VERIFIERS[run.provider_binding_id],
        actual_cost_micros=80,
    ), attempt


def test_canonical_account_discovery_operation_key_is_distinct() -> None:
    run_id = "ffc15ad8-b544-4d34-91fa-0431759279fc"
    discovery_key = canonical_account_discovery_operation_key(
        search_run_id=run_id,
        page_ordinal=1,
        attempt_ordinal=2,
    )
    assert discovery_key == f"live-account-discovery:{run_id}:page:1:attempt:2"
    assert discovery_key != canonical_search_operation_key(
        search_run_id=run_id,
        page_ordinal=1,
        attempt_ordinal=2,
    )
    with pytest.raises(MarketResearchConflict):
        canonical_account_discovery_operation_key(
            search_run_id="not-a-uuid",
            page_ordinal=1,
            attempt_ordinal=1,
        )
    with pytest.raises(MarketResearchConflict):
        canonical_account_discovery_operation_key(
            search_run_id=run_id,
            page_ordinal=0,
            attempt_ordinal=1,
        )


def test_operation_kind_enum_values() -> None:
    assert SearchOperationKind.BUYER_EVIDENCE_SEARCH.value == "BUYER_EVIDENCE_SEARCH"
    assert SearchOperationKind.ACCOUNT_DISCOVERY.value == "ACCOUNT_DISCOVERY"


def test_production_account_discovery_reserve_freezes_discovery_request() -> None:
    organization, _binding_row, _study_row, run, admission = _production_discovery_graph(
        "discovery-reserve-freeze"
    )
    dispatch = reserve_production_search_dispatch(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        ledger_worker_identity="test-control-plane-worker-v1",
        operation_kind=SearchOperationKind.ACCOUNT_DISCOVERY,
    )
    attempt = dispatch.attempt
    assert attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
    assert attempt.operation_key.startswith("live-account-discovery:")
    assert attempt.provider_admission_id == admission.id
    assert (
        attempt.execution_request_document["contract_version"]
        == "live-account-discovery-execution-v1"
    )
    request = LiveAccountDiscoveryExecutionRequestV1.model_validate_json(
        json.dumps(attempt.execution_request_document, ensure_ascii=False)
    )
    assert request.search_attempt_ref == str(attempt.id)
    assert request.query_hash == attempt.query_hash
    assert request.request_nonce == attempt.request_nonce
    assert run.status == SearchRunStatus.RUNNING


def test_search_loader_rejects_discovery_attempt() -> None:
    organization, _binding_row, _study_row, run, _admission_row = _production_discovery_graph(
        "loader-block-discovery"
    )
    now = timezone.now()
    attempt = _reserve_and_begin_discovery(run=run, now=now)
    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_LOADER_OPERATION_KIND_MISMATCH",
    ):
        load_frozen_search_execution_request(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
        )


def test_discovery_loader_rejects_search_attempt() -> None:
    _require_production_dispatch()
    organization = _organization("loader-block-search")
    binding = _discovery_binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-search-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query_document=_query(
            study,
            source_id=binding.source_id,
            now=now,
        ),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:search:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=2,
        cost_limit_micros_per_minute=2_000,
        max_cost_micros_per_request=1_000,
        reservation_ttl_seconds=30,
    )
    _wait_for_dispatch_headroom()
    dispatch = reserve_production_search_dispatch(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        ledger_worker_identity="test-control-plane-worker-v1",
    )
    attempt = dispatch.attempt
    assert attempt.operation_kind == SearchOperationKind.BUYER_EVIDENCE_SEARCH
    if connection.vendor == "postgresql":
        _begin_dispatch_scope(dispatch)
        _begin_attempt_network_as_broker(attempt=attempt)
        attempt.refresh_from_db()
    else:
        begin_search_attempt_network(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            network_started_at=now,
        )
    with pytest.raises(
        MarketResearchConflict,
        match="ACCOUNT_DISCOVERY_LOADER_OPERATION_KIND_MISMATCH",
    ):
        load_frozen_account_discovery_execution_request(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
        )


def test_commit_account_discovery_receipt_persists_unverified_candidates() -> None:
    organization, _binding_row, _study_row, run, _admission_row = _production_discovery_graph(
        "discovery-commit-persist"
    )
    now = timezone.now()
    candidate = _discovery_candidate(
        source_id=run.source_id,
        candidate_ref="candidate-constant-001",
        now=now,
    )
    receipt, attempt = _commit_discovery_page(
        organization=organization,
        run=run,
        now=now,
        candidate=candidate,
    )
    assert receipt.candidate_count == 1
    assert receipt.result_page_document["contract_version"] == (
        LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
    )
    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    run.refresh_from_db()
    assert run.candidate_count == 1
    assert run.page_count == 1

    observation = SearchCandidateObservation.objects.get(
        organization_id=organization.id,
        search_run=run,
    )
    assert observation.legal_name_hint == "江苏恒立液压股份有限公司"
    assert observation.buyer_signal_type_hint == LiveBuyerSignalType.UNKNOWN.value
    assert observation.official_domain_hint == ""
    assert observation.sanitized_snippet == ""
    assert observation.published_at is None
    assert observation.simulation is False
    assert observation.execution_mode == ExecutionMode.LIVE

    # Discovery must never admit a Journey or touch Delivery.
    assert ProspectJourney.objects.filter(organization_id=organization.id).count() == 0
    assert (
        not SearchCandidateObservation.objects.filter(
            organization_id=organization.id,
        )
        .exclude(buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN.value)
        .exists()
    )


def test_discovery_commit_rejects_buyer_evidence_attempt() -> None:
    _require_production_dispatch()
    organization = _organization("discovery-commit-reject-search")
    binding = _discovery_binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-search-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query_document=_query(
            study,
            source_id=binding.source_id,
            now=now,
        ),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:search:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=2,
        cost_limit_micros_per_minute=2_000,
        max_cost_micros_per_request=1_000,
        reservation_ttl_seconds=30,
    )
    _wait_for_dispatch_headroom()
    dispatch = reserve_production_search_dispatch(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        ledger_worker_identity="test-control-plane-worker-v1",
    )
    attempt = dispatch.attempt
    if connection.vendor == "postgresql":
        _begin_dispatch_scope(dispatch)
        _begin_attempt_network_as_broker(attempt=attempt)
        attempt.refresh_from_db()
    else:
        begin_search_attempt_network(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            network_started_at=now,
        )
    with pytest.raises(
        MarketResearchConflict,
        match="DISCOVERY_COMMIT_OPERATION_KIND_MISMATCH",
    ):
        commit_account_discovery_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page={},
            receipt_verifier=_DISCOVERY_VERIFIERS[run.provider_binding_id],
        )


def test_discovery_candidate_cannot_carry_a_buyer_signal() -> None:
    organization, _binding_row, _study_row, run, _admission_row = _production_discovery_graph(
        "discovery-candidate-no-signal"
    )
    now = timezone.now()
    candidate = _discovery_candidate(
        source_id=run.source_id,
        candidate_ref="candidate-constant-002",
        now=now,
    )
    receipt, _attempt = _commit_discovery_page(
        organization=organization,
        run=run,
        now=now,
        candidate=candidate,
    )
    # Any non-UNKNOWN candidate must be rejected by the frozen DTO.
    with pytest.raises(MarketResearchConflict, match="INVALID_LIVE_SEARCH_CANDIDATE"):
        record_candidate_observation(
            organization_id=organization.id,
            search_run_id=run.id,
            page_receipt_id=receipt.id,
            provider_candidate_ref="candidate-constant-003",
            source_id=run.source_id,
            legal_name_hint="江苏恒立液压股份有限公司",
            jurisdiction_hint="CN",
            registration_identifier_hint=None,
            official_domain_hint=None,
            notice_identifier="notice-buyer-signal",
            notice_title="Public corporate identity metadata",
            buyer_signal_type_hint="STRONG",
            published_at=None,
            expires_at=None,
            sanitized_snippet=None,
            source_refs=[candidate.source_refs[0]],
            operation_kind=SearchOperationKind.ACCOUNT_DISCOVERY,
        )


def test_discovery_commit_is_idempotent() -> None:
    organization, _binding_row, _study_row, run, _admission_row = _production_discovery_graph(
        "discovery-commit-idempotent"
    )
    now = timezone.now()
    candidate = _discovery_candidate(
        source_id=run.source_id,
        candidate_ref="candidate-constant-004",
        now=now,
    )
    first, _attempt = _commit_discovery_page(
        organization=organization,
        run=run,
        now=now,
        candidate=candidate,
    )
    second, _attempt = _commit_discovery_page(
        organization=organization,
        run=run,
        now=now,
        candidate=candidate,
    )
    assert first.id == second.id
    assert (
        SearchCandidateObservation.objects.filter(
            organization_id=organization.id,
            search_run=run,
        ).count()
        == 1
    )
