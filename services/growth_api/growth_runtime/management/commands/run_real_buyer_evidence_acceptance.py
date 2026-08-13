"""Run the smallest real, read-only buyer-evidence acceptance chain.

This command deliberately starts from a typed AccountResearcher query plan,
not from a company name or an operator-supplied URL.  It performs one CNINFO
full-text discovery request, fetches a bounded number of the returned official
PDFs, and invokes SourceVerifier exactly once when the fetched evidence contains
both a direct-account-role excerpt and a make-or-buy excerpt.

The command is report-only.  It does not persist an Agent artifact, grant a
qualification, create a Journey, or load a page/channel/send provider.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from argparse import ArgumentParser
from datetime import date
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError
from pydantic_ai import Agent, UsageLimits, models
from pydantic_ai.models.function import FunctionModel

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.llm import (
    is_approved_live_llm_provider,
    llm_api_key,
    llm_model,
    llm_provider,
)
from growth_runtime.pilot_account_discovery import (
    run_pilot_official_disclosure_discovery,
)
from growth_runtime.pilot_official_evidence import (
    PilotOfficialEvidenceBundleV1,
    PilotOfficialEvidenceError,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.pilot_source_verifier import (
    PilotSourceVerifierError,
    PilotSourceVerifierModelResultV1,
    build_pilot_source_verifier_context_v1,
    run_pilot_source_verifier,
)
from growth_runtime.source_verifier_agents import source_verifier_agent_v3
from growth_runtime.source_verifier_contracts import (
    SourceVerifierAgentInputV3,
    SourceVerifierSemanticDecisionSetV3,
)
from providers.contracts import canonical_sha256
from providers.errors import LiveProviderError
from providers.official_disclosure_lookup import OfficialDisclosureLookup

from .run_real_buyer_evidence_pilot import build_pilot_official_document_provider

_REQUIRED_BUYER_EVIDENCE_PREDICATES = frozenset(
    {
        "DIRECT_ACCOUNT_ROLE",
        "MAKE_OR_BUY",
    }
)


async def run_acceptance_source_verifier_model_v1(
    agent_input: SourceVerifierAgentInputV3,
) -> PilotSourceVerifierModelResultV1:
    """Run one real status-only SourceVerifier request and bind provenance."""

    provider = llm_provider()
    model = source_verifier_agent_v3.model
    is_test_model = isinstance(model, FunctionModel) or model.__class__.__module__.startswith(
        "pydantic_ai.models.test"
    )
    if not is_approved_live_llm_provider(provider) or not llm_api_key() or is_test_model:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_APPROVED_MODEL_REQUIRED",
            "acceptance requires one approved real model request",
        )
    semantic_agent = Agent(
        model,
        output_type=SourceVerifierSemanticDecisionSetV3,
        name="showra_growth_acceptance_source_verifier_semantic_v1",
        instructions=(
            "你是只读的独立 SourceVerifier。请按输入顺序输出全部八项 predicate 的 semantic "
            "decision，字段不能遗漏。每个 status 只能是 SUPPORTED、REFUTED、CONFLICTED、UNKNOWN。"
            "只能阅读输入 evidence_index 中相同 predicate 的官方摘录；没有摘录或证据不足必须 "
            "UNKNOWN。非 UNKNOWN 必须以 evidence_ordinals 引用同一 predicate evidence 数组中支持"
            "判断的零基序号；UNKNOWN 必须使用空数组。年报中的品类采购事实"
            "可以支持 make_or_buy：若发行人官方报告明确写明‘公司采购的主要原材料’并列出目标部件"
            "品类，应判 SUPPORTED，除非同一摘录存在自产不外购等反证。官方报告明确显示发行人量产"
            "目标应用产品时，可以支持 direct_account_role。品类采购事实不等于当前 RFQ/招标，"
            "因此没有独立、仍有效的主动采购信号时，active_buyer_signal 和 signal_freshness 必须 "
            "UNKNOWN。不要复制或生成任何 ref、hash、reason code、联系人、"
            "VERIFIED 状态或发送许可；不得调用工具。"
        ),
        tools=(),
        retries=0,
    )
    models.ALLOW_MODEL_REQUESTS = True
    result = await semantic_agent.run(
        agent_input.model_dump_json(),
        usage_limits=UsageLimits(
            request_limit=1,
            tool_calls_limit=0,
            input_tokens_limit=8192,
            output_tokens_limit=1024,
            total_tokens_limit=9216,
        ),
    )
    usage = result.usage
    return PilotSourceVerifierModelResultV1(
        semantic_decisions=result.output,
        provider=provider,
        request_count=usage.requests,
        tool_call_count=usage.tool_calls,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
    )


def _plain_hash(value: str) -> str:
    return value.removeprefix("sha256:")


def build_explicit_account_researcher_query_plan_v2(
    *,
    organization_id: str,
    product_snapshot_ref: str,
    product_snapshot_hash: str,
    product_terms: tuple[str, ...],
    application_terms: tuple[str, ...],
    direct_account_role_terms: tuple[str, ...],
    negative_terms: tuple[str, ...],
    allowed_regions: tuple[str, ...],
) -> AccountDiscoveryQueryPlanV2:
    """Build a typed, company-seed-free acceptance QueryPlan.

    The values are explicit operator acceptance inputs, not a persisted Agent
    artifact.  The output keeps the exact production QueryPlan schema so the
    discovery bridge receives the same bounded terms and hashes.
    """

    input_hash = _plain_hash(
        canonical_sha256(
            {
                "schema_version": "showra.growth.real-buyer-evidence-acceptance-input.v1",
                "organization_id": organization_id,
                "product_snapshot_ref": product_snapshot_ref,
                "product_snapshot_hash": product_snapshot_hash,
                "product_terms": product_terms,
                "application_terms": application_terms,
                "direct_account_role_terms": direct_account_role_terms,
                "negative_terms": negative_terms,
                "allowed_regions": allowed_regions,
                "company_seed": None,
                "source_url_seed": None,
            }
        )
    )
    stable_id = str(uuid5(NAMESPACE_URL, f"showra:buyer-evidence-acceptance:{input_hash}"))
    lineage = LiveResearchAgentLineageV2(
        organization_id=organization_id,
        team_run_id=f"team-run:{stable_id}",
        work_item_ref=f"team-work-item:{stable_id}",
        mandate_ref=f"growth-mandate:read-only-acceptance:{stable_id}",
        mandate_content_hash=input_hash,
        subject_ref=f"product-market-hypothesis:read-only-acceptance:{stable_id}",
        subject_content_hash=input_hash,
        prompt_bundle_version="live-research-prompts-v2",
        model_bundle_version=f"approved-model:{llm_model()}",
        toolset_version="official-disclosure-discovery-v1",
        policy_bundle_version="live-research-read-only-acceptance-policy-v1",
    )
    variant = AccountDiscoveryQueryVariantV2(
        variant_id=f"query-variant:official-disclosure:{stable_id}",
        intent_code="OFFICIAL_BUYER_EVIDENCE_DISCOVERY",
        product_terms=product_terms,
        application_terms=application_terms,
        direct_account_role_terms=direct_account_role_terms,
        negative_terms=negative_terms,
        regions=allowed_regions,
        language="zh-CN",
        source_types=("REGULATORY_DISCLOSURE",),
        max_pages=1,
        max_calls=1,
        max_cost_micros=100_000,
        cursor_strategy="FIRST_PAGE_ONLY",
        evidence_goal_codes=(
            "DIRECT_ACCOUNT_ROLE",
            "CURRENT_CATEGORY_PROCUREMENT",
        ),
        stop_condition_codes=("FETCHABLE_OFFICIAL_PDF_FOUND",),
    )
    return AccountDiscoveryQueryPlanV2(
        lineage=lineage,
        plan_ref=f"account-discovery-query-plan:{stable_id}",
        selected_hypothesis_ref=lineage.subject_ref,
        selected_hypothesis_hash=input_hash,
        product_snapshot_ref=product_snapshot_ref,
        product_snapshot_hash=product_snapshot_hash,
        allowed_regions=allowed_regions,
        allowed_account_types=direct_account_role_terms,
        variants=(variant,),
        total_max_pages=1,
        total_max_calls=1,
        total_max_cost_micros=100_000,
        deduplication_key_version="account-dedup-v2",
        expected_unknown_codes=(
            "LEGAL_ENTITY_IDENTITY_UNKNOWN",
            "ACTIVE_BUYER_SIGNAL_UNKNOWN",
        ),
    )


def build_official_disclosure_provider(
    *,
    allow_ephemeral_receipt_key: bool,
) -> tuple[OfficialDisclosureLookup, bool]:
    """Construct CNINFO discovery with a configured or explicit ephemeral key."""

    configured_key = os.environ.get(
        "GROWTH_PILOT_OFFICIAL_DISCLOSURE_RECEIPT_HMAC_KEY",
        "",
    ).strip()
    if configured_key:
        key: bytes | str = configured_key
        key_id = "pilot-official-disclosure-receipt-key"
        key_version = os.environ.get(
            "GROWTH_PILOT_OFFICIAL_DISCLOSURE_RECEIPT_KEY_VERSION",
            "v1",
        )
        durable = True
    elif allow_ephemeral_receipt_key:
        key = secrets.token_bytes(32)
        key_id = "pilot-official-disclosure-process-key"
        key_version = "process-ephemeral-v1"
        durable = False
    else:
        raise CommandError(
            "GROWTH_PILOT_OFFICIAL_DISCLOSURE_RECEIPT_HMAC_KEY is required; "
            "operator acceptance may opt into --allow-ephemeral-receipts"
        )
    return (
        OfficialDisclosureLookup(
            receipt_hmac_key=key,
            receipt_key_id=key_id,
            receipt_key_version=key_version,
        ),
        durable,
    )


def _business_write_snapshot() -> dict[str, int]:
    """Read the five tables this report-only runner must never mutate."""

    from journeys.models import DeliveryAttempt, ProspectJourney
    from market_research.models import (
        ShadowQualificationDecision,
        SourceEvidenceSnapshot,
    )
    from team_runtime.models import AgentArtifact

    return {
        "agent_artifact": AgentArtifact.objects.count(),
        "source_evidence_snapshot": SourceEvidenceSnapshot.objects.count(),
        "shadow_qualification_decision": ShadowQualificationDecision.objects.count(),
        "prospect_journey": ProspectJourney.objects.count(),
        "delivery_attempt": DeliveryAttempt.objects.count(),
    }


def _evidence_counts(bundle: PilotOfficialEvidenceBundleV1) -> dict[str, int]:
    evidence_index = bundle.evidence_index
    return {item.predicate.value: len(item.evidence) for item in evidence_index.predicate_evidence}


def _safe_failure(exc: Exception, *, rank: int, issuer: str | None, url: str) -> dict[str, object]:
    reason = getattr(exc, "reason_code", None) or getattr(exc, "code", None)
    return {
        "rank": rank,
        "issuer_name_hint": issuer,
        "identity_status": "UNVERIFIED",
        "source_uri": url,
        "outcome": "FETCH_REJECTED",
        "reason_code": str(reason or type(exc).__name__).upper(),
    }


class Command(BaseCommand):
    help = (
        "Operator-only acceptance: explicit typed AccountResearcher QueryPlan -> "
        "real CNINFO discovery -> official PDF fetch -> one approved real "
        "SourceVerifier proposal. No business writes or customer contact."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--product-snapshot-ref", required=True)
        parser.add_argument(
            "--product-snapshot-hash",
            required=True,
            help="Exact 64-hex content hash of the real ProductSnapshot.",
        )
        parser.add_argument("--product-term", action="append", required=True)
        parser.add_argument("--application-term", action="append", required=True)
        parser.add_argument(
            "--direct-account-role-term",
            action="append",
            required=True,
        )
        parser.add_argument("--negative-term", action="append", default=[])
        parser.add_argument("--allowed-region", action="append")
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--date-from", default="2024-01-01")
        parser.add_argument("--date-to", default="2026-08-10")
        parser.add_argument("--max-results", type=int, default=10)
        parser.add_argument("--max-fetches", type=int, default=10)
        parser.add_argument(
            "--allow-ephemeral-receipts",
            action="store_true",
            help=(
                "Use process-only HMAC keys and mark receipts non-durable; "
                "intended only for this local acceptance run."
            ),
        )

    def handle(self, *args: object, **options: Any) -> None:
        del args
        try:
            date_from = date.fromisoformat(options["date_from"])
            date_to = date.fromisoformat(options["date_to"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--date-from/--date-to must be ISO dates") from exc
        max_results = int(options["max_results"])
        max_fetches = int(options["max_fetches"])
        if not 1 <= max_results <= 10 or not 1 <= max_fetches <= max_results:
            raise CommandError("max results/fetches must satisfy 1 <= fetches <= results <= 10")
        product_snapshot_hash = str(options["product_snapshot_hash"]).removeprefix("sha256:")
        if len(product_snapshot_hash) != 64 or any(
            item not in "0123456789abcdef" for item in product_snapshot_hash
        ):
            raise CommandError("--product-snapshot-hash must be an exact lowercase SHA-256")

        plan = build_explicit_account_researcher_query_plan_v2(
            organization_id=options["organization_id"],
            product_snapshot_ref=options["product_snapshot_ref"],
            product_snapshot_hash=product_snapshot_hash,
            product_terms=tuple(dict.fromkeys(options["product_term"])),
            application_terms=tuple(dict.fromkeys(options["application_term"])),
            direct_account_role_terms=tuple(dict.fromkeys(options["direct_account_role_term"])),
            negative_terms=tuple(dict.fromkeys(options["negative_term"])),
            allowed_regions=tuple(dict.fromkeys(options["allowed_region"] or ["CN"])),
        )
        plan_hash = canonical_live_research_agent_hash(plan)
        plan_artifact_hash = _plain_hash(
            canonical_sha256(
                {
                    "schema_version": "showra.growth.explicit-query-plan-artifact.v1",
                    "producer_role": "ACCOUNT_RESEARCHER",
                    "persisted": False,
                    "query_plan": plan.model_dump(mode="json"),
                }
            )
        )
        plan_artifact_ref = f"agent-artifact:ephemeral:{plan_artifact_hash[:32]}"

        before = _business_write_snapshot()
        discovery_provider, discovery_receipt_durable = build_official_disclosure_provider(
            allow_ephemeral_receipt_key=bool(options["allow_ephemeral_receipts"]),
        )
        fetch_failures: list[dict[str, object]] = []
        successful_fetches: list[dict[str, object]] = []
        selected_bundle = None
        selected_target = None
        selected_rank = None
        try:
            with discovery_provider:
                discovery = run_pilot_official_disclosure_discovery(
                    plan,
                    query_plan_artifact_ref=plan_artifact_ref,
                    query_plan_artifact_hash=plan_artifact_hash,
                    date_from=date_from,
                    date_to=date_to,
                    provider=discovery_provider,
                    max_results=max_results,
                )
            with build_pilot_official_document_provider(
                allow_ephemeral_receipt_key=bool(options["allow_ephemeral_receipts"]),
            ) as fetch_provider:
                queries = build_real_buyer_evidence_queries_v1(
                    product_terms=tuple(options["product_term"]),
                    application_terms=tuple(options["application_term"]),
                )
                for rank, target in enumerate(
                    discovery.targets[:max_fetches],
                    start=1,
                ):
                    try:
                        bundle = fetch_pilot_official_evidence_v1(
                            target,
                            provider=fetch_provider,
                            queries=queries,
                            organization_id=options["organization_id"],
                        )
                    except (
                        LiveProviderError,
                        PilotOfficialEvidenceError,
                        ValidationError,
                    ) as exc:
                        fetch_failures.append(
                            _safe_failure(
                                exc,
                                rank=rank,
                                issuer=target.issuer_name_hint,
                                url=target.source_uri,
                            )
                        )
                        continue
                    evidence_counts = _evidence_counts(bundle)
                    successful_fetches.append(
                        {
                            "rank": rank,
                            "issuer_name_hint": target.issuer_name_hint,
                            "identity_status": "UNVERIFIED",
                            "source_uri": target.source_uri,
                            "source_content_hash": bundle.source_content_hash,
                            "provider_receipt_verified": bundle.provider_receipt_verified,
                            "receipt_durable": bundle.receipt_durable,
                            "page_count": bundle.page_count,
                            "predicate_evidence_counts": evidence_counts,
                        }
                    )
                    present = {
                        predicate for predicate, count in evidence_counts.items() if count > 0
                    }
                    if _REQUIRED_BUYER_EVIDENCE_PREDICATES.issubset(present):
                        selected_bundle = bundle
                        selected_target = target
                        selected_rank = rank
                        break
            if selected_bundle is None or selected_target is None or selected_rank is None:
                raise CommandError(
                    "REAL_BUYER_EVIDENCE_ACCEPTANCE_NO_COMPLETE_OFFICIAL_EVIDENCE: "
                    "no fetched official document contained both direct-account and "
                    "make-or-buy excerpts"
                )
            context = build_pilot_source_verifier_context_v1(
                selected_bundle.evidence_index,
                candidate_name_hint=(
                    selected_target.issuer_name_hint or selected_target.legal_name_hint
                ),
                candidate_name_hint_kind=(
                    "ISSUER_NAME_HINT" if selected_target.issuer_name_hint else "LEGAL_NAME_HINT"
                ),
            )
            report = asyncio.run(
                run_pilot_source_verifier(
                    selected_bundle.evidence_index,
                    context=context,
                    citations=selected_bundle.citations,
                    model_runner=run_acceptance_source_verifier_model_v1,
                )
            )
        except CommandError:
            raise
        except (RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        after = _business_write_snapshot()
        deltas = {key: after[key] - before[key] for key in before}
        if any(deltas.values()):
            raise CommandError(
                f"REAL_BUYER_EVIDENCE_ACCEPTANCE_UNEXPECTED_BUSINESS_WRITE: {deltas}"
            )
        if report.run_status != "PROPOSAL_READY" or report.model_request_count != 1:
            raise CommandError("real SourceVerifier did not produce exactly one proposal")

        proposal_statuses = {item.predicate.value: item.status for item in report.inferences}
        proposal_statuses.update({item.predicate.value: "UNKNOWN" for item in report.unknowns})
        if proposal_statuses.get("ACTIVE_BUYER_SIGNAL") != "UNKNOWN" or (
            proposal_statuses.get("SIGNAL_FRESHNESS") != "UNKNOWN"
        ):
            raise CommandError("missing active signal evidence must remain UNKNOWN")
        required_supported = {
            "DIRECT_ACCOUNT_ROLE",
            "MAKE_OR_BUY",
        }
        if any(proposal_statuses.get(predicate) != "SUPPORTED" for predicate in required_supported):
            raise CommandError(
                "REAL_BUYER_EVIDENCE_ACCEPTANCE_MODEL_DID_NOT_SUPPORT_CORE_EVIDENCE: "
                f"{proposal_statuses}"
            )

        output = {
            "schema_version": "showra.growth.real-buyer-evidence-acceptance.v1",
            "acceptance_status": "REAL_SOURCE_VERIFIER_PROPOSAL_ACCEPTED",
            "execution_mode": "LIVE",
            "simulation": False,
            "input_mode": "EXPLICIT_TYPED_ACCOUNT_RESEARCHER_QUERY_PLAN",
            "company_seed_count": 0,
            "operator_source_url_input_count": 0,
            "product_snapshot_ref": plan.product_snapshot_ref,
            "product_snapshot_hash": plan.product_snapshot_hash,
            "query_plan": plan.model_dump(mode="json"),
            "query_plan_hash": plan_hash,
            "query_plan_artifact_ref": plan_artifact_ref,
            "query_plan_artifact_hash": plan_artifact_hash,
            "query_plan_artifact_persisted": False,
            "discovery": {
                "provider_id": "cninfo-official-disclosure-lookup",
                "provider_call_count": discovery.provider_call_count,
                "verified_receipt_count": discovery.verified_receipt_count,
                "receipt_durable": discovery_receipt_durable,
                "query_terms": discovery.query_terms,
                "upstream_total_record_count": discovery.upstream_total_record_count,
                "returned_announcement_count": discovery.returned_announcement_count,
                "official_document_target_count": discovery.official_document_target_count,
                "identity_verified_account_count": 0,
                "receipt_ref": discovery.disclosure_receipt_ref,
                "receipt_hash": discovery.disclosure_receipt_hash,
            },
            "fetch": {
                "attempt_unit": "OFFICIAL_DISCLOSURE_DOCUMENT",
                "attempted_document_count": len(fetch_failures) + len(successful_fetches),
                "verified_document_count": len(successful_fetches),
                "attempted_company_count": None,
                "unique_selected_buyer_evidence_target_count": 1,
                "failures": fetch_failures,
                "verified_documents": successful_fetches,
                "selected_rank": selected_rank,
                "selected_candidate_identity_status": "UNVERIFIED",
                "selected_official_evidence": selected_bundle.model_dump(mode="json"),
            },
            "source_verifier": report.model_dump(mode="json"),
            "model_evidence": {
                "provider": report.model_provider or llm_provider(),
                "model": llm_model(),
                "request_count": report.model_request_count,
                "tool_call_count": report.model_tool_call_count,
                "input_tokens": report.model_input_tokens,
                "output_tokens": report.model_output_tokens,
                "function_or_test_model_allowed": False,
            },
            "predicate_proposal_statuses": proposal_statuses,
            "business_table_counts_before": before,
            "business_table_counts_after": after,
            "business_write_deltas": deltas,
            "artifact_persisted": False,
            "application_persisted": False,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "delivery_attempt_write_count": 0,
            "external_send_count": 0,
            "customer_side_effect_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = [
    "Command",
    "build_explicit_account_researcher_query_plan_v2",
    "build_official_disclosure_provider",
]
