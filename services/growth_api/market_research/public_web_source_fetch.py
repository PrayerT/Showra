"""Composition helpers for bounded canonical SourceFetch of public company HTML."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

from django.utils import timezone

from market_research.canonical_source_fetch_v2 import (
    _validated_registry_authority,
    commit_source_fetch_receipt_v2,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    SearchCandidateObservation,
    SearchProviderAdmission,
    SearchProviderBinding,
    SourceEvidenceSnapshot,
    canonical_source_fetch_v2_authority_pin_document,
)
from market_research.services import (
    _clean_save,
    _frozen_source_ref_document,
    _reserve_production_source_fetch_attempt,
    begin_source_fetch_attempt_network,
    create_source_fetch_provider_binding,
    fail_production_source_fetch_attempt,
    issue_search_provider_admission,
    load_frozen_source_fetch_execution_request,
)
from providers.contracts import DataAuthorizationBasis, ExecutionMode, canonical_sha256
from providers.http_safety import validate_public_https_url
from providers.live_source_fetch_contracts import (
    SourceFetchProviderConfigV2,
    SourceFetchRequestV2,
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.public_web_source_fetch import (
    PUBLIC_WEB_FETCH_TERMS_HASH,
    PUBLIC_WEB_FETCH_TERMS_URI,
    PUBLIC_WEB_SOURCE_FETCH_PROVIDER_VERSION,
    PublicWebSourceFetchProvider,
)
from providers.registry import (
    ProviderRegistry,
    RegistryPurpose,
    SourceFetchAdmissionRecordV1,
)
from providers.source_fetch_admission_issuer import (
    SourceFetchAdmissionIssuerV1,
    load_source_fetch_admission_issuer_v1,
)

PUBLIC_WEB_FETCH_PROVIDER_ID = "public-company-web-source-fetch"


@dataclass(frozen=True, slots=True)
class PublicWebSourceFetchAuthority:
    provider: PublicWebSourceFetchProvider
    provider_registry: ProviderRegistry
    signed_admission: SourceFetchAdmissionRecordV1
    binding: SearchProviderBinding
    database_admission: SearchProviderAdmission


class _ImmediateTransferStore:
    """One-process staging boundary; canonical evidence remains durable."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    def stage_once(self, *, object_ref: str, blob: bytes) -> None:
        existing = self._objects.get(object_ref)
        if existing is not None and existing != blob:
            raise RuntimeError("PUBLIC_WEB_SOURCE_FETCH_STAGE_CONFLICT")
        self._objects[object_ref] = blob

    def read_verified_blob(self, *, object_ref: str, byte_size: int, object_hash: str) -> bytes:
        blob = self._objects[object_ref]
        if len(blob) != byte_size or "sha256:" + hashlib.sha256(blob).hexdigest() != object_hash:
            raise RuntimeError("PUBLIC_WEB_SOURCE_FETCH_STAGE_VERIFICATION_FAILED")
        return blob


def routes_from_source_urls(source_urls: tuple[str, ...]) -> tuple[SourceFetchRoutePolicyV2, ...]:
    """Freeze exact observed public routes; no arbitrary-URL admission."""

    by_host: dict[str, dict[str, set[str]]] = {}
    for raw in source_urls:
        canonical = validate_public_https_url(raw)
        parsed = urlsplit(canonical)
        if parsed.hostname is None:
            raise ValueError("public source URL has no host")
        route = by_host.setdefault(parsed.hostname, {"paths": set(), "query_keys": set()})
        route["paths"].add(parsed.path or "/")
        route["query_keys"].update(key for key, _value in parse_qsl(parsed.query))
    if not by_host:
        raise ValueError("at least one public source URL is required")
    return tuple(
        SourceFetchRoutePolicyV2(
            host=host,
            allowed_path_prefixes=tuple(sorted(values["paths"])),
            allowed_query_keys=tuple(sorted(values["query_keys"])),
        )
        for host, values in sorted(by_host.items())
    )


def public_web_source_policy_document(
    *,
    source_id: str,
    terms_uri: str = PUBLIC_WEB_FETCH_TERMS_URI,
    terms_content_hash: str = PUBLIC_WEB_FETCH_TERMS_HASH,
) -> dict[str, object]:
    return {
        "source_id": source_id,
        "policy_version": "public-company-web-read-v1",
        "access_method": "PUBLIC_WEB",
        "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        "official_or_authorized_interface": False,
        "terms_uri": terms_uri,
        "terms_content_hash": terms_content_hash,
        "allowed_purposes": ["buyer-evidence-research", "account-discovery-research"],
        "prohibited_purposes": ["personal-contact-enrichment", "customer-side-write"],
        "regions": ["CN"],
        "languages": ["zh-CN", "en"],
        "retention_days": 30,
        "max_requests_per_minute": 10,
        "max_page_size": 1,
        "max_response_bytes": 2_000_000,
        "requires_login": False,
        "requires_captcha": False,
        "upstream_may_return_personal_data": True,
        "persisted_personal_data": False,
        "redaction_policy_version": "direct-contact-redaction-v1",
        "allowed_evidence_levels": ["FETCHED_ORIGIN_SNAPSHOT"],
    }


def build_public_web_source_fetch_authority(
    *,
    organization,
    source_id: str,
    source_urls: tuple[str, ...],
    receipt_hmac_key: bytes | str,
    admission_issuer: SourceFetchAdmissionIssuerV1,
    max_source_fetches: int,
    network_policy_hash: str | None = None,
    terms_uri: str = PUBLIC_WEB_FETCH_TERMS_URI,
    terms_content_hash: str = PUBLIC_WEB_FETCH_TERMS_HASH,
    transport=None,
    expires_in: timedelta = timedelta(hours=24),
) -> PublicWebSourceFetchAuthority:
    """Create or replay one route-bound, read-only fetch authority."""

    if not 1 <= max_source_fetches <= 5:
        raise ValueError("max_source_fetches must be between 1 and 5")
    now = timezone.now()
    expires_at = now + expires_in
    policy_document = public_web_source_policy_document(
        source_id=source_id,
        terms_uri=terms_uri,
        terms_content_hash=terms_content_hash,
    )
    routes = routes_from_source_urls(source_urls)
    route_network_policy_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.public-web-network-policy.v1",
            "routes": [route.model_dump(mode="json") for route in routes],
            "https_only": True,
            "dns_pinned": True,
            "follow_redirects": False,
            "customer_side_effects": False,
        }
    )
    effective_network_policy_hash = network_policy_hash or route_network_policy_hash
    config = SourceFetchProviderConfigV2(
        provider_id=PUBLIC_WEB_FETCH_PROVIDER_ID,
        provider_version=PUBLIC_WEB_SOURCE_FETCH_PROVIDER_VERSION,
        origin_source_id=source_id,
        terms_uri=terms_uri,
        terms_content_hash=terms_content_hash,
        source_policy_version=str(policy_document["policy_version"]),
        source_policy_hash=canonical_sha256(policy_document),
        network_policy_version="public-web-network-policy-v1",
        network_policy_hash=effective_network_policy_hash,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=routes,
        allowed_media_types=("text/html",),
        redaction_policy_version="direct-contact-redaction-v1",
        receipt_key_id="public-web-source-fetch-receipt-key",
        receipt_key_version="v1",
        max_response_bytes=2_000_000,
        max_pdf_pages=1,
        max_projection_pages=1,
        max_sanitized_text_bytes=200_000,
        timeout_seconds=30,
        retention_days=30,
    )
    provider = PublicWebSourceFetchProvider(
        config=config,
        receipt_hmac_key=receipt_hmac_key,
        transport=transport,
    )
    signed = admission_issuer.issue(
        admission_ref=(
            "public-web-admission:"
            + canonical_sha256(
                {
                    "organization_id": str(organization.id),
                    "config_hash": config.config_hash,
                }
            ).removeprefix("sha256:")[:32]
        ),
        provider_id=config.provider_id,
        provider_version=config.provider_version,
        origin_source_id=config.origin_source_id,
        provider_config_hash=config.config_hash,
        source_policy_hash=config.source_policy_hash,
        network_policy_hash=config.network_policy_hash,
        issued_at=now,
        admitted_at=now,
        expires_at=expires_at,
    )
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=effective_network_policy_hash,
        source_fetch_admission_verifier=admission_issuer.verifier(clock=lambda: now),
    )
    registry.register_live_source_fetch_v2(provider, admission=signed)
    snapshot = registry.seal()
    registration = snapshot.registrations[0]
    route_hash = canonical_sha256([route.model_dump(mode="json") for route in routes])
    binding_digest = canonical_sha256(
        {
            "source_id": source_id,
            "route_hash": route_hash,
            "source_policy_hash": config.source_policy_hash,
            "network_policy_hash": config.network_policy_hash,
            "authority_issued_at": now.isoformat(),
        }
    )
    binding = create_source_fetch_provider_binding(
        organization_id=organization.id,
        registry_snapshot=snapshot,
        registration=registration,
        capabilities=config,
        source_policy_document=policy_document,
        binding_version=(
            "public-company-web-read-v1-" + binding_digest.removeprefix("sha256:")[:20]
        ),
        admitted_at=now,
        expires_at=expires_at,
    )
    database_admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"public-read:{binding.id}:v1",
        issuer_id="platform-public-read-authority-v1",
        expires_at=expires_at,
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=1_000_000,
        max_cost_micros_per_request=100_000,
        max_source_fetches=max_source_fetches,
        reservation_ttl_seconds=30,
    )
    return PublicWebSourceFetchAuthority(
        provider=provider,
        provider_registry=registry,
        signed_admission=signed,
        binding=binding,
        database_admission=database_admission,
    )


def load_public_web_source_fetch_authority(**kwargs) -> PublicWebSourceFetchAuthority:
    receipt_key = os.environ.get("GROWTH_LIVE_PUBLIC_WEB_SOURCE_FETCH_RECEIPT_HMAC_KEY", "").strip()
    if len(receipt_key.encode()) < 32:
        raise RuntimeError("PUBLIC_WEB_SOURCE_FETCH_RECEIPT_KEY_MISSING")
    issuer = load_source_fetch_admission_issuer_v1(forbidden_secret_material=(receipt_key,))
    return build_public_web_source_fetch_authority(
        receipt_hmac_key=receipt_key,
        admission_issuer=issuer,
        **kwargs,
    )


def execute_public_web_source_fetch(
    *,
    organization,
    candidate: SearchCandidateObservation,
    source_ref: str,
    authority: PublicWebSourceFetchAuthority,
    attempt_ordinal: int = 1,
) -> SourceEvidenceSnapshot:
    """Run one direct public read through the canonical SourceFetch ledger."""

    if candidate.organization_id != organization.id:
        raise ValueError("candidate is outside organization scope")
    frozen_document, _frozen_ref = _frozen_source_ref_document(candidate, source_ref=source_ref)
    intent_digest = canonical_sha256(
        {"candidate_id": str(candidate.id), "source_ref": source_ref}
    ).removeprefix("sha256:")
    attempt = _reserve_production_source_fetch_attempt(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        fetch_provider_binding_id=authority.binding.id,
        source_fetch_intent_ref=f"public-web-source-fetch:{candidate.id}:{intent_digest[:24]}",
        attempt_ordinal=attempt_ordinal,
        source_ref=source_ref,
        source_locator_capability_ref=f"direct-public-url:{intent_digest[:40]}",
        source_locator_capability_hash=canonical_sha256(frozen_document),
    )
    registry_snapshot, config, signed_admission = _validated_registry_authority(
        provider_registry=authority.provider_registry,
        source_fetch_admission=authority.signed_admission,
        binding=authority.binding,
    )
    config_document = config.model_dump(mode="json")
    admission_document = signed_admission.model_dump(mode="json")
    provider_capabilities_hash = canonical_sha256(config_document)
    signed_admission_hash = canonical_sha256(admission_document)
    authority_document = canonical_source_fetch_v2_authority_pin_document(
        source_fetch_attempt_id=attempt.id,
        fetch_provider_binding_id=authority.binding.id,
        reservation_hash=attempt.reservation_hash,
        execution_request_hash=attempt.execution_request_hash,
        registry_snapshot_hash=registry_snapshot.content_hash,
        provider_capabilities_hash=provider_capabilities_hash,
        provider_config_hash=config.config_hash,
        source_fetch_policy_set_hash=registry_snapshot.source_fetch_policy_set_hash,
        source_fetch_admission_set_hash=registry_snapshot.source_fetch_admission_set_hash,
        source_fetch_admission_hash=signed_admission_hash,
        source_fetch_admission_payload_hash=signed_admission.payload_hash,
        source_fetch_admission_ref=signed_admission.admission_ref,
    )
    pin = CanonicalSourceFetchV2AuthorityPin.objects.filter(source_fetch_attempt=attempt).first()
    if pin is None:
        _clean_save(
            CanonicalSourceFetchV2AuthorityPin(
                organization_id=organization.id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=attempt.correlation_id,
                source_fetch_attempt=attempt,
                fetch_provider_binding=authority.binding,
                registry_snapshot_document=registry_snapshot.model_dump(mode="json"),
                registry_snapshot_hash=registry_snapshot.content_hash,
                provider_config_document=config_document,
                provider_capabilities_hash=provider_capabilities_hash,
                source_fetch_admission_document=admission_document,
                source_fetch_admission_hash=signed_admission_hash,
                authority_pin_document=authority_document,
                authority_pin_hash=canonical_sha256(authority_document),
                customer_side_effects=False,
                customer_write_operations=False,
            )
        )
    running = begin_source_fetch_attempt_network(
        organization_id=organization.id,
        source_fetch_attempt_id=attempt.id,
        network_started_at=timezone.now(),
    )
    frozen_request = load_frozen_source_fetch_execution_request(
        organization_id=organization.id,
        source_fetch_attempt_id=running.id,
    )
    request = SourceFetchRequestV2(
        request_id=frozen_request.request_id,
        fetch_attempt_ref=frozen_request.fetch_attempt_ref,
        provider_binding_ref=frozen_request.provider_binding_ref,
        discovery_source_id=frozen_request.discovery_source_id,
        origin_source_id=frozen_request.origin_source_id,
        source_ref=frozen_request.source_ref,
        source_ref_document_hash=frozen_request.source_ref_document_hash,
        source_uri=frozen_request.source_uri,
    )
    try:
        snapshot = authority.provider.fetch(request)
        if not authority.provider.verify_receipt(snapshot):
            raise RuntimeError("PUBLIC_WEB_SOURCE_FETCH_RECEIPT_VERIFICATION_FAILED")
        blob = snapshot.model_dump_json().encode()
        staged_ref = f"direct-public-source-fetch-result:{attempt.id}"
        object_ref = f"transfer-object:{hashlib.sha256(staged_ref.encode()).hexdigest()}"
        store = _ImmediateTransferStore()
        store.stage_once(object_ref=object_ref, blob=blob)
        staged = {
            "staged_result_ref": staged_ref,
            "staged_result_hash": "sha256:" + hashlib.sha256(blob).hexdigest(),
            "provider_receipt_payload_hash": snapshot.provider_receipt_payload_hash,
            "byte_size": len(blob),
        }
        return commit_source_fetch_receipt_v2(
            organization_id=organization.id,
            source_fetch_attempt_id=attempt.id,
            staged_result=staged,
            transfer_store=store,
            receipt_verifier=authority.provider,
            source_locator_encryption_key=None,
            direct_public_read=True,
            actual_cost_micros=0,
        )
    except Exception:
        fail_production_source_fetch_attempt(
            organization_id=organization.id,
            operation_key=attempt.operation_key,
            status="FAILED_TERMINAL",
            error_code="PUBLIC_WEB_SOURCE_FETCH_FAILED",
        )
        raise


__all__ = [
    "PUBLIC_WEB_FETCH_PROVIDER_ID",
    "PUBLIC_WEB_FETCH_TERMS_HASH",
    "PublicWebSourceFetchAuthority",
    "build_public_web_source_fetch_authority",
    "execute_public_web_source_fetch",
    "load_public_web_source_fetch_authority",
    "public_web_source_policy_document",
    "routes_from_source_urls",
]
