"""Django port for the downstream-target lane: run the deterministic chain."""

from __future__ import annotations

import hashlib

from asgiref.sync import sync_to_async
from django.db import transaction

from market_research.services import (
    read_committed_downstream_target_result,
    run_downstream_target_chain,
)

from .downstream_target_contracts import (
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)


def _result_from_committed(
    evidence,
    receipt,
    decision,
    reason_codes,
) -> DownstreamTargetRunResultV1:
    return DownstreamTargetRunResultV1(
        decision=decision.value,
        reason_codes=reason_codes,
        evidence_ref=f"b2b-directory-evidence:{evidence.id}",
        receipt_ref=f"downstream-match-receipt:{receipt.id}",
        removed_contact_count=evidence.removed_contact_count,
    )


@transaction.atomic
def evaluate_downstream_target_sync(
    request: DownstreamTargetRunInputV1,
) -> DownstreamTargetRunResultV1:
    """Run the deterministic chain, idempotently for the frozen candidate.

    Temporal delivers activities at-least-once: if a committed attempt is
    re-delivered, the already-committed evidence + receipt are returned verbatim
    instead of re-writing the ledger (which would violate the match receipt
    unique constraint and duplicate directory evidence).
    """
    committed = read_committed_downstream_target_result(
        organization_id=request.organization_id,
        candidate_observation_id=request.candidate_observation_id,
    )
    if committed is not None:
        return _result_from_committed(*committed)

    source_hash = "sha256:" + hashlib.sha256(request.page_text.encode()).hexdigest()
    receipt_hash = (
        "sha256:"
        + hashlib.sha256(
            f"downstream-receipt:{request.organization_id}:{request.candidate_observation_id}".encode()
        ).hexdigest()
    )
    evidence, receipt, decision, reason_codes = run_downstream_target_chain(
        organization_id=request.organization_id,
        candidate_observation_id=request.candidate_observation_id,
        platform=request.platform,
        company_name=request.company_name,
        page_text=request.page_text,
        profile_url=request.profile_url,
        fetched_at=request.produced_at,
        source_hash=source_hash,
        verdict=request.verdict,
        rationale=request.rationale,
        model=request.model,
        model_version="v1",
        prompt_version=request.prompt_version,
        receipt_hash=receipt_hash,
    )
    return _result_from_committed(evidence, receipt, decision, reason_codes)


class DjangoDownstreamTargetRuntimePortV1:
    """Async Activity port backed by Growth PostgreSQL."""

    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetRunResultV1:
        return await sync_to_async(
            evaluate_downstream_target_sync,
            thread_sensitive=True,
        )(request)


__all__ = [
    "DjangoDownstreamTargetRuntimePortV1",
    "evaluate_downstream_target_sync",
]
