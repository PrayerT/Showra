"""Read-only acceptance audit for one bounded automatic LIVE research cycle.

This module is intentionally downstream of the runtime.  It never creates a
TeamRun, command, outbox row, model request, or Provider call.  PostgreSQL is
read through one explicitly read-only transaction; the optional Temporal
operation is a query of the already-running Supervisor only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count
from pydantic import ValidationError

from common.idempotency import canonical_request_hash
from journeys.models import (
    DeliveryAttempt,
    EngagementEvent,
    ProspectJourney,
    SmtpDeliveryLedgerEntry,
)
from market_research.models import (
    QualificationEvidenceLink,
    ShadowQualificationDecision,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    CommandActorType,
    EpistemicClassification,
    ExecutionProfile,
    OutboxDestination,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from teams.models import ExecutionMode

from .config import RuntimeConnectionSettings
from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_contracts import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    assert_live_research_discovery_source_verifier_settlement_v2,
)
from .live_research_discovery_round_django_port import (
    LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
    canonical_live_research_discovery_round_result_refs_v2,
)
from .live_research_official_batch import LiveResearchOfficialBatchExecutionResultV2
from .live_research_round_planning import (
    LiveResearchCycleDecisionV2,
    LiveResearchCyclePlanV2,
    LiveResearchCycleProgressV2,
    LiveResearchRoundSnapshotV2,
    LiveResearchSourceVerifierTerminalV2,
    build_live_research_round_plan_v2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from .live_research_round_scheduler import (
    LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_RUNTIME_LANE_V2,
    LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2,
    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    LiveResearchRoundMaterializationReceiptV2,
    LiveResearchRoundMaterializationStateV2,
    LiveResearchRoundSchedulingIntentV2,
)
from .live_research_round_strategy import LiveResearchRoundActionV1
from .live_research_supervisor_contracts import (
    LiveResearchSupervisorSnapshotV1,
    LiveResearchSupervisorStatusV1,
)
from .live_research_team_contracts import (
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRunResultV1,
)
from .live_research_team_dispatcher import LiveResearchSupervisorDispatcherV1
from .live_research_team_django_port import (
    LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
    LIVE_RESEARCH_RESULT_USAGE_KEY_V1,
    canonical_live_research_initial_cycle_result_refs_v2,
)
from .runtime import connect_runtime_client
from .source_verifier_contracts import (
    SOURCE_VERIFICATION,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierRunAdmissionV3,
)
from .source_verifier_django_port import (
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
)

LIVE_RESEARCH_CYCLE_ACCEPTANCE_SCHEMA_V2 = "showra.growth.live-research-cycle-acceptance-audit.v2"

# The runtime writes these as top-level immutable TeamRun usage values.  The
# exact names are local ledger contracts, not a recursive JSON search: an
# embedded copy cannot masquerade as the authoritative receipt.
LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2 = "live_research_cycle_plan_v2"
LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2 = "live_research_round_snapshot_v2"
LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2 = "live_research_cycle_decision_v2"
_PROPOSAL_AGENT_ROLES = (
    "PORTFOLIO_STRATEGIST",
    "MARKET_RESEARCHER",
    "GROWTH_LEAD",
    "ACCOUNT_RESEARCHER",
    "RISK_REVIEWER",
    "EXPERIMENT_MANAGER",
)
_FINAL_ACTIONS = {
    LiveResearchRoundActionV1.STOP.value,
    LiveResearchRoundActionV1.INCONCLUSIVE.value,
}
_CYCLE_LIMITS = {
    "search_calls": 3,
    "documents": 30,
    "issuer_verifications": 15,
    "official_pdf_fetches": 15,
    "source_verifier_model_requests": 15,
}


@dataclass(frozen=True, slots=True)
class LiveResearchCycleRoundAuditRecordV2:
    team_run_id: str
    status: str
    outcome: str
    round_number: int
    date_from: date
    date_to: date
    observed_issuer_key_refs: tuple[str, ...]
    net_new_issuer_key_refs: tuple[str, ...]
    duplicate_issuer_key_refs: tuple[str, ...]
    issuer_terminal_issuer_key_refs: tuple[str, ...]
    evidence_complete_issuer_key_refs: tuple[str, ...]
    source_verifier_terminal_issuer_key_refs: tuple[str, ...]
    source_verifier_model_requests_by_issuer: tuple[tuple[str, int], ...]
    proposal_role_counts: tuple[tuple[str, int], ...]
    search_call_count: int
    document_count: int
    issuer_verification_count: int
    official_pdf_fetch_count: int
    source_verifier_model_request_count: int
    qualification_grant_count: int
    journey_write_count: int
    page_write_count: int
    channel_write_count: int
    provider_send_count: int
    customer_side_effect_count: int
    external_side_effect_count: int
    decision_action: str
    typed_lineage_exact: bool


@dataclass(frozen=True, slots=True)
class LiveResearchCycleTransitionAuditRecordV2:
    source_round_number: int
    next_round_number: int
    source_team_run_id: str
    next_team_run_id: str
    actor_type: str
    command_type: str
    command_team_run_id: str | None
    command_domain_revision: int
    outbox_command_id: str | None
    outbox_destination: str
    outbox_message_type: str
    materialization_state: str
    materialization_domain_revision: int | None
    lineage_exact: bool


def _failure(failures: list[str], code: str) -> None:
    if code not in failures:
        failures.append(code)


def _expect(
    checks: dict[str, bool],
    failures: list[str],
    name: str,
    condition: bool,
    failure_code: str,
) -> None:
    checks[name] = bool(condition)
    if not condition:
        _failure(failures, failure_code)


def evaluate_live_research_cycle_records_v2(
    *,
    research_cycle_ref: str,
    rounds: tuple[LiveResearchCycleRoundAuditRecordV2, ...],
    transitions: tuple[LiveResearchCycleTransitionAuditRecordV2, ...],
    business_write_counts: Mapping[str, int],
    cycle_plan_exact: bool,
) -> dict[str, Any]:
    """Evaluate an already-collected snapshot without performing any I/O."""

    checks: dict[str, bool] = {}
    failures: list[str] = []
    round_numbers = tuple(item.round_number for item in rounds)
    team_run_ids = tuple(item.team_run_id for item in rounds)
    _expect(
        checks,
        failures,
        "cycle_plan_hash_and_authority",
        cycle_plan_exact,
        "CYCLE_PLAN_OR_AUTHORITY_INVALID",
    )
    _expect(
        checks,
        failures,
        "bounded_contiguous_team_runs",
        bool(
            1 <= len(rounds) <= 3
            and round_numbers == tuple(range(1, len(rounds) + 1))
            and len(set(team_run_ids)) == len(team_run_ids)
        ),
        "TEAM_RUN_SEQUENCE_INVALID",
    )
    _expect(
        checks,
        failures,
        "all_round_ledgers_terminal_and_exact",
        bool(
            rounds
            and all(
                item.status == TeamRunStatus.COMPLETED
                and item.outcome == TeamRunOutcome.NOOP
                and item.typed_lineage_exact
                for item in rounds
            )
        ),
        "ROUND_LEDGER_OR_TERMINAL_INVALID",
    )

    windows_non_overlapping = bool(rounds) and all(
        older.date_to < newer.date_from
        for newer, older in zip(rounds[:-1], rounds[1:], strict=True)
    )
    _expect(
        checks,
        failures,
        "newest_to_oldest_non_overlapping_windows",
        windows_non_overlapping,
        "ROUND_WINDOWS_OVERLAP_OR_ORDER_INVALID",
    )
    _expect(
        checks,
        failures,
        "one_cninfo_search_and_bounded_batch_per_round",
        bool(
            rounds
            and all(
                item.search_call_count == 1
                and 0 <= item.document_count <= 10
                and 0 <= item.issuer_verification_count <= 5
                and 0 <= item.official_pdf_fetch_count <= 5
                for item in rounds
            )
        ),
        "ROUND_PROVIDER_BUDGET_INVALID",
    )

    seen_issuers: set[str] = set()
    cross_round_dedup_exact = True
    for item in rounds:
        observed = set(item.observed_issuer_key_refs)
        net_new = observed - seen_issuers
        duplicates = observed & seen_issuers
        cross_round_dedup_exact = bool(
            cross_round_dedup_exact
            and set(item.net_new_issuer_key_refs) == net_new
            and set(item.duplicate_issuer_key_refs) == duplicates
            and set(item.issuer_terminal_issuer_key_refs).issubset(net_new)
            and set(item.source_verifier_terminal_issuer_key_refs).issubset(net_new)
        )
        seen_issuers.update(observed)
    _expect(
        checks,
        failures,
        "cross_round_issuer_deduplication",
        cross_round_dedup_exact,
        "CROSS_ROUND_ISSUER_DEDUP_INVALID",
    )

    source_verifier_exact = bool(rounds)
    for item in rounds:
        evidence_complete = tuple(sorted(item.evidence_complete_issuer_key_refs))
        terminal_issuers = tuple(sorted(item.source_verifier_terminal_issuer_key_refs))
        model_counts = dict(item.source_verifier_model_requests_by_issuer)
        source_verifier_exact = bool(
            source_verifier_exact
            and evidence_complete == terminal_issuers
            and set(model_counts) == set(terminal_issuers)
            and all(0 <= count <= 1 for count in model_counts.values())
            and sum(model_counts.values()) == item.source_verifier_model_request_count
        )
    _expect(
        checks,
        failures,
        "one_terminal_source_verifier_per_evidence_complete_issuer",
        source_verifier_exact,
        "SOURCE_VERIFIER_TERMINAL_COVERAGE_INVALID",
    )

    first_proposals = dict(rounds[0].proposal_role_counts) if rounds else {}
    proposal_scope_exact = bool(
        rounds
        and all(first_proposals.get(role) == 1 for role in _PROPOSAL_AGENT_ROLES)
        and not any(
            dict(item.proposal_role_counts).get(role, 0)
            for item in rounds[1:]
            for role in _PROPOSAL_AGENT_ROLES
        )
    )
    _expect(
        checks,
        failures,
        "proposal_agents_only_in_initial_round",
        proposal_scope_exact,
        "PROPOSAL_AGENT_REEXECUTION_INVALID",
    )

    transition_pairs = tuple(
        (item.source_round_number, item.next_round_number) for item in transitions
    )
    expected_pairs = tuple((number, number + 1) for number in round_numbers[:-1])
    transition_lineage_exact = bool(
        transition_pairs == expected_pairs
        and all(
            item.actor_type == CommandActorType.SYSTEM
            and item.command_type == RuntimeCommandType.WAKE
            and item.command_team_run_id == item.next_team_run_id
            and item.outbox_command_id is not None
            and item.outbox_destination == OutboxDestination.TEMPORAL
            and item.outbox_message_type == RuntimeCommandType.WAKE
            and item.materialization_state
            == LiveResearchRoundMaterializationStateV2.MATERIALIZED.value
            and item.materialization_domain_revision == item.command_domain_revision
            and item.lineage_exact
            for item in transitions
        )
    )
    _expect(
        checks,
        failures,
        "system_wake_outbox_lineage",
        transition_lineage_exact,
        "SYSTEM_WAKE_OUTBOX_LINEAGE_INVALID",
    )

    decisions_exact = bool(
        rounds
        and all(item.decision_action == LiveResearchRoundActionV1.ITERATE for item in rounds[:-1])
        and rounds[-1].decision_action in _FINAL_ACTIONS
    )
    _expect(
        checks,
        failures,
        "final_stop_or_inconclusive",
        decisions_exact,
        "FINAL_CYCLE_DECISION_INVALID",
    )

    totals = {
        "search_calls": sum(item.search_call_count for item in rounds),
        "documents": sum(item.document_count for item in rounds),
        "issuer_verifications": sum(item.issuer_verification_count for item in rounds),
        "official_pdf_fetches": sum(item.official_pdf_fetch_count for item in rounds),
        "source_verifier_model_requests": sum(
            item.source_verifier_model_request_count for item in rounds
        ),
    }
    _expect(
        checks,
        failures,
        "cycle_totals_within_3_30_15_15_15",
        all(totals[name] <= limit for name, limit in _CYCLE_LIMITS.items()),
        "CYCLE_TOTAL_BUDGET_EXCEEDED",
    )

    ledger_zero = all(
        value == 0
        for item in rounds
        for value in (
            item.qualification_grant_count,
            item.journey_write_count,
            item.page_write_count,
            item.channel_write_count,
            item.provider_send_count,
            item.customer_side_effect_count,
            item.external_side_effect_count,
        )
    )
    database_zero = all(value == 0 for value in business_write_counts.values())
    _expect(
        checks,
        failures,
        "zero_qualification_journey_page_channel_send",
        ledger_zero and database_zero,
        "FORBIDDEN_BUSINESS_OR_CUSTOMER_WRITE_PRESENT",
    )

    return {
        "research_cycle_ref": research_cycle_ref,
        "accepted": not failures and bool(rounds),
        "checks": checks,
        "failures": failures,
        "round_count": len(rounds),
        "round_numbers": list(round_numbers),
        "team_run_ids": list(team_run_ids),
        "totals": totals,
        "limits": dict(_CYCLE_LIMITS),
        "business_write_counts": dict(business_write_counts),
        "rounds": [
            {
                "round_number": item.round_number,
                "team_run_id": item.team_run_id,
                "date_from": item.date_from.isoformat(),
                "date_to": item.date_to.isoformat(),
                "observed_issuer_count": len(item.observed_issuer_key_refs),
                "net_new_issuer_count": len(item.net_new_issuer_key_refs),
                "evidence_complete_issuer_count": len(item.evidence_complete_issuer_key_refs),
                "source_verifier_terminal_count": len(
                    item.source_verifier_terminal_issuer_key_refs
                ),
                "decision_action": item.decision_action,
            }
            for item in rounds
        ],
    }


def _ledger_receipt(usage: Mapping[str, Any], key: str) -> object | None:
    raw = usage.get(key)
    if not isinstance(raw, list) or len(raw) != 1:
        return None
    record = raw[0]
    if not isinstance(record, Mapping):
        return None
    return record.get("receipt")


def _from_persisted_json(model_type, raw):
    return model_type.model_validate_json(json.dumps(raw, ensure_ascii=False, sort_keys=True))


def _settlement_ledger_or_empty(
    raw: object,
    *,
    plan_keys: tuple[str, ...],
) -> Mapping[str, Any]:
    """Normalize the runtime's intentionally absent zero-plan ledgers."""

    if raw is None and not plan_keys:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("source verifier settlement ledger is missing")
    return raw


@contextmanager
def _read_only_database_snapshot():
    """Open the single audit snapshot and fail PostgreSQL writes at the server."""

    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
        yield


def _cycle_ref_from_usage(usage: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()
    direct_keys = (
        LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
        LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2,
        LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2,
        LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2,
        LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
        LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2,
        LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    )
    for key in direct_keys:
        value = usage.get(key)
        if not isinstance(value, Mapping):
            continue
        ref = value.get("research_cycle_ref")
        if isinstance(ref, str):
            refs.add(ref)
        plan = value.get("research_cycle_plan")
        if isinstance(plan, Mapping) and isinstance(plan.get("research_cycle_ref"), str):
            refs.add(plan["research_cycle_ref"])
        snapshot = value.get("round_snapshot")
        if isinstance(snapshot, Mapping) and isinstance(snapshot.get("research_cycle_ref"), str):
            refs.add(snapshot["research_cycle_ref"])
        decision = value.get("cycle_decision") or value.get("decision")
        if isinstance(decision, Mapping) and isinstance(decision.get("research_cycle_ref"), str):
            refs.add(decision["research_cycle_ref"])
    return refs


def _proposal_counts_by_run(run_ids: Iterable[UUID]) -> dict[str, Counter[str]]:
    values = (
        AgentArtifact.objects.filter(
            team_run_id__in=tuple(run_ids),
            status=AgentArtifactStatus.ACCEPTED,
            producer_role__in=_PROPOSAL_AGENT_ROLES,
        )
        .values("team_run_id", "producer_role")
        .annotate(total=Count("id"))
    )
    output: dict[str, Counter[str]] = {}
    for value in values:
        output.setdefault(str(value["team_run_id"]), Counter())[value["producer_role"]] = int(
            value["total"]
        )
    return output


def _source_verifier_rows_are_exact(
    *,
    organization_id: UUID,
    team_run_id: UUID,
    snapshot: LiveResearchRoundSnapshotV2,
) -> bool:
    team_run = TeamRun.objects.filter(
        id=team_run_id,
        organization_id=organization_id,
    ).first()
    if team_run is None or not isinstance(team_run.usage, Mapping):
        return False
    usage = team_run.usage
    raw_batches = tuple(
        usage[key]
        for key in (
            LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
            LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
        )
        if key in usage
    )
    if len(raw_batches) != 1:
        return False
    try:
        batch = _from_persisted_json(
            LiveResearchDiscoveryRoundBatchReceiptV2,
            raw_batches[0],
        )
    except (TypeError, ValidationError, ValueError):
        return False
    plans = {item.issuer_key_ref: item for item in batch.source_verifier_plans}
    terminals = {item.issuer_key_ref: item for item in snapshot.source_verifier_terminals}
    if (
        set(plans) != set(terminals)
        or batch.team_run_id != f"team-run:{team_run_id}"
        or batch.organization_id != f"organization:{organization_id}"
    ):
        return False
    artifact_ledger = usage.get(
        DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
        {},
    )
    application_ledger = usage.get(
        DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
        {},
    )
    admission_ledger = usage.get(
        DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
        {},
    )
    if (
        not isinstance(artifact_ledger, Mapping)
        or not isinstance(
            application_ledger,
            Mapping,
        )
        or not isinstance(admission_ledger, Mapping)
    ):
        return False
    succeeded = tuple(
        item for item in snapshot.source_verifier_terminals if item.state == "SUCCEEDED"
    )
    expected_artifact_keys = {
        "source-verifier-artifact:"
        + hashlib.sha256(f"team-run:{team_run_id}:{item.artifact_hash}".encode()).hexdigest()[:32]
        for item in succeeded
    }
    expected_application_keys = {
        "source-verifier-application:"
        + hashlib.sha256(
            (f"team-run:{team_run_id}:{item.artifact_ref}:{item.artifact_hash}").encode()
        ).hexdigest()[:32]
        for item in succeeded
    }
    if (
        set(artifact_ledger) != expected_artifact_keys
        or set(application_ledger) != expected_application_keys
    ):
        return False
    planned_candidates = {item.run_input.candidate_observation_ref for item in plans.values()}
    if len(planned_candidates) != len(plans) or set(admission_ledger) != planned_candidates:
        return False
    for plan in plans.values():
        run_input = plan.run_input
        expected_admission = SourceVerifierRunAdmissionV3(
            **run_input.model_dump(
                mode="python",
                exclude={
                    "schema_version",
                    "execution_mode",
                    "execution_profile",
                    "limits",
                    "customer_side_effects_enabled",
                },
            ),
            admitted=True,
            reason_codes=(
                "SOURCE_VERIFIER_RUN_ADMITTED",
                "OFFICIAL_EVIDENCE_PROPOSAL_ONLY",
                "CANDIDATE_REGION_SCOPE_UNKNOWN",
            ),
        )
        try:
            admission_record = admission_ledger[run_input.candidate_observation_ref]
            persisted_run_input = _from_persisted_json(
                type(run_input),
                admission_record["run_input"],
            )
            persisted_admission = _from_persisted_json(
                SourceVerifierRunAdmissionV3,
                admission_record["admission"],
            )
        except (KeyError, TypeError, ValidationError, ValueError):
            return False
        if (
            admission_record.get("input_hash") != canonical_payload_hash(run_input)
            or persisted_run_input != run_input
            or persisted_admission != expected_admission
        ):
            return False

    for terminal in snapshot.source_verifier_terminals:
        if terminal.state != "SUCCEEDED":
            continue
        plan = plans[terminal.issuer_key_ref]
        run_input = plan.run_input
        if run_input.study_ref.startswith("official-initial-batch-verification:"):
            expected_work_type = "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
            expected_parent = True
        elif run_input.study_ref.startswith("official-round-verification:"):
            expected_work_type = "LIVE_RESEARCH_ROUND_SOURCE_VERIFIER"
            expected_parent = False
        else:
            return False
        try:
            artifact_id = UUID(str(terminal.artifact_ref).removeprefix("agent-artifact:"))
            application_id = UUID(
                str(terminal.application_ref).removeprefix("artifact-application:")
            )
        except (TypeError, ValueError):
            return False
        artifact = (
            AgentArtifact.objects.select_related("work_item", "team_run")
            .filter(
                id=artifact_id,
                organization_id=organization_id,
                team_run_id=team_run_id,
                producer_role="SOURCE_VERIFIER",
                status=AgentArtifactStatus.ACCEPTED,
            )
            .first()
        )
        if artifact is None or artifact.content_hash != terminal.artifact_hash:
            return False
        application = ArtifactApplication.objects.filter(
            id=application_id,
            organization_id=organization_id,
            artifact=artifact,
        ).first()
        if application is None:
            return False
        try:
            payload = SourceVerificationArtifactV3.model_validate_json(
                json.dumps(
                    artifact.structured_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except ValidationError:
            return False
        work_item = artifact.work_item
        expected_source_refs = list(
            dict.fromkeys(
                [
                    run_input.search_run_ref,
                    run_input.candidate_observation_ref,
                    run_input.account_researcher_work_item_ref,
                    run_input.source_verifier_work_item_ref,
                    run_input.evidence_index_ref,
                    *payload.source_fetch_attempt_refs,
                ]
            )
        )
        if (
            canonical_payload_hash(payload) != artifact.content_hash
            or artifact.organization_id != organization_id
            or artifact.team_run_id != team_run_id
            or artifact.work_item_id != work_item.id
            or artifact.execution_mode != ExecutionMode.LIVE
            or artifact.simulation
            or artifact.scenario_id is not None
            or artifact.correlation_id != team_run.correlation_id
            or payload.organization_id != run_input.organization_id
            or payload.team_run_id != run_input.team_run_id
            or payload.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or payload.candidate_observation_ref != run_input.candidate_observation_ref
            or payload.search_run_ref != run_input.search_run_ref
            or payload.evidence_index_ref != run_input.evidence_index_ref
            or payload.evidence_index_hash != run_input.evidence_index_hash
            or payload.prompt_bundle_version != run_input.prompt_bundle_version
            or payload.model_bundle_version != run_input.model_bundle_version
            or artifact.artifact_type != SOURCE_VERIFICATION
            or artifact.schema_version != SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3
            or artifact.status != AgentArtifactStatus.ACCEPTED
            or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
            or work_item.organization_id != organization_id
            or work_item.team_run_id != team_run_id
            or work_item.execution_mode != ExecutionMode.LIVE
            or work_item.simulation
            or work_item.scenario_id is not None
            or work_item.correlation_id != team_run.correlation_id
            or work_item.assigned_role != "SOURCE_VERIFIER"
            or f"team-work-item:{work_item.id}" != run_input.source_verifier_work_item_ref
            or work_item.work_type != expected_work_type
            or (work_item.parent_work_item_id is not None) != expected_parent
            or work_item.input_refs != [terminal.issuer_key_ref, run_input.evidence_index_ref]
            or work_item.required_artifact_schema
            != {"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3}
            or work_item.status != "SUCCEEDED"
            or work_item.attempt_count != 1
            or work_item.max_attempts != 1
            or work_item.output_artifact_ids != [str(artifact.id)]
            or artifact.model_snapshot != payload.model_bundle_version
            or artifact.prompt_version != payload.prompt_bundle_version
            or artifact.model_snapshot != work_item.model_snapshot
            or artifact.prompt_version != work_item.prompt_version
            or artifact.toolset_version != work_item.toolset_version
            or artifact.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
            or artifact.source_refs != expected_source_refs
            or artifact.evidence_refs != list(payload.evidence_snapshot_refs)
            or artifact.reason_codes != list(payload.reason_codes)
            or application.application_type != SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3
            or application.organization_id != organization_id
            or application.artifact_id != artifact.id
            or application.execution_mode != ExecutionMode.LIVE
            or application.simulation
            or application.scenario_id is not None
            or application.correlation_id != team_run.correlation_id
            or application.target_entity_type != SOURCE_VERIFIER_PROPOSAL_TARGET_V3
            or str(application.target_entity_id)
            != payload.candidate_observation_ref.removeprefix("search-candidate-observation:")
            or application.target_version != 1
            or application.application_service_version
            != SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3
            or application.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
        ):
            return False
        artifact_key_hash = hashlib.sha256(
            f"{run_input.team_run_id}:{artifact.content_hash}".encode()
        ).hexdigest()[:32]
        artifact_write = SourceVerificationArtifactWriteV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            structured_output=payload,
            content_hash=artifact.content_hash,
            idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
        )
        application_key_hash = hashlib.sha256(
            (f"{run_input.team_run_id}:{terminal.artifact_ref}:{artifact.content_hash}").encode()
        ).hexdigest()[:32]
        application_request = SourceVerifierApplicationRequestV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=terminal.artifact_ref,
            artifact_content_hash=artifact.content_hash,
            idempotency_key=f"source-verifier-application:{application_key_hash}",
        )
        expected_artifact_receipt = SourceVerificationArtifactRefV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=f"agent-artifact:{artifact.id}",
            content_hash=artifact.content_hash,
        )
        expected_application_receipt = SourceVerifierApplicationReceiptV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=expected_artifact_receipt.artifact_ref,
            artifact_content_hash=artifact.content_hash,
            application_ref=f"artifact-application:{application.id}",
            status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
            proposal_application_recorded=True,
            reason_codes=("FETCH_VERIFIED_PROPOSAL_RECORDED",),
        )
        try:
            artifact_record = artifact_ledger[artifact_write.idempotency_key]
            application_record = application_ledger[application_request.idempotency_key]
            artifact_receipt = _from_persisted_json(
                SourceVerificationArtifactRefV3,
                artifact_record["receipt"],
            )
            application_receipt = _from_persisted_json(
                SourceVerifierApplicationReceiptV3,
                application_record["receipt"],
            )
        except (KeyError, TypeError, ValidationError, ValueError):
            return False
        if (
            artifact_record.get("request_hash") != canonical_payload_hash(artifact_write)
            or application_record.get("request_hash") != canonical_payload_hash(application_request)
            or artifact_receipt != expected_artifact_receipt
            or application_receipt != expected_application_receipt
            or terminal.artifact_ref != expected_artifact_receipt.artifact_ref
            or terminal.artifact_hash != expected_artifact_receipt.content_hash
            or terminal.application_ref != expected_application_receipt.application_ref
            or canonical_payload_hash(application_receipt) != terminal.application_hash
        ):
            return False
    return True


def _parse_cycle_run_ledgers(
    *,
    raw_runs: list[dict[str, Any]],
    research_cycle_ref: str,
    proposal_counts: Mapping[str, Counter[str]],
) -> tuple[
    LiveResearchCyclePlanV2 | None,
    tuple[LiveResearchCycleRoundAuditRecordV2, ...],
    dict[int, tuple[LiveResearchCycleDecisionV2, TeamRun | None]],
    dict[int, tuple[Mapping[str, Any], LiveResearchRoundSnapshotV2]],
    list[str],
]:
    """Parse and independently recompute every immutable round receipt."""

    failures: list[str] = []
    parsed: list[
        tuple[
            dict[str, Any],
            LiveResearchCyclePlanV2,
            LiveResearchRoundSnapshotV2,
            LiveResearchCycleDecisionV2,
            LiveResearchOfficialBatchExecutionResultV2,
            LiveResearchDiscoveryRoundRunInputV2 | None,
        ]
    ] = []
    for raw in raw_runs:
        usage = raw["usage"] if isinstance(raw.get("usage"), Mapping) else {}
        if research_cycle_ref not in _cycle_ref_from_usage(usage):
            continue
        try:
            continuation_input = None
            continuation_result = None
            raw_continuation_input = usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2)
            if isinstance(raw_continuation_input, Mapping):
                continuation_input = _from_persisted_json(
                    LiveResearchDiscoveryRoundRunInputV2,
                    raw_continuation_input,
                )
            raw_continuation_result = usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2)
            if isinstance(raw_continuation_result, Mapping):
                continuation_result = _from_persisted_json(
                    LiveResearchDiscoveryRoundResultV2,
                    raw_continuation_result,
                )

            if continuation_result is not None and continuation_input is not None:
                cycle_plan = continuation_input.research_cycle_plan
                snapshot = continuation_result.round_snapshot
                decision = continuation_result.cycle_decision
                raw_scheduling_intent = usage.get(
                    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2
                )
                scheduling_intent = None
                if decision.action is LiveResearchRoundActionV1.ITERATE:
                    scheduling_intent = _from_persisted_json(
                        LiveResearchRoundSchedulingIntentV2,
                        raw_scheduling_intent,
                    )
                    if scheduling_intent.decision != decision:
                        raise ValueError("continuation scheduling intent crossed decision")
                elif raw_scheduling_intent is not None:
                    raise ValueError("terminal continuation has a scheduling intent")
                raw_batch_receipt = usage.get(
                    LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2
                )
                batch_receipt = _from_persisted_json(
                    LiveResearchDiscoveryRoundBatchReceiptV2,
                    raw_batch_receipt,
                )
                batch_result = batch_receipt.batch_result
                raw_claims = usage.get(
                    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2
                )
                raw_terminals = usage.get(
                    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2
                )
                plan_keys = tuple(
                    item.issuer_key_ref for item in batch_receipt.source_verifier_plans
                )
                raw_claims = _settlement_ledger_or_empty(raw_claims, plan_keys=plan_keys)
                raw_terminals = _settlement_ledger_or_empty(raw_terminals, plan_keys=plan_keys)
                claims = tuple(
                    _from_persisted_json(
                        LiveResearchDiscoveryRoundSourceVerifierClaimV2,
                        raw_claims[key],
                    )
                    for key in plan_keys
                )
                persisted_terminals = tuple(
                    _from_persisted_json(
                        LiveResearchSourceVerifierTerminalV2,
                        raw_terminals[key],
                    )
                    for key in plan_keys
                )
                assert_live_research_discovery_source_verifier_settlement_v2(
                    batch=batch_receipt,
                    claims=claims,
                    terminals=persisted_terminals,
                )
                if (
                    set(raw_claims) != set(plan_keys)
                    or set(raw_terminals) != set(plan_keys)
                    or any(
                        claim.issuer_key_ref != key or claim.model_request_limit != 1
                        for key, claim in zip(plan_keys, claims, strict=True)
                    )
                    or persisted_terminals != continuation_result.source_verifier_terminals
                    or raw.get("result_refs")
                    != canonical_live_research_discovery_round_result_refs_v2(
                        result=continuation_result,
                        batch=batch_receipt,
                        scheduling_intent=scheduling_intent,
                    )
                ):
                    raise ValueError("continuation verifier/result closure drifted")
            else:
                cycle_plan = _from_persisted_json(
                    LiveResearchCyclePlanV2,
                    usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2],
                )
                snapshot = _from_persisted_json(
                    LiveResearchRoundSnapshotV2,
                    usage[LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2],
                )
                decision = _from_persisted_json(
                    LiveResearchCycleDecisionV2,
                    usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2],
                )
                initial_batch = _from_persisted_json(
                    LiveResearchDiscoveryRoundBatchReceiptV2,
                    usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2],
                )
                batch_result = initial_batch.batch_result
                team_result = _from_persisted_json(
                    LiveResearchTeamRunResultV1,
                    usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1],
                )
                raw_claims = usage.get(
                    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2
                )
                raw_terminals = usage.get(
                    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2
                )
                plan_keys = tuple(
                    item.issuer_key_ref for item in initial_batch.source_verifier_plans
                )
                raw_claims = _settlement_ledger_or_empty(raw_claims, plan_keys=plan_keys)
                raw_terminals = _settlement_ledger_or_empty(raw_terminals, plan_keys=plan_keys)
                claims = tuple(
                    _from_persisted_json(
                        LiveResearchDiscoveryRoundSourceVerifierClaimV2,
                        raw_claims[key],
                    )
                    for key in plan_keys
                )
                persisted_terminals = tuple(
                    _from_persisted_json(
                        LiveResearchSourceVerifierTerminalV2,
                        raw_terminals[key],
                    )
                    for key in plan_keys
                )
                assert_live_research_discovery_source_verifier_settlement_v2(
                    batch=initial_batch,
                    claims=claims,
                    terminals=persisted_terminals,
                )
                raw_scheduling_intent = usage.get(
                    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2
                )
                scheduling_intent = None
                if decision.action is LiveResearchRoundActionV1.ITERATE:
                    scheduling_intent = _from_persisted_json(
                        LiveResearchRoundSchedulingIntentV2,
                        raw_scheduling_intent,
                    )
                    if scheduling_intent.decision != decision:
                        raise ValueError("initial scheduling intent crossed decision")
                elif raw_scheduling_intent is not None:
                    raise ValueError("terminal initial round has a scheduling intent")
                if (
                    initial_batch.round_number != 1
                    or initial_batch.research_cycle_ref != cycle_plan.research_cycle_ref
                    or initial_batch.team_run_id != f"team-run:{raw['id']}"
                    or set(raw_claims) != set(plan_keys)
                    or set(raw_terminals) != set(plan_keys)
                    or any(
                        claim.organization_id != initial_batch.organization_id
                        or claim.team_run_id != initial_batch.team_run_id
                        or claim.issuer_key_ref != key
                        or claim.plan_ref != plan.plan_ref
                        or claim.plan_hash != plan.plan_hash
                        for key, plan, claim in zip(
                            plan_keys,
                            initial_batch.source_verifier_plans,
                            claims,
                            strict=True,
                        )
                    )
                    or any(
                        terminal.issuer_key_ref != key
                        or terminal.run_input_ref != plan.run_input_ref
                        or terminal.run_input_hash != plan.run_input_hash
                        or terminal.evidence_index_ref != plan.evidence_index_ref
                        or terminal.evidence_index_hash != plan.evidence_index_hash
                        for key, plan, terminal in zip(
                            plan_keys,
                            initial_batch.source_verifier_plans,
                            persisted_terminals,
                            strict=True,
                        )
                    )
                    or snapshot.source_verifier_terminals != persisted_terminals
                    or team_result.outcome is not LiveResearchTeamOutcomeV1.NOOP
                    or raw.get("result_refs")
                    != canonical_live_research_initial_cycle_result_refs_v2(
                        team_run_id=raw["id"],
                        result=team_result,
                        batch=initial_batch,
                        snapshot=snapshot,
                        decision=decision,
                        terminals=persisted_terminals,
                        scheduling_intent=scheduling_intent,
                    )
                ):
                    raise ValueError("initial verifier/result closure drifted")
            if (
                cycle_plan.research_cycle_ref != research_cycle_ref
                or snapshot.research_cycle_ref != research_cycle_ref
                or decision.research_cycle_ref != research_cycle_ref
            ):
                raise ValueError("cycle reference drifted")
        except (KeyError, TypeError, ValidationError, ValueError):
            _failure(failures, "ROUND_LEDGER_SCHEMA_INVALID")
            continue
        parsed.append(
            (
                raw,
                cycle_plan,
                snapshot,
                decision,
                batch_result,
                continuation_input,
            )
        )

    parsed.sort(key=lambda item: item[2].round_number)
    cycle_plan = parsed[0][1] if parsed else None
    records: list[LiveResearchCycleRoundAuditRecordV2] = []
    decisions: dict[int, tuple[LiveResearchCycleDecisionV2, TeamRun | None]] = {}
    source_usage_by_round: dict[int, tuple[Mapping[str, Any], LiveResearchRoundSnapshotV2]] = {}
    previous_snapshots: tuple[LiveResearchRoundSnapshotV2, ...] = ()
    for raw, run_cycle, snapshot, decision, batch_result, continuation_input in parsed:
        usage = raw["usage"] if isinstance(raw.get("usage"), Mapping) else {}
        typed_exact = bool(cycle_plan is not None and run_cycle == cycle_plan)
        try:
            previous = previous_snapshots[-1] if previous_snapshots else None
            expected_plan = build_live_research_round_plan_v2(
                run_cycle,
                round_number=snapshot.round_number,
                previous_round_result_ref=(
                    previous.batch_result_ref if previous is not None else None
                ),
                previous_round_result_hash=(
                    previous.batch_result_hash if previous is not None else None
                ),
                excluded_issuer_key_refs=tuple(
                    sorted(
                        {
                            issuer_ref
                            for prior in previous_snapshots
                            for issuer_ref in prior.observed_issuer_key_refs
                        }
                    )
                ),
            )
            if continuation_input is not None and continuation_input.round_plan != expected_plan:
                typed_exact = False
            expected_snapshot = project_live_research_batch_round_snapshot_v2(
                run_cycle,
                expected_plan,
                batch_result,
                batch_result_ref=snapshot.batch_result_ref,
                previous_rounds=previous_snapshots,
                source_verifier_terminals=snapshot.source_verifier_terminals,
            )
            expected_decision = reduce_live_research_cycle_v2(
                LiveResearchCycleProgressV2(
                    cycle_plan=run_cycle,
                    completed_rounds=(*previous_snapshots, expected_snapshot),
                )
            )
            typed_exact = bool(
                typed_exact
                and expected_snapshot == snapshot
                and expected_decision == decision
                and snapshot.team_run_ref == f"team-run:{raw['id']}"
                and _source_verifier_rows_are_exact(
                    organization_id=raw["organization_id"],
                    team_run_id=raw["id"],
                    snapshot=snapshot,
                )
            )
        except (TypeError, ValidationError, ValueError):
            typed_exact = False
        template = run_cycle.window_templates[
            min(snapshot.round_number, len(run_cycle.window_templates)) - 1
        ].publication_window
        role_counter = proposal_counts.get(str(raw["id"]), Counter())
        records.append(
            LiveResearchCycleRoundAuditRecordV2(
                team_run_id=str(raw["id"]),
                status=str(raw["status"]),
                outcome=str(raw["outcome"]),
                round_number=snapshot.round_number,
                date_from=template.date_from,
                date_to=template.date_to,
                observed_issuer_key_refs=snapshot.observed_issuer_key_refs,
                net_new_issuer_key_refs=snapshot.net_new_issuer_key_refs,
                duplicate_issuer_key_refs=snapshot.duplicate_issuer_key_refs,
                issuer_terminal_issuer_key_refs=tuple(
                    item.issuer_key_ref for item in snapshot.issuer_terminals
                ),
                evidence_complete_issuer_key_refs=(
                    snapshot.source_verifier_planned_issuer_key_refs
                ),
                source_verifier_terminal_issuer_key_refs=tuple(
                    item.issuer_key_ref for item in snapshot.source_verifier_terminals
                ),
                source_verifier_model_requests_by_issuer=tuple(
                    (item.issuer_key_ref, item.model_request_count)
                    for item in snapshot.source_verifier_terminals
                ),
                proposal_role_counts=tuple(
                    sorted((role, int(count)) for role, count in role_counter.items())
                ),
                search_call_count=snapshot.search_call_count,
                document_count=snapshot.raw_document_count,
                issuer_verification_count=snapshot.issuer_verification_count,
                official_pdf_fetch_count=snapshot.official_pdf_fetch_count,
                source_verifier_model_request_count=(snapshot.source_verifier_model_request_count),
                qualification_grant_count=snapshot.qualification_grant_count,
                journey_write_count=snapshot.journey_write_count,
                page_write_count=snapshot.page_write_count,
                channel_write_count=snapshot.channel_write_count,
                provider_send_count=snapshot.provider_send_count,
                customer_side_effect_count=snapshot.customer_side_effect_count,
                external_side_effect_count=snapshot.external_side_effect_count,
                decision_action=decision.action.value,
                typed_lineage_exact=typed_exact,
            )
        )
        decisions[snapshot.round_number] = (decision, None)
        source_usage_by_round[snapshot.round_number] = (usage, snapshot)
        previous_snapshots = (*previous_snapshots, snapshot)

    return (
        cycle_plan,
        tuple(records),
        decisions,
        source_usage_by_round,
        failures,
    )


def _collect_transitions(
    *,
    organization_id: UUID,
    binding_id: UUID,
    rounds: tuple[LiveResearchCycleRoundAuditRecordV2, ...],
    usage_by_round: Mapping[int, tuple[Mapping[str, Any], LiveResearchRoundSnapshotV2]],
) -> tuple[tuple[LiveResearchCycleTransitionAuditRecordV2, ...], list[str]]:
    transitions: list[LiveResearchCycleTransitionAuditRecordV2] = []
    failures: list[str] = []
    for current, next_round in zip(rounds[:-1], rounds[1:], strict=True):
        usage = usage_by_round.get(current.round_number, ({}, None))[0]
        try:
            intent = _from_persisted_json(
                LiveResearchRoundSchedulingIntentV2,
                usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2],
            )
            receipt = _from_persisted_json(
                LiveResearchRoundMaterializationReceiptV2,
                usage[LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2],
            )
            command_id = UUID(str(receipt.runtime_command_ref).removeprefix("runtime-command:"))
            outbox_id = UUID(str(receipt.outbox_ref).removeprefix("runtime-outbox:"))
            command = RuntimeCommand.objects.filter(
                id=command_id,
                organization_id=organization_id,
                runtime_binding_id=binding_id,
            ).first()
            outbox = RuntimeOutboxMessage.objects.filter(
                id=outbox_id,
                organization_id=organization_id,
                runtime_binding_id=binding_id,
            ).first()
            if command is None or outbox is None:
                raise ValueError("command or outbox missing")
            expected_command_key = f"system:auto-research-round:{intent.intent_hash[7:]}"[:255]
            expected_command_request_hash = canonical_request_hash(
                operation="company_growth_team.automatic_research_round.v2",
                payload={
                    "intent_ref": intent.intent_ref,
                    "intent_hash": intent.intent_hash,
                    "team_run_id": next_round.team_run_id,
                    "round_number": next_round.round_number,
                },
            )
            expected_command_payload = {
                "runtime_lane": LIVE_RESEARCH_DISCOVERY_ROUND_RUNTIME_LANE_V2,
                "live_research_child_lane": (LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2),
                "wake_ref": f"automatic-round:{intent.intent_hash[7:39]}",
                "live_research_discovery_round_run_input": (
                    intent.next_run_input.model_dump(mode="json")
                ),
            }
            expected_outbox_payload_hash = canonical_request_hash(
                operation="runtime_command_outbox.v1",
                payload={
                    "command_id": str(command.id),
                    "command_type": RuntimeCommandType.WAKE,
                },
            )
            lineage_exact = bool(
                receipt.intent_ref == intent.intent_ref
                and receipt.intent_hash == intent.intent_hash
                and receipt.source_team_run_ref == f"team-run:{current.team_run_id}"
                and receipt.next_team_run_ref == f"team-run:{next_round.team_run_id}"
                and intent.next_run_input.round_plan.round_number == next_round.round_number
                and intent.next_run_input.team_run_id == f"team-run:{next_round.team_run_id}"
                and receipt.runtime_command_ref == f"runtime-command:{command.id}"
                and receipt.outbox_ref == f"runtime-outbox:{outbox.id}"
                and command.actor_id == "live-research-round-materializer-v2"
                and command.target_generation == intent.binding_generation
                and command.domain_revision == receipt.domain_revision
                and command.idempotency_key == expected_command_key
                and command.request_hash == expected_command_request_hash
                and command.payload == expected_command_payload
                and command.status == RuntimeCommandStatus.APPLIED
                and outbox.command_id == command.id
                and outbox.workflow_id == command.runtime_binding.workflow_id
                and outbox.status == OutboxStatus.DELIVERED
                and outbox.delivered_at is not None
                and outbox.schema_version == "showra.growth.runtime-command-outbox.v1"
                and outbox.payload_ref == f"runtime-command:{command.id}"
                and outbox.payload_hash == expected_outbox_payload_hash
                and outbox.idempotency_key == f"runtime-command-delivery:{command.id}"
            )
            transitions.append(
                LiveResearchCycleTransitionAuditRecordV2(
                    source_round_number=current.round_number,
                    next_round_number=next_round.round_number,
                    source_team_run_id=current.team_run_id,
                    next_team_run_id=next_round.team_run_id,
                    actor_type=command.actor_type,
                    command_type=command.command_type,
                    command_team_run_id=(str(command.team_run_id) if command.team_run_id else None),
                    command_domain_revision=command.domain_revision,
                    outbox_command_id=(str(outbox.command_id) if outbox.command_id else None),
                    outbox_destination=outbox.destination,
                    outbox_message_type=outbox.message_type,
                    materialization_state=receipt.state.value,
                    materialization_domain_revision=receipt.domain_revision,
                    lineage_exact=lineage_exact,
                )
            )
        except (KeyError, TypeError, ValidationError, ValueError):
            _failure(failures, "SYSTEM_WAKE_OUTBOX_LEDGER_INVALID")
    return tuple(transitions), failures


def _business_write_counts(*, organization_id: UUID, correlation_id: UUID) -> dict[str, int]:
    return {
        "qualification_decisions": ShadowQualificationDecision.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
        "qualification_evidence_links": QualificationEvidenceLink.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
        "prospect_journeys": ProspectJourney.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
        "delivery_attempts": DeliveryAttempt.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
        "smtp_delivery_ledger_entries": SmtpDeliveryLedgerEntry.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
        "engagement_events": EngagementEvent.objects.filter(
            organization_id=organization_id,
            correlation_id=correlation_id,
        ).count(),
    }


def collect_live_research_cycle_database_audit_v2(
    *,
    organization_id: UUID,
    runtime_binding_id: UUID,
    research_cycle_ref: str | None = None,
) -> dict[str, Any]:
    """Collect one consistent control-plane snapshot under READ ONLY."""

    with _read_only_database_snapshot():
        binding = (
            TeamRuntimeBinding.objects.select_related("team", "mandate")
            .filter(id=runtime_binding_id, organization_id=organization_id)
            .first()
        )
        if binding is None:
            return {
                "accepted": False,
                "checks": {},
                "failures": ["RUNTIME_BINDING_NOT_FOUND"],
                "research_cycle_ref": research_cycle_ref,
            }
        binding_exact = bool(
            binding.execution_mode == ExecutionMode.LIVE
            and binding.execution_profile == ExecutionProfile.LIVE_SHADOW
            and not binding.simulation
            and binding.scenario_id is None
            and binding.desired_state == RuntimeDesiredState.RUNNING
            and binding.observed_state == RuntimeObservedState.RUNNING
        )
        raw_runs = list(
            TeamRun.objects.filter(
                organization_id=organization_id,
                runtime_binding=binding,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
            .order_by("created_at", "id")
            .values(
                "id",
                "organization_id",
                "status",
                "outcome",
                "usage",
                "result_refs",
                "created_at",
                "completed_at",
            )
        )
        discovered_refs = sorted(
            {
                ref
                for raw in raw_runs
                if isinstance(raw.get("usage"), Mapping)
                for ref in _cycle_ref_from_usage(raw["usage"])
            }
        )
        selected_ref = research_cycle_ref
        selection_failures: list[str] = []
        if selected_ref is None:
            if len(discovered_refs) == 1:
                selected_ref = discovered_refs[0]
            elif not discovered_refs:
                _failure(selection_failures, "RESEARCH_CYCLE_NOT_FOUND")
            else:
                _failure(selection_failures, "RESEARCH_CYCLE_AMBIGUOUS")
        elif selected_ref not in discovered_refs:
            _failure(selection_failures, "RESEARCH_CYCLE_NOT_FOUND")
        if selected_ref is None or selection_failures:
            return {
                "accepted": False,
                "checks": {"binding_live_shadow": binding_exact},
                "failures": selection_failures,
                "research_cycle_ref": selected_ref,
                "available_research_cycle_refs": discovered_refs,
                "binding": _binding_report(binding),
            }

        cycle_run_ids = [
            raw["id"]
            for raw in raw_runs
            if isinstance(raw.get("usage"), Mapping)
            and selected_ref in _cycle_ref_from_usage(raw["usage"])
        ]
        proposal_counts = _proposal_counts_by_run(cycle_run_ids)
        (
            cycle_plan,
            rounds,
            _decisions,
            usage_by_round,
            parse_failures,
        ) = _parse_cycle_run_ledgers(
            raw_runs=raw_runs,
            research_cycle_ref=selected_ref,
            proposal_counts=proposal_counts,
        )
        transitions, transition_failures = _collect_transitions(
            organization_id=organization_id,
            binding_id=binding.id,
            rounds=rounds,
            usage_by_round=usage_by_round,
        )
        business_counts = _business_write_counts(
            organization_id=organization_id,
            correlation_id=binding.correlation_id,
        )
        cycle_plan_exact = bool(
            binding_exact
            and cycle_plan is not None
            and cycle_plan.research_cycle_ref == selected_ref
            and cycle_plan.planned_round_count <= 3
            and cycle_plan.planning_request.authority.max_search_calls_total <= 3
            and cycle_plan.planning_request.authority.max_documents_total <= 30
            and cycle_plan.planning_request.authority.max_issuer_verifications_total <= 15
            and cycle_plan.planning_request.authority.max_official_pdf_fetches_total <= 15
            and cycle_plan.planning_request.authority.max_source_verifier_model_requests_total <= 15
        )
        report = evaluate_live_research_cycle_records_v2(
            research_cycle_ref=selected_ref,
            rounds=rounds,
            transitions=transitions,
            business_write_counts=business_counts,
            cycle_plan_exact=cycle_plan_exact,
        )
        for failure in (*parse_failures, *transition_failures):
            _failure(report["failures"], failure)
        report["accepted"] = not report["failures"] and bool(rounds)
        report["available_research_cycle_refs"] = discovered_refs
        report["binding"] = _binding_report(binding)
        report["organization_id"] = str(organization_id)
        report["runtime_binding_id"] = str(binding.id)
        return report


def _binding_report(binding: TeamRuntimeBinding) -> dict[str, Any]:
    return {
        "runtime_binding_id": str(binding.id),
        "team_id": str(binding.team_id),
        "activation_epoch": binding.activation_epoch,
        "generation": binding.generation,
        "last_domain_revision": binding.last_domain_revision,
        "workflow_id": binding.workflow_id,
        "temporal_namespace": binding.temporal_namespace,
        "task_queue": binding.task_queue,
        "desired_state": binding.desired_state,
        "observed_state": binding.observed_state,
    }


async def collect_live_research_cycle_temporal_audit_v2(
    database_report: Mapping[str, Any],
) -> dict[str, Any]:
    """Query, but never signal, the existing Supervisor."""

    binding = database_report.get("binding")
    team_run_ids = database_report.get("team_run_ids")
    if not isinstance(binding, Mapping) or not isinstance(team_run_ids, list) or not team_run_ids:
        return {
            "state": "NOT_QUERYABLE",
            "accepted": False,
            "checks": {},
            "failures": ["TEMPORAL_QUERY_INPUT_INVALID"],
        }
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=str(binding["temporal_namespace"]),
        task_queue=str(binding["task_queue"]),
    )
    client = await connect_runtime_client(runtime_settings)
    dispatcher = LiveResearchSupervisorDispatcherV1(
        client,
        task_queue=str(binding["task_queue"]),
    )
    snapshot = LiveResearchSupervisorSnapshotV1.model_validate(
        await dispatcher.snapshot(str(binding["workflow_id"]))
    )
    final_team_run_ref = f"team-run:{team_run_ids[-1]}"
    checks = {
        "binding_lineage": bool(
            snapshot.runtime_binding_id
            == f"runtime-binding:{database_report['runtime_binding_id']}"
            and snapshot.activation_epoch == binding["activation_epoch"]
            and snapshot.binding_generation == binding["generation"]
            and snapshot.supervisor_workflow_id == binding["workflow_id"]
        ),
        "cycle_idle": bool(
            snapshot.status is LiveResearchSupervisorStatusV1.WAITING
            and not snapshot.pause_requested
            and not snapshot.stop_requested
            and snapshot.last_applied_revision == binding["last_domain_revision"]
            and snapshot.active_child_workflow_id is None
            and snapshot.active_team_run_id is None
            and snapshot.pending_wake_count == 0
            and snapshot.last_team_run_id == final_team_run_ref
        ),
        "zero_customer_effects": bool(
            snapshot.supervisor_provider_call_count == 0
            and snapshot.provider_send_count == 0
            and snapshot.customer_side_effect_count == 0
            and snapshot.external_side_effect_count == 0
        ),
    }
    failures = [
        code
        for name, code in (
            ("binding_lineage", "TEMPORAL_BINDING_LINEAGE_INVALID"),
            ("cycle_idle", "TEMPORAL_CYCLE_NOT_IDLE"),
            ("zero_customer_effects", "TEMPORAL_CUSTOMER_EFFECT_INVALID"),
        )
        if not checks[name]
    ]
    return {
        "state": "QUERIED",
        "accepted": not failures,
        "checks": checks,
        "failures": failures,
    }


def run_live_research_cycle_acceptance_audit_v2(
    *,
    organization_id: UUID,
    runtime_binding_id: UUID,
    research_cycle_ref: str | None = None,
    query_temporal: bool = False,
) -> dict[str, Any]:
    """Run the reissuable audit; all invocation counters are always zero."""

    database = collect_live_research_cycle_database_audit_v2(
        organization_id=organization_id,
        runtime_binding_id=runtime_binding_id,
        research_cycle_ref=research_cycle_ref,
    )
    temporal: dict[str, Any] = {
        "state": "NOT_QUERIED",
        "accepted": None,
        "checks": {},
        "failures": [],
    }
    if query_temporal and database.get("accepted"):
        try:
            temporal = asyncio.run(collect_live_research_cycle_temporal_audit_v2(database))
        except Exception:
            temporal = {
                "state": "QUERY_FAILED",
                "accepted": False,
                "checks": {},
                "failures": ["TEMPORAL_READ_ONLY_QUERY_FAILED"],
            }
    accepted = bool(database.get("accepted")) and (
        not query_temporal or temporal.get("accepted") is True
    )
    return {
        "schema_version": LIVE_RESEARCH_CYCLE_ACCEPTANCE_SCHEMA_V2,
        "accepted": accepted,
        "audit_mode": "READ_ONLY",
        "network_scope": ("DATABASE_AND_TEMPORAL_QUERY" if query_temporal else "DATABASE_ONLY"),
        "organization_id": str(organization_id),
        "runtime_binding_id": str(runtime_binding_id),
        "research_cycle_ref": database.get("research_cycle_ref", research_cycle_ref),
        "commands_dispatched": 0,
        "provider_calls": 0,
        "model_requests": 0,
        "database": database,
        "temporal": temporal,
    }


__all__ = [
    "LIVE_RESEARCH_CYCLE_ACCEPTANCE_SCHEMA_V2",
    "LiveResearchCycleRoundAuditRecordV2",
    "LiveResearchCycleTransitionAuditRecordV2",
    "collect_live_research_cycle_database_audit_v2",
    "collect_live_research_cycle_temporal_audit_v2",
    "evaluate_live_research_cycle_records_v2",
    "run_live_research_cycle_acceptance_audit_v2",
]
