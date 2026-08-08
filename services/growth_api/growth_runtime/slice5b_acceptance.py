"""Multi-tenant, multi-cycle DRY_RUN acceptance helpers for Slice 5B."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from portfolio.contracts import canonical_sha256


class Slice5BAcceptanceAssertionError(AssertionError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def fail(reason_code: str, message: str) -> None:
    raise Slice5BAcceptanceAssertionError(reason_code, message)


@dataclass(frozen=True, slots=True)
class TenantCycleResult:
    tenant_index: int
    organization_slug: str
    summary: dict[str, object]
    started_ns: int
    completed_ns: int

    @property
    def duration_seconds(self) -> float:
        return round((self.completed_ns - self.started_ns) / 1_000_000_000, 6)


def canonical_slice4_summary(summary: dict[str, object]) -> dict[str, Any]:
    try:
        return {
            "organization_id": summary["organization_id"],
            "team_id": summary["team_id"],
            "runtime_binding_id": summary["runtime_binding_id"],
            "source_experiment_id": summary["source_experiment_id"],
            "source_campaign_id": summary["source_campaign_id"],
            "graduation": summary["graduation"],
            "growth_program": summary["growth_program"],
            "campaigns": summary["campaigns"],
            "program_ledger": summary["program_ledger"],
            "program_memory": summary["program_memory"],
            "idempotency": summary["idempotency"],
            "external_side_effect_count": summary["external_side_effect_count"],
        }
    except KeyError as exc:
        fail(
            "SLICE5B_SUMMARY_INCOMPLETE",
            f"Slice 4 result is missing {exc.args[0]}",
        )


def assert_concurrent_cycle_overlap(
    results: tuple[TenantCycleResult, ...],
) -> dict[str, Any]:
    if len(results) < 2:
        fail("SLICE5B_TENANT_COUNT_INVALID", "concurrency requires at least two tenants")
    latest_start = max(item.started_ns for item in results)
    earliest_completion = min(item.completed_ns for item in results)
    if latest_start >= earliest_completion:
        fail(
            "SLICE5B_CONCURRENCY_NOT_OBSERVED",
            "all tenant runs must begin before the first tenant completes",
        )
    completion_order = [
        item.organization_slug
        for item in sorted(results, key=lambda candidate: candidate.completed_ns)
    ]
    durations = [item.duration_seconds for item in results]
    return {
        "all_tenants_overlapped": True,
        "overlap_seconds": round((earliest_completion - latest_start) / 1_000_000_000, 6),
        "completion_order": completion_order,
        "duration_seconds": {item.organization_slug: item.duration_seconds for item in results},
        "duration_spread_seconds": round(max(durations) - min(durations), 6),
    }


def assert_replay_unchanged(
    *,
    first_summary: dict[str, object],
    second_summary: dict[str, object],
    first_document: dict[str, Any],
    second_document: dict[str, Any],
    first_fingerprint: str,
    second_fingerprint: str,
) -> tuple[str, str]:
    canonical_first = canonical_slice4_summary(first_summary)
    canonical_second = canonical_slice4_summary(second_summary)
    summary_fingerprint = canonical_sha256(canonical_first)
    if canonical_first != canonical_second or summary_fingerprint != canonical_sha256(
        canonical_second
    ):
        fail(
            "SLICE5B_TOP_LEVEL_REPLAY_DRIFTED",
            "the second tenant cycle changed stable Slice 4 identities or ledgers",
        )
    if first_document != second_document or first_fingerprint != second_fingerprint:
        fail(
            "SLICE5B_CANONICAL_LEDGER_DRIFTED",
            "the second tenant cycle added or changed durable business records",
        )
    if (
        first_summary.get("external_side_effect_count") != 0
        or second_summary.get("external_side_effect_count") != 0
        or first_document.get("external_side_effect_count") != 0
        or second_document.get("external_side_effect_count") != 0
    ):
        fail(
            "SLICE5B_EXTERNAL_SIDE_EFFECT_DETECTED",
            "both tenant cycles must retain zero customer-side external effects",
        )
    return summary_fingerprint, first_fingerprint
