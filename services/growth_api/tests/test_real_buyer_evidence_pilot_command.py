from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO, StringIO
from typing import Any

import httpx
import pytest
from django.core.management.base import CommandError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from growth_runtime.management.commands import run_real_buyer_evidence_pilot as command
from providers.live_source_fetch_contracts import (
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_public_document import OfficialPublicDocumentProvider

NOW = datetime(2026, 8, 10, 9, 0, tzinfo=UTC)
OFFICIAL_URL = "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"


def _pdf(text: str) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _provider() -> OfficialPublicDocumentProvider:
    raw_pdf = _pdf("Company mass produces oil pump products.")
    return OfficialPublicDocumentProvider(
        provider_id="official-public-document-v2",
        origin_source_id="official-public-documents",
        terms_uri="https://static.cninfo.com.cn/terms/",
        terms_content_hash=f"sha256:{'1' * 64}",
        source_policy_version="pilot-official-pdf-policy-v1",
        source_policy_hash=f"sha256:{'2' * 64}",
        network_policy_version="pilot-read-only-egress-v1",
        network_policy_hash=f"sha256:{'3' * 64}",
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=(
            SourceFetchRoutePolicyV2(
                host="static.cninfo.com.cn",
                allowed_path_prefixes=("/finalpage/",),
                allowed_query_keys=(),
            ),
        ),
        receipt_hmac_key=b"pilot-command-receipt-hmac-key-32-bytes",
        receipt_key_id="pilot-command-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=raw_pdf,
            )
        ),
        now=lambda: datetime.now(UTC),
    )


def _options(*, fetch_only: bool) -> dict[str, object]:
    return {
        "official_url": [OFFICIAL_URL],
        "issuer_name": "湖南美湖智造股份有限公司",
        "product_term": ["inner and outer rotors"],
        "application_term": ["oil pump"],
        "organization_id": "organization:operator-command-test",
        "fetch_only": fetch_only,
    }


def test_fetch_only_command_runs_real_provider_receipt_and_keeps_predicates_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_pdf = _pdf("Company mass produces oil pump products.")

    def provider_factory(**kwargs: Any) -> OfficialPublicDocumentProvider:
        kwargs.update(
            {
                "transport": httpx.MockTransport(
                    lambda _request: httpx.Response(
                        200,
                        headers={"content-type": "application/pdf"},
                        content=raw_pdf,
                    )
                ),
                "now": lambda: datetime.now(UTC),
            }
        )
        return OfficialPublicDocumentProvider(**kwargs)

    monkeypatch.delenv(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY",
        raising=False,
    )
    monkeypatch.delenv(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION",
        raising=False,
    )
    monkeypatch.setattr(command, "OfficialPublicDocumentProvider", provider_factory)
    stdout = StringIO()

    command.Command(stdout=stdout).handle(**_options(fetch_only=True))

    output = json.loads(stdout.getvalue())
    assert output["execution_mode"] == "LIVE"
    assert output["fetch_only"] is True
    evidence = output["results"][0]["official_evidence"]
    assert evidence["provider_receipt_verified"] is True
    assert evidence["provider_receipt_hmac"].startswith("hmac-sha256:")
    assert evidence["receipt_scope"] == "ADAPTER_FETCH_AND_PROVENANCE_ONLY"
    assert evidence["receipt_key_scope"] == "PROCESS_EPHEMERAL"
    assert evidence["receipt_durable"] is False
    assert evidence["remote_terms_content_verified"] is False
    assert evidence["source_content_hash"].startswith("sha256:")
    assert len(evidence["evidence_index"]["predicate_evidence"]) == 8
    assert {
        item["evidence_status"] for item in evidence["evidence_index"]["predicate_evidence"]
    } == {"UNKNOWN"}
    by_predicate = {
        item["predicate"]: item for item in evidence["evidence_index"]["predicate_evidence"]
    }
    assert by_predicate["ACTIVE_BUYER_SIGNAL"]["evidence"] == []
    assert by_predicate["SIGNAL_FRESHNESS"]["evidence"] == []
    assert output["results"][0]["source_verifier_report"] is None
    assert output["receipt_durable"] is False
    assert output["publisher_signature_verified"] is False
    assert output["qualification_grant_count"] == 0
    assert output["journey_write_count"] == 0
    assert output["external_send_count"] == 0


def test_full_command_missing_real_model_fails_before_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_loaded = False

    def forbidden_provider(
        *,
        allow_ephemeral_receipt_key: bool = False,
    ) -> OfficialPublicDocumentProvider:
        del allow_ephemeral_receipt_key
        nonlocal provider_loaded
        provider_loaded = True
        return _provider()

    monkeypatch.setattr(command, "llm_provider", lambda: "offline")
    monkeypatch.setattr(command, "llm_api_key", lambda: "")
    monkeypatch.setattr(
        command,
        "build_pilot_official_document_provider",
        forbidden_provider,
    )

    with pytest.raises(
        CommandError,
        match="PILOT_SOURCE_VERIFIER_APPROVED_MODEL_REQUIRED",
    ):
        command.Command(stdout=StringIO()).handle(**_options(fetch_only=False))

    assert provider_loaded is False


def test_full_command_accepts_dashscope_as_an_approved_real_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(command, "llm_provider", lambda: "dashscope")
    monkeypatch.setattr(command, "llm_api_key", lambda: "sk-test-not-a-real-key")

    command._assert_full_mode_real_model()
