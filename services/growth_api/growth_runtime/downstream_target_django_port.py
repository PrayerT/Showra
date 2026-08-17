"""Django port for the downstream-target lane: fetch the page, then evaluate.

Fetch is network I/O (allowlisted B2B profile page + parse + redaction) and
never runs inside a DB transaction.  Evaluate is a deterministic ledger write
and is idempotent under Temporal at-least-once re-delivery.
"""

from __future__ import annotations

import hashlib

from asgiref.sync import sync_to_async
from django.db import transaction

from market_research.b2b_directory_parse import parse_b2b_directory_page
from market_research.services import (
    read_committed_downstream_target_result,
    run_downstream_target_chain_from_fetched,
)
from providers.b2b_directory import assert_b2b_profile_url
from providers.browser_fetch import fetch_rendered_text

from .downstream_target_contracts import (
    DownstreamTargetEvaluateInputV1,
    DownstreamTargetFetchResultV1,
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
    PublicContactChannelV1,
)
from .llm import llm_model

DOWNSTREAM_MATCH_PROMPT_VERSION_V1 = "downstream-match.v1"
DOWNSTREAM_MATCH_MODEL_VERSION_V1 = "v1"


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


def fetch_downstream_target_sync(
    request: DownstreamTargetRunInputV1,
) -> DownstreamTargetFetchResultV1:
    """Fetch (browser-rendered), redact, and parse the allowlisted B2B profile page.

    世界工厂网/中国制造网 详情页带 JS challenge，httpx 直连拿不到真实内容，故走
    headless 浏览器执行页面 JS 后取回渲染正文；URL 仍先过 allowlist 校验。
    """
    url = assert_b2b_profile_url(request.profile_url)
    rendered_text = fetch_rendered_text(url)
    parsed = parse_b2b_directory_page(
        rendered_text,
        company_name=request.company_name,
    )
    source_hash = "sha256:" + hashlib.sha256(rendered_text.encode()).hexdigest()
    return DownstreamTargetFetchResultV1(
        source_hash=source_hash,
        industry_tags=parsed.industry_tags,
        public_contact=tuple(
            PublicContactChannelV1(kind=channel["kind"], value=channel["value"])
            for channel in parsed.public_contact
        ),
        removed_contact_count=parsed.removed_contact_count,
        fetched_at=request.produced_at,
    )


@transaction.atomic
def evaluate_downstream_target_sync(
    request: DownstreamTargetEvaluateInputV1,
) -> DownstreamTargetRunResultV1:
    """Persist the deterministic gate from fetched + judged inputs, idempotently.

    Temporal delivers activities at-least-once: if a committed attempt is
    re-delivered, the already-committed evidence + receipt are returned verbatim
    instead of re-writing the ledger (which would violate the match receipt
    unique constraint and duplicate directory evidence).
    """
    run_input = request.run_input
    fetch_result = request.fetch_result
    match_result = request.match_result

    committed = read_committed_downstream_target_result(
        organization_id=run_input.organization_id,
        candidate_observation_id=run_input.candidate_observation_id,
    )
    if committed is not None:
        return _result_from_committed(*committed)

    receipt_hash = (
        "sha256:"
        + hashlib.sha256(
            f"downstream-receipt:{run_input.organization_id}:{run_input.candidate_observation_id}".encode()
        ).hexdigest()
    )
    evidence, receipt, decision, reason_codes = run_downstream_target_chain_from_fetched(
        organization_id=run_input.organization_id,
        candidate_observation_id=run_input.candidate_observation_id,
        platform=run_input.platform,
        company_name=run_input.company_name,
        profile_url=run_input.profile_url,
        source_hash=fetch_result.source_hash,
        industry_tags=fetch_result.industry_tags,
        public_contact=[channel.model_dump(mode="json") for channel in fetch_result.public_contact],
        removed_contact_count=fetch_result.removed_contact_count,
        fetched_at=fetch_result.fetched_at,
        verdict=match_result.verdict,
        rationale=match_result.rationale,
        model=llm_model(),
        model_version=DOWNSTREAM_MATCH_MODEL_VERSION_V1,
        prompt_version=DOWNSTREAM_MATCH_PROMPT_VERSION_V1,
        receipt_hash=receipt_hash,
    )
    return _result_from_committed(evidence, receipt, decision, reason_codes)


class DjangoDownstreamTargetRuntimePortV1:
    """Async Activity port backed by Growth PostgreSQL + the pinned B2B client."""

    async def fetch_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetFetchResultV1:
        return await sync_to_async(
            fetch_downstream_target_sync,
            thread_sensitive=True,
        )(request)

    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetEvaluateInputV1,
    ) -> DownstreamTargetRunResultV1:
        return await sync_to_async(
            evaluate_downstream_target_sync,
            thread_sensitive=True,
        )(request)


__all__ = [
    "DjangoDownstreamTargetRuntimePortV1",
    "evaluate_downstream_target_sync",
    "fetch_downstream_target_sync",
]
