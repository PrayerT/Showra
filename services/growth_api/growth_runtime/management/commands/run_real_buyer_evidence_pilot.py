"""Run the operator-only official-document → SourceVerifier evidence Pilot."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.llm import is_approved_live_llm_provider, llm_api_key, llm_provider
from growth_runtime.pilot_official_evidence import (
    build_operator_official_evidence_target_v1,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.pilot_source_verifier import (
    build_pilot_source_verifier_context_v1,
    run_pilot_source_verifier,
)
from providers.contracts import canonical_sha256
from providers.live_source_fetch_contracts import (
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_public_document import OfficialPublicDocumentProvider

PILOT_OFFICIAL_DOCUMENT_TERMS_URI_V1 = "https://www.cninfo.com.cn/new/index"
PILOT_OFFICIAL_DOCUMENT_ROUTES_V1 = (
    SourceFetchRoutePolicyV2(
        host="static.cninfo.com.cn",
        allowed_path_prefixes=("/finalpage/",),
        allowed_query_keys=(),
    ),
    SourceFetchRoutePolicyV2(
        host="static.sse.com.cn",
        allowed_path_prefixes=("/disclosure/listedinfo/announcement/",),
        allowed_query_keys=(),
    ),
)
PILOT_OFFICIAL_DOCUMENT_AUTHORIZATION_POLICY_FINGERPRINT_V1 = canonical_sha256(
    {
        "schema_version": "showra.growth.pilot-official-document-terms.v1",
        "terms_uri": PILOT_OFFICIAL_DOCUMENT_TERMS_URI_V1,
        "authorization_basis": "PUBLIC_CORPORATE",
        "purpose": "buyer-evidence-research",
        "fingerprint_scope": "LOCAL_FROZEN_PUBLIC_CORPORATE_READ_ONLY_DESCRIPTOR",
        "remote_terms_content_verified": False,
        "publisher_signature_claimed": False,
    }
)
PILOT_OFFICIAL_DOCUMENT_SOURCE_POLICY_HASH_V1 = canonical_sha256(
    {
        "schema_version": "showra.growth.pilot-official-document-source-policy.v1",
        "routes": [item.model_dump(mode="json") for item in PILOT_OFFICIAL_DOCUMENT_ROUTES_V1],
        "allowed_media_types": ["application/pdf"],
        "requires_login": False,
        "requires_captcha": False,
        "personal_data_persistence": False,
        "semantic_grants": [],
    }
)
PILOT_OFFICIAL_DOCUMENT_NETWORK_POLICY_HASH_V1 = canonical_sha256(
    {
        "schema_version": "showra.growth.pilot-official-document-network-policy.v1",
        "routes": [item.model_dump(mode="json") for item in PILOT_OFFICIAL_DOCUMENT_ROUTES_V1],
        "method": "GET",
        "https_only": True,
        "redirects": 0,
        "proxy_environment_trusted": False,
        "customer_side_effects": 0,
    }
)


def build_pilot_official_document_provider(
    *,
    allow_ephemeral_receipt_key: bool = False,
) -> OfficialPublicDocumentProvider:
    """Build the real adapter from frozen code policy and an isolated receipt key."""

    configured_key = os.environ.get(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY",
        "",
    ).strip()
    if configured_key:
        receipt_key: bytes | str = configured_key
        receipt_key_id = "pilot-official-document-receipt-key"
        receipt_key_version = os.environ.get(
            "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION",
            "v1",
        )
    elif allow_ephemeral_receipt_key:
        receipt_key = secrets.token_bytes(32)
        receipt_key_id = "pilot-process-ephemeral-receipt-key"
        receipt_key_version = "process-ephemeral-v1"
    else:
        raise CommandError(
            "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY is required for "
            "full mode; --fetch-only may use a process-ephemeral receipt key"
        )
    return OfficialPublicDocumentProvider(
        provider_id="official-public-document-v2",
        origin_source_id="official-public-documents",
        terms_uri=PILOT_OFFICIAL_DOCUMENT_TERMS_URI_V1,
        terms_content_hash=(PILOT_OFFICIAL_DOCUMENT_AUTHORIZATION_POLICY_FINGERPRINT_V1),
        source_policy_version="pilot-official-disclosure-pdf-policy-v1",
        source_policy_hash=PILOT_OFFICIAL_DOCUMENT_SOURCE_POLICY_HASH_V1,
        network_policy_version="pilot-official-disclosure-read-only-egress-v1",
        network_policy_hash=PILOT_OFFICIAL_DOCUMENT_NETWORK_POLICY_HASH_V1,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=PILOT_OFFICIAL_DOCUMENT_ROUTES_V1,
        receipt_hmac_key=receipt_key,
        receipt_key_id=receipt_key_id,
        receipt_key_version=receipt_key_version,
        max_response_bytes=5_000_000,
        max_pdf_pages=200,
        max_projection_pages=60,
        max_sanitized_text_bytes=200_000,
        timeout_seconds=30,
        retention_days=30,
    )


def _assert_full_mode_real_model() -> None:
    provider = llm_provider().strip().lower()
    if not is_approved_live_llm_provider(provider) or not llm_api_key():
        raise CommandError(
            "PILOT_SOURCE_VERIFIER_APPROVED_MODEL_REQUIRED: full mode requires "
            "an approved real GROWTH_LLM_PROVIDER and its API key; use "
            "--fetch-only for receipt/excerpt verification without a model"
        )


class Command(BaseCommand):
    help = (
        "Operator-only: fetch exact CNINFO/SSE official PDFs, verify receipts, "
        "and optionally run the real SourceVerifier model. Writes no qualification, "
        "Journey, contact, or delivery state."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--official-url",
            action="append",
            required=True,
            help="Exact allowlisted CNINFO/SSE public PDF URL; repeat up to three times.",
        )
        parser.add_argument("--issuer-name", required=True)
        parser.add_argument("--product-term", action="append", required=True)
        parser.add_argument("--application-term", action="append", required=True)
        parser.add_argument(
            "--organization-id",
            default="organization:operator-real-buyer-pilot",
        )
        parser.add_argument(
            "--fetch-only",
            action="store_true",
            help="Verify real receipts/excerpts and keep all eight predicates UNKNOWN.",
        )

    def handle(self, *args: object, **options: Any) -> None:
        official_urls = tuple(dict.fromkeys(options["official_url"]))
        if not official_urls or len(official_urls) > 3:
            raise CommandError("--official-url accepts 1..3 unique official PDFs")
        fetch_only = bool(options["fetch_only"])
        if not fetch_only:
            _assert_full_mode_real_model()
        queries = build_real_buyer_evidence_queries_v1(
            product_terms=tuple(options["product_term"]),
            application_terms=tuple(options["application_term"]),
        )
        results: list[dict[str, object]] = []
        receipt_durability: list[bool] = []
        try:
            with build_pilot_official_document_provider(
                allow_ephemeral_receipt_key=fetch_only,
            ) as provider:
                for source_uri in official_urls:
                    target = build_operator_official_evidence_target_v1(
                        source_uri=source_uri,
                        issuer_name_hint=options["issuer_name"],
                    )
                    bundle = fetch_pilot_official_evidence_v1(
                        target,
                        provider=provider,
                        queries=queries,
                        organization_id=options["organization_id"],
                    )
                    report = None
                    if not fetch_only:
                        context = build_pilot_source_verifier_context_v1(
                            bundle.evidence_index,
                            candidate_name_hint=bundle.candidate_name_hint,
                            candidate_name_hint_kind=bundle.candidate_name_hint_kind,
                        )
                        report = asyncio.run(
                            run_pilot_source_verifier(
                                bundle.evidence_index,
                                context=context,
                                citations=bundle.citations,
                            )
                        )
                    results.append(
                        {
                            "official_evidence": bundle.model_dump(mode="json"),
                            "source_verifier_report": (
                                report.model_dump(mode="json") if report is not None else None
                            ),
                        }
                    )
                    receipt_durability.append(bundle.receipt_durable)
        except CommandError:
            raise
        except (RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        output = {
            "schema_version": "showra.growth.real-buyer-evidence-pilot-output.v1",
            "execution_mode": "LIVE",
            "simulation": False,
            "operator_only_exact_url_input": True,
            "fetch_only": fetch_only,
            "receipt_scope": "ADAPTER_FETCH_AND_PROVENANCE_ONLY",
            "receipt_durable": all(receipt_durability),
            "remote_terms_content_verified": False,
            "publisher_signature_verified": False,
            "results": results,
            "artifact_persisted": False,
            "application_persisted": False,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "external_send_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = ["Command", "build_pilot_official_document_provider"]
