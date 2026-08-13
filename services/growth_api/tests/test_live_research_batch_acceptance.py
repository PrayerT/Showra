from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from growth_runtime.live_research_batch_acceptance import (
    MAX_DOCUMENTS_PER_BATCH,
    MAX_ISSUER_VERIFICATIONS_PER_BATCH,
    reduce_live_research_batch_acceptance_v1,
)


def _zero_counts() -> dict[str, int]:
    return {
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "page_write_count": 0,
        "channel_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }


def _verification(round_number: int, index: int) -> dict[str, Any]:
    suffix = f"r{round_number}-i{index}"
    receipt_ref = f"receipt:{suffix}"
    evidence_ref = f"evidence:{suffix}"
    terminal_ref = f"source-verifier-terminal:{suffix}"
    return {
        "schema_version": ("showra.growth.live-research-issuer-verification-closure.v1"),
        "candidate_ref": f"candidate:{suffix}",
        "issuer_key": f"issuer:{suffix}",
        "document_ref": f"document:{suffix}",
        "receipt_ref": receipt_ref,
        "evidence_ref": evidence_ref,
        "source_verifier_terminal_ref": terminal_ref,
        "source_verifier_terminal_status": "COMPLETED",
        "identity_status": "UNVERIFIED",
        "region_status": "UNKNOWN",
        "result_refs": [receipt_ref, evidence_ref, terminal_ref],
        **_zero_counts(),
    }


def _round(
    round_number: int,
    *,
    document_count: int = 10,
    verification_count: int = 5,
) -> dict[str, Any]:
    verifications = [_verification(round_number, index) for index in range(verification_count)]
    document_refs = [item["document_ref"] for item in verifications]
    document_refs.extend(
        f"document:r{round_number}-unverified-{index}"
        for index in range(document_count - verification_count)
    )
    return {
        "schema_version": "showra.growth.live-research-round-evidence.v1",
        "round_ref": f"round:{round_number}",
        "round_number": round_number,
        "document_count": len(document_refs),
        "issuer_verification_count": len(verifications),
        "document_refs": document_refs,
        "issuer_verifications": verifications,
        "result_refs": [
            reference for verification in verifications for reference in verification["result_refs"]
        ],
        **_zero_counts(),
    }


def _batch(*, round_count: int = 3) -> dict[str, Any]:
    rounds = [_round(round_number) for round_number in range(1, round_count + 1)]
    return {
        "schema_version": "showra.growth.live-research-batch-acceptance.v1",
        "batch_ref": "batch:bounded-live-research",
        "round_count": len(rounds),
        "document_count": sum(item["document_count"] for item in rounds),
        "issuer_verification_count": sum(item["issuer_verification_count"] for item in rounds),
        "rounds": rounds,
        "result_refs": [
            reference for round_evidence in rounds for reference in round_evidence["result_refs"]
        ],
        **_zero_counts(),
    }


def test_accepts_closed_maximum_batch_without_downstream_effects() -> None:
    report = reduce_live_research_batch_acceptance_v1(_batch())

    assert report.accepted is True
    assert report.decision == "ACCEPT"
    assert report.failure_codes == ()
    assert report.audit_mode == "READ_ONLY"
    assert report.observed_round_count == 3
    assert report.observed_document_count == MAX_DOCUMENTS_PER_BATCH
    assert report.observed_issuer_verification_count == MAX_ISSUER_VERIFICATIONS_PER_BATCH
    assert all(
        value is True
        for name, value in report.checks.model_dump().items()
        if name != "schema_valid"
    )
    assert report.checks.schema_valid is True


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing", "CANDIDATE_TERMINAL_CLOSURE_INVALID"),
        ("extra", "BATCH_SCHEMA_INVALID"),
        ("reordered", "CANDIDATE_TERMINAL_CLOSURE_INVALID"),
        ("duplicate", "CANDIDATE_TERMINAL_CLOSURE_INVALID"),
    ],
)
def test_rejects_non_exact_candidate_terminal_closure(
    mutation: str,
    expected_code: str,
) -> None:
    payload = _batch(round_count=1)
    refs = payload["rounds"][0]["issuer_verifications"][0]["result_refs"]
    if mutation == "missing":
        refs.pop()
    elif mutation == "extra":
        refs.append("unexpected:terminal-ref")
    elif mutation == "reordered":
        refs[0], refs[1] = refs[1], refs[0]
    else:
        refs[1] = refs[0]

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert expected_code in report.failure_codes


@pytest.mark.parametrize("level", ["round", "batch"])
@pytest.mark.parametrize("mutation", ["missing", "extra", "reordered", "duplicate"])
def test_rejects_non_exact_aggregate_terminal_closure(
    level: str,
    mutation: str,
) -> None:
    payload = _batch(round_count=1)
    refs = payload["rounds"][0]["result_refs"] if level == "round" else payload["result_refs"]
    if mutation == "missing":
        refs.pop()
    elif mutation == "extra":
        refs.append("unexpected:aggregate-ref")
    elif mutation == "reordered":
        refs[0], refs[1] = refs[1], refs[0]
    else:
        refs[1] = refs[0]

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    if level == "round" and mutation == "extra":
        expected_code = "BATCH_SCHEMA_INVALID"
    else:
        expected_code = (
            "ROUND_TERMINAL_CLOSURE_INVALID"
            if level == "round"
            else "BATCH_TERMINAL_CLOSURE_INVALID"
        )
    assert expected_code in report.failure_codes


def test_rejects_cross_round_issuer_key_duplicate() -> None:
    payload = _batch(round_count=2)
    payload["rounds"][1]["issuer_verifications"][0]["issuer_key"] = payload["rounds"][0][
        "issuer_verifications"
    ][0]["issuer_key"]

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert "ISSUER_KEY_DUPLICATE" in report.failure_codes


def test_rejects_round_reordering_and_declared_count_mismatch() -> None:
    payload = _batch(round_count=2)
    payload["rounds"].reverse()
    payload["document_count"] -= 1

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert "ROUND_ORDER_INVALID" in report.failure_codes
    assert "DECLARED_COUNTS_MISMATCH" in report.failure_codes


@pytest.mark.parametrize(
    "mutation",
    ["duplicate_document", "duplicate_candidate", "duplicate_terminal"],
)
def test_rejects_duplicate_references(mutation: str) -> None:
    payload = _batch(round_count=2)
    first = payload["rounds"][0]["issuer_verifications"][0]
    second = payload["rounds"][1]["issuer_verifications"][0]
    if mutation == "duplicate_document":
        duplicate_ref = payload["rounds"][0]["document_refs"][0]
        payload["rounds"][1]["document_refs"][0] = duplicate_ref
        second["document_ref"] = duplicate_ref
    elif mutation == "duplicate_candidate":
        second["candidate_ref"] = first["candidate_ref"]
    else:
        second["receipt_ref"] = first["receipt_ref"]
        second["result_refs"][0] = first["receipt_ref"]
        payload["rounds"][1]["result_refs"][0] = first["receipt_ref"]
        offset = len(payload["rounds"][0]["result_refs"])
        payload["result_refs"][offset] = first["receipt_ref"]

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    expected = {
        "duplicate_document": "DOCUMENT_REF_DUPLICATE",
        "duplicate_candidate": "CANDIDATE_REF_DUPLICATE",
        "duplicate_terminal": "TERMINAL_REF_DUPLICATE",
    }[mutation]
    assert expected in report.failure_codes


def test_rejects_verification_document_outside_its_round() -> None:
    payload = _batch(round_count=1)
    payload["rounds"][0]["issuer_verifications"][0]["document_ref"] = "document:not-in-this-round"

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert "CANDIDATE_DOCUMENT_NOT_IN_ROUND" in report.failure_codes


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("identity_status",), "VERIFIED"),
        (("region_status",), "CN"),
        (("qualification_grant_count",), 1),
        (("journey_write_count",), 1),
        (("page_write_count",), 1),
        (("channel_write_count",), 1),
        (("provider_send_count",), 1),
    ],
)
def test_rejects_promotion_or_downstream_effect_at_candidate(
    path: tuple[str],
    value: object,
) -> None:
    payload = _batch(round_count=1)
    candidate = payload["rounds"][0]["issuer_verifications"][0]
    candidate[path[0]] = value

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert report.failure_codes == ("BATCH_SCHEMA_INVALID",)


@pytest.mark.parametrize("level", ["round", "batch"])
def test_rejects_downstream_effect_at_every_aggregation_level(level: str) -> None:
    payload = _batch(round_count=1)
    target = payload["rounds"][0] if level == "round" else payload
    target["external_side_effect_count"] = 1

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert report.failure_codes == ("BATCH_SCHEMA_INVALID",)


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_closed_schema_rejects_missing_and_extra_fields(mutation: str) -> None:
    payload = _batch(round_count=1)
    candidate = payload["rounds"][0]["issuer_verifications"][0]
    if mutation == "missing":
        candidate.pop("receipt_ref")
    else:
        candidate["qualification_decision"] = "ALLOW"

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert report.failure_codes == ("BATCH_SCHEMA_INVALID",)
    assert report.validation_error_count >= 1


def test_rejects_non_canonical_case_variant_issuer_key() -> None:
    payload = _batch(round_count=1)
    payload["rounds"][0]["issuer_verifications"][0]["issuer_key"] = "Issuer:R1-I0"

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert report.failure_codes == ("BATCH_SCHEMA_INVALID",)


@pytest.mark.parametrize(
    "mutation",
    ["four_rounds", "eleven_documents", "six_verifications"],
)
def test_rejects_round_and_batch_limit_overruns(mutation: str) -> None:
    payload = _batch()
    if mutation == "four_rounds":
        payload["rounds"].append(_round(3))
        payload["round_count"] = 4
    elif mutation == "eleven_documents":
        payload["rounds"][0]["document_refs"].append("document:r1-over-limit")
        payload["rounds"][0]["document_count"] = 11
        payload["document_count"] += 1
    else:
        extra = _verification(1, 5)
        payload["rounds"][0]["issuer_verifications"].append(extra)
        payload["rounds"][0]["issuer_verification_count"] = 6
        payload["rounds"][0]["result_refs"].extend(extra["result_refs"])
        payload["issuer_verification_count"] += 1
        payload["result_refs"].extend(extra["result_refs"])

    report = reduce_live_research_batch_acceptance_v1(payload)

    assert report.accepted is False
    assert report.failure_codes == ("BATCH_SCHEMA_INVALID",)


def test_input_is_not_mutated() -> None:
    payload = _batch(round_count=1)
    original = deepcopy(payload)

    reduce_live_research_batch_acceptance_v1(payload)

    assert payload == original
