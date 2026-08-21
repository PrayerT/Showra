"""Durable control-plane materialization for automatic research rounds.

The LIVE Worker may record an immutable ``ITERATE`` intent in the TeamRun it
already owns.  It deliberately cannot create RuntimeCommands or outbox rows.
This module is the control-plane half: it rechecks every mutable fence and, in
one PostgreSQL transaction, creates exactly one continuation TeamRun, SYSTEM
WAKE command, Temporal outbox message, idempotency receipt, and audit/event
lineage.  A periodic reconciler makes an ``on_commit`` enqueue loss harmless.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import Field, StrictStr, ValidationError, model_validator

from audit.models import ActorType, AuditEvent
from common.idempotency import canonical_request_hash
from organizations.models import Organization, OrganizationStatus, OrganizationType
from providers.contracts import StrictProviderDTO, canonical_sha256
from team_runtime.models import (
    CommandActorType,
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    OutboxDestination,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    assert_live_research_discovery_source_verifier_settlement_v2,
)
from .live_research_discovery_round_names import (
    live_research_discovery_round_child_workflow_id_v2,
)
from .live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from .live_research_official_search import LiveResearchOfficialSearchExecutionRequestV1
from .live_research_round_planning import (
    LiveResearchCycleDecisionV2,
    LiveResearchCyclePlanV2,
    LiveResearchCycleProgressV2,
    LiveResearchRoundPlanV2,
    LiveResearchRoundSnapshotV2,
    LiveResearchSourceVerifierTerminalV2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from .live_research_round_strategy import LiveResearchRoundActionV1
from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from .live_research_team_contracts import (
    LiveResearchTeamRunResultV1,
)
from .portfolio_django_port import mandate_content_hash

LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2 = "live_research_round_scheduling_intent_v2"
LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2 = "live_research_round_materialization_v2"
LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2 = "live_research_discovery_round_run_input_v2"
LIVE_RESEARCH_DISCOVERY_ROUND_RUNTIME_LANE_V2 = "AGENT_LED_LIVE_RESEARCH_V2"
LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2 = "AGENT_LED_LIVE_RESEARCH_DISCOVERY_ROUND_V2"
LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1 = "live_research_doubao_continuation_v1"
LIVE_RESEARCH_DOUBAO_CONTINUATION_MATERIALIZED_USAGE_KEY_V1 = (
    "live_research_doubao_continuation_materialized_v1"
)

Reference = Annotated[
    StrictStr,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
BareHash = Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]
PrefixedHash = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
ReasonCode = Annotated[
    StrictStr,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]


class LiveResearchRoundMaterializationStateV2(StrEnum):
    MATERIALIZED = "MATERIALIZED"
    CLOSED = "CLOSED"


class LiveResearchRoundSchedulingIntentV2(StrictProviderDTO):
    """Immutable worker-produced instruction; it does not itself authorize I/O."""

    schema_version: Literal["showra.growth.live-research-round-scheduling-intent.v2"] = (
        "showra.growth.live-research-round-scheduling-intent.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    source_team_run_ref: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    source_domain_revision: int = Field(ge=1)
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: BareHash
    official_research_cycle_authority_ref: Reference
    official_research_cycle_authority_hash: BareHash
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    decision_ref: Reference
    decision_hash: PrefixedHash
    decision: LiveResearchCycleDecisionV2
    next_run_input: LiveResearchDiscoveryRoundRunInputV2
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    intent_ref: Reference
    intent_hash: PrefixedHash

    @model_validator(mode="after")
    def intent_is_exact_and_hash_bound(self) -> Self:
        decision = self.decision
        directive = decision.next_round_directive
        run_input = self.next_run_input
        if (
            decision.action is not LiveResearchRoundActionV1.ITERATE
            or directive is None
            or decision.decision_ref != self.decision_ref
            or decision.decision_hash != self.decision_hash
            or decision.organization_id != self.organization_id
            or decision.research_cycle_ref != self.research_cycle_ref
            or decision.research_cycle_hash != self.research_cycle_hash
            or decision.cycle_plan_hash != self.cycle_plan_hash
            or directive.next_round_plan != run_input.round_plan
            or directive.previous_team_run_ref != self.source_team_run_ref
            or directive.official_research_cycle_authority_ref
            != self.official_research_cycle_authority_ref
            or directive.official_research_cycle_authority_hash
            != self.official_research_cycle_authority_hash
            or run_input.organization_id != self.organization_id
            or run_input.team_id != self.team_id
            or run_input.runtime_binding_id != self.runtime_binding_id
            or run_input.activation_epoch != self.activation_epoch
            or run_input.binding_generation != self.binding_generation
            or run_input.mandate_ref != self.mandate_ref
            or run_input.mandate_version != self.mandate_version
            or run_input.mandate_content_hash != self.mandate_content_hash
            or run_input.official_research_cycle_authority.authority_ref
            != self.official_research_cycle_authority_ref
            or run_input.official_research_cycle_authority_hash
            != self.official_research_cycle_authority_hash
        ):
            raise ValueError("automatic round intent crossed its reducer or runtime fence")
        body = self.model_dump(mode="json", exclude={"intent_ref", "intent_hash"})
        expected = canonical_sha256(body)
        if self.intent_hash != expected or self.intent_ref != (
            f"official-round-scheduling-intent:{expected[7:39]}"
        ):
            raise ValueError("automatic round intent hash drifted")
        return self


class LiveResearchRoundMaterializationReceiptV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-round-materialization-receipt.v2"] = (
        "showra.growth.live-research-round-materialization-receipt.v2"
    )
    organization_id: Reference
    source_team_run_ref: Reference
    intent_ref: Reference
    intent_hash: PrefixedHash
    state: LiveResearchRoundMaterializationStateV2
    reason_code: ReasonCode
    next_team_run_ref: Reference | None = None
    runtime_command_ref: Reference | None = None
    outbox_ref: Reference | None = None
    domain_revision: int | None = Field(default=None, ge=1)
    receipt_ref: Reference
    receipt_hash: PrefixedHash

    @model_validator(mode="after")
    def receipt_is_atomic_and_hash_bound(self) -> Self:
        materialized_values = (
            self.next_team_run_ref,
            self.runtime_command_ref,
            self.outbox_ref,
            self.domain_revision,
        )
        if self.state is LiveResearchRoundMaterializationStateV2.MATERIALIZED:
            if any(value is None for value in materialized_values):
                raise ValueError("materialized receipt requires every durable result ref")
        elif any(value is not None for value in materialized_values):
            raise ValueError("closed receipt cannot claim a materialized continuation")
        body = self.model_dump(mode="json", exclude={"receipt_ref", "receipt_hash"})
        expected = canonical_sha256(body)
        if self.receipt_hash != expected or self.receipt_ref != (
            f"official-round-materialization:{expected[7:39]}"
        ):
            raise ValueError("round materialization receipt hash drifted")
        return self


class LiveResearchRoundMaterializationConflict(RuntimeError):
    """The pending intent is invalid and has been closed fail-safe."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def deterministic_live_research_round_team_run_id_v2(
    *, research_cycle_ref: str, round_number: int
) -> uuid.UUID:
    if not research_cycle_ref.strip() or not 2 <= round_number <= 3:
        raise ValueError("automatic continuation round identity is invalid")
    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"showra:live-research-cycle:{research_cycle_ref}:round:{round_number}:team-run:v2",
    )


def build_live_research_round_scheduling_intent_v2(
    *,
    decision: LiveResearchCycleDecisionV2,
    next_run_input: LiveResearchDiscoveryRoundRunInputV2,
    source_domain_revision: int,
) -> LiveResearchRoundSchedulingIntentV2:
    directive = decision.next_round_directive
    if decision.action is not LiveResearchRoundActionV1.ITERATE or directive is None:
        raise ValueError("only an ITERATE decision can produce a scheduling intent")
    body = {
        "schema_version": "showra.growth.live-research-round-scheduling-intent.v2",
        "organization_id": next_run_input.organization_id,
        "team_id": next_run_input.team_id,
        "runtime_binding_id": next_run_input.runtime_binding_id,
        "source_team_run_ref": directive.previous_team_run_ref,
        "activation_epoch": next_run_input.activation_epoch,
        "binding_generation": next_run_input.binding_generation,
        "source_domain_revision": source_domain_revision,
        "mandate_ref": next_run_input.mandate_ref,
        "mandate_version": next_run_input.mandate_version,
        "mandate_content_hash": next_run_input.mandate_content_hash,
        "official_research_cycle_authority_ref": (directive.official_research_cycle_authority_ref),
        "official_research_cycle_authority_hash": (
            directive.official_research_cycle_authority_hash
        ),
        "research_cycle_ref": decision.research_cycle_ref,
        "research_cycle_hash": decision.research_cycle_hash,
        "cycle_plan_hash": decision.cycle_plan_hash,
        "decision_ref": decision.decision_ref,
        "decision_hash": decision.decision_hash,
        "decision": decision,
        "next_run_input": next_run_input,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    digest = canonical_sha256(body)
    return LiveResearchRoundSchedulingIntentV2(
        **body,
        intent_ref=f"official-round-scheduling-intent:{digest[7:39]}",
        intent_hash=digest,
    )


def record_live_research_round_scheduling_intent_v2(
    team_run: TeamRun,
    intent: LiveResearchRoundSchedulingIntentV2,
) -> None:
    """CAS one immutable intent into a TeamRun transaction owned by its port."""

    intent = LiveResearchRoundSchedulingIntentV2.model_validate_json(intent.model_dump_json())
    expected_run_ref = f"team-run:{team_run.id}"
    if (
        intent.source_team_run_ref != expected_run_ref
        or intent.organization_id != f"organization:{team_run.organization_id}"
        or intent.team_id != f"company-growth-team:{team_run.team_id}"
        or intent.runtime_binding_id != f"runtime-binding:{team_run.runtime_binding_id}"
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
    ):
        raise ValueError("round scheduling intent crossed its source TeamRun")
    usage = dict(team_run.usage)
    stored = usage.get(LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2)
    payload = intent.model_dump(mode="json")
    if stored is not None:
        if stored != payload:
            raise ValueError("round scheduling intent CAS conflict")
        return
    if LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2 in usage:
        raise ValueError("round materialization exists without its immutable intent")
    usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2] = payload
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])


def _uuid_ref(value: str, *, prefix: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        raise LiveResearchRoundMaterializationConflict("AUTO_ROUND_REFERENCE_INVALID")
    candidate = value.removeprefix(marker).split(":", 1)[0]
    try:
        parsed = uuid.UUID(candidate)
    except (TypeError, ValueError) as exc:
        raise LiveResearchRoundMaterializationConflict("AUTO_ROUND_REFERENCE_INVALID") from exc
    if candidate != str(parsed):
        raise LiveResearchRoundMaterializationConflict("AUTO_ROUND_REFERENCE_INVALID")
    return parsed


def _materialization_receipt(
    *,
    intent: LiveResearchRoundSchedulingIntentV2,
    state: LiveResearchRoundMaterializationStateV2,
    reason_code: str,
    team_run: TeamRun | None = None,
    command: RuntimeCommand | None = None,
    outbox: RuntimeOutboxMessage | None = None,
    domain_revision: int | None = None,
) -> LiveResearchRoundMaterializationReceiptV2:
    body = {
        "schema_version": "showra.growth.live-research-round-materialization-receipt.v2",
        "organization_id": intent.organization_id,
        "source_team_run_ref": intent.source_team_run_ref,
        "intent_ref": intent.intent_ref,
        "intent_hash": intent.intent_hash,
        "state": state,
        "reason_code": reason_code,
        "next_team_run_ref": f"team-run:{team_run.id}" if team_run else None,
        "runtime_command_ref": f"runtime-command:{command.id}" if command else None,
        "outbox_ref": f"runtime-outbox:{outbox.id}" if outbox else None,
        "domain_revision": domain_revision,
    }
    digest = canonical_sha256(body)
    return LiveResearchRoundMaterializationReceiptV2(
        **body,
        receipt_ref=f"official-round-materialization:{digest[7:39]}",
        receipt_hash=digest,
    )


def _store_materialization_receipt(
    source_run: TeamRun,
    receipt: LiveResearchRoundMaterializationReceiptV2,
) -> None:
    usage = dict(source_run.usage)
    stored = usage.get(LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2)
    payload = receipt.model_dump(mode="json")
    if stored is not None and stored != payload:
        raise LiveResearchRoundMaterializationConflict("AUTO_ROUND_MATERIALIZATION_CAS_CONFLICT")
    usage[LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2] = payload
    source_run.usage = usage
    source_run.save(update_fields=["usage", "updated_at"])


def _close_intent(
    source_run: TeamRun,
    intent: LiveResearchRoundSchedulingIntentV2,
    *,
    reason_code: str,
) -> LiveResearchRoundMaterializationReceiptV2:
    receipt = _materialization_receipt(
        intent=intent,
        state=LiveResearchRoundMaterializationStateV2.CLOSED,
        reason_code=reason_code,
    )
    _store_materialization_receipt(source_run, receipt)
    return receipt


def _close_malformed_intent(
    source_run: TeamRun,
    raw_intent: object,
) -> LiveResearchRoundMaterializationReceiptV2:
    """Consume an unreadable intent once so it cannot starve later rows."""

    raw_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.malformed-round-intent.v2",
            "raw_intent": raw_intent,
        }
    )
    body = {
        "schema_version": "showra.growth.live-research-round-materialization-receipt.v2",
        "organization_id": f"organization:{source_run.organization_id}",
        "source_team_run_ref": f"team-run:{source_run.id}",
        "intent_ref": f"invalid-round-intent:{raw_hash[7:39]}",
        "intent_hash": raw_hash,
        "state": LiveResearchRoundMaterializationStateV2.CLOSED,
        "reason_code": "AUTO_ROUND_INTENT_INVALID",
        "next_team_run_ref": None,
        "runtime_command_ref": None,
        "outbox_ref": None,
        "domain_revision": None,
    }
    digest = canonical_sha256(body)
    receipt = LiveResearchRoundMaterializationReceiptV2(
        **body,
        receipt_ref=f"official-round-materialization:{digest[7:39]}",
        receipt_hash=digest,
    )
    _store_materialization_receipt(source_run, receipt)
    AuditEvent.objects.create(
        organization_id=source_run.organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.SYSTEM,
        actor_id="live-research-round-materializer-v2",
        action="growth_team.automatic_research_round.intent_rejected",
        entity_type="TeamRun",
        entity_id=source_run.id,
        before=None,
        after={"reason_code": "AUTO_ROUND_INTENT_INVALID"},
        request_id="",
    )
    return receipt


def _schedule_outbox_after_commit(outbox_id: uuid.UUID) -> None:
    if not getattr(settings, "GROWTH_RUNTIME_AUTODISPATCH", True):
        return

    def enqueue() -> None:
        from team_runtime.tasks import dispatch_runtime_outbox_message

        dispatch_runtime_outbox_message.delay(str(outbox_id))

    transaction.on_commit(enqueue)


def _assert_source_reducer_closure_v2(
    *,
    source_run: TeamRun,
    intent: LiveResearchRoundSchedulingIntentV2,
) -> None:
    """Bind SYSTEM scheduling to the exact persisted reducer output.

    An intent is self-hashed, but its hash alone cannot prove that the source
    batch actually reduced to ``ITERATE``.  Re-project and reduce the durable
    source ledgers here, then require the source TeamRun's complete ordered
    result closure before the control plane may create a WAKE.
    """

    usage = source_run.usage
    raw_continuation_input = usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2)
    if raw_continuation_input is not None:
        # Local import avoids a module cycle: the Django port itself imports
        # this scheduler to record the intent in the finalization transaction.
        from .live_research_discovery_round_django_port import (
            LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
            LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2,
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
            canonical_live_research_discovery_round_result_refs_v2,
        )

        run_input = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
            json.dumps(raw_continuation_input, ensure_ascii=False, sort_keys=True)
        )
        batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
            json.dumps(
                usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        result = LiveResearchDiscoveryRoundResultV2.model_validate_json(
            json.dumps(
                usage[LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        planned_issuers = tuple(plan.issuer_key_ref for plan in batch.source_verifier_plans)
        raw_claims = usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
            {},
        )
        raw_terminals = usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
            {},
        )
        if (
            not isinstance(raw_claims, dict)
            or not isinstance(raw_terminals, dict)
            or set(raw_claims) != set(planned_issuers)
            or set(raw_terminals) != set(planned_issuers)
        ):
            raise ValueError("continuation verifier settlement set drifted")
        claims = tuple(
            LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
                json.dumps(
                    raw_claims[plan.issuer_key_ref],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            for plan in batch.source_verifier_plans
        )
        terminals = tuple(
            LiveResearchSourceVerifierTerminalV2.model_validate_json(
                json.dumps(
                    raw_terminals[plan.issuer_key_ref],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            for plan in batch.source_verifier_plans
        )
        if terminals != result.source_verifier_terminals:
            raise ValueError("continuation verifier settlement lineage drifted")
        assert_live_research_discovery_source_verifier_settlement_v2(
            batch=batch,
            claims=claims,
            terminals=terminals,
        )
        projected = project_live_research_batch_round_snapshot_v2(
            run_input.research_cycle_plan,
            run_input.round_plan,
            batch.batch_result,
            batch_result_ref=batch.batch_result_ref,
            previous_rounds=run_input.completed_round_snapshots,
            source_verifier_terminals=terminals,
        )
        completed = (*run_input.completed_round_snapshots, projected)
        reduced = reduce_live_research_cycle_v2(
            LiveResearchCycleProgressV2(
                cycle_plan=run_input.research_cycle_plan,
                completed_rounds=completed,
            )
        )
        directive = reduced.next_round_directive
        if reduced.action is not LiveResearchRoundActionV1.ITERATE or directive is None:
            raise ValueError("continuation source did not reduce to ITERATE")
        expected_next_id = deterministic_live_research_round_team_run_id_v2(
            research_cycle_ref=reduced.research_cycle_ref,
            round_number=directive.next_round_plan.round_number,
        )
        expected_next_input = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
            run_input.model_copy(
                update={
                    "team_run_id": f"team-run:{expected_next_id}",
                    "completed_round_snapshots": completed,
                    "round_plan": directive.next_round_plan,
                    "excluded_issuer_key_refs": directive.excluded_issuer_key_refs,
                }
            ).model_dump_json()
        )
        if (
            run_input.team_run_id != f"team-run:{source_run.id}"
            or batch.team_run_id != run_input.team_run_id
            or result.team_run_id != run_input.team_run_id
            or result.round_snapshot != projected
            or result.cycle_decision != reduced
            or reduced != intent.decision
            or intent.next_run_input != expected_next_input
            or source_run.result_refs
            != canonical_live_research_discovery_round_result_refs_v2(
                result=result,
                batch=batch,
                scheduling_intent=intent,
            )
        ):
            raise ValueError("continuation reducer closure drifted")
        return

    from .live_research_team_django_port import (
        LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2,
        LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
        LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
        LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2,
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
        LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
        LIVE_RESEARCH_RESULT_USAGE_KEY_V1,
        LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2,
        canonical_live_research_initial_cycle_result_refs_v2,
    )

    cycle = LiveResearchCyclePlanV2.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    round_plan = LiveResearchRoundPlanV2.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    terminal_ledger = usage.get(
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
        {},
    )
    claim_ledger = usage.get(
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
        {},
    )
    planned_issuers = tuple(plan.issuer_key_ref for plan in batch.source_verifier_plans)
    if (
        not isinstance(claim_ledger, dict)
        or not isinstance(terminal_ledger, dict)
        or set(claim_ledger) != set(planned_issuers)
        or set(terminal_ledger) != set(planned_issuers)
    ):
        raise ValueError("initial verifier settlement set drifted")
    claims = tuple(
        LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
            json.dumps(
                claim_ledger[plan.issuer_key_ref],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        for plan in batch.source_verifier_plans
    )
    terminals = tuple(
        LiveResearchSourceVerifierTerminalV2.model_validate_json(
            json.dumps(
                terminal_ledger[plan.issuer_key_ref],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        for plan in batch.source_verifier_plans
    )
    assert_live_research_discovery_source_verifier_settlement_v2(
        batch=batch,
        claims=claims,
        terminals=terminals,
    )
    persisted_snapshot = LiveResearchRoundSnapshotV2.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    persisted_decision = LiveResearchCycleDecisionV2.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    team_result = LiveResearchTeamRunResultV1.model_validate_json(
        json.dumps(
            usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    projected = project_live_research_batch_round_snapshot_v2(
        cycle,
        round_plan,
        batch.batch_result,
        batch_result_ref=batch.batch_result_ref,
        source_verifier_terminals=terminals,
    )
    reduced = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(
            cycle_plan=cycle,
            completed_rounds=(projected,),
        )
    )
    directive = reduced.next_round_directive
    if reduced.action is not LiveResearchRoundActionV1.ITERATE or directive is None:
        raise ValueError("initial source did not reduce to ITERATE")
    execution_rows = usage[LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1]
    if not isinstance(execution_rows, list):
        raise ValueError("initial execution ledger is invalid")
    execution_requests = tuple(
        LiveResearchOfficialSearchExecutionRequestV1.model_validate_json(
            json.dumps(row["request"], ensure_ascii=False, sort_keys=True)
        )
        for row in execution_rows
        if isinstance(row, dict) and isinstance(row.get("request"), dict)
    )
    source_items = tuple(
        TeamWorkItem.objects.filter(
            team_run=source_run,
            assigned_role="SOURCE_VERIFIER",
            work_type="LIVE_RESEARCH_SOURCE_VERIFIER",
            parent_work_item__isnull=True,
        ).order_by("id")
    )
    if len(execution_requests) != 1 or len(source_items) != 1:
        raise ValueError("initial continuation anchors are incomplete")
    source_item = source_items[0]
    expected_next_id = deterministic_live_research_round_team_run_id_v2(
        research_cycle_ref=reduced.research_cycle_ref,
        round_number=directive.next_round_plan.round_number,
    )
    expected_next_input = LiveResearchDiscoveryRoundRunInputV2(
        organization_id=f"organization:{source_run.organization_id}",
        team_id=f"company-growth-team:{source_run.team_id}",
        runtime_binding_id=f"runtime-binding:{source_run.runtime_binding_id}",
        team_run_id=f"team-run:{expected_next_id}",
        activation_epoch=source_run.runtime_binding.activation_epoch,
        binding_generation=source_run.runtime_binding.generation,
        mandate_ref=f"growth-mandate:{source_run.mandate_id}:v{source_run.mandate_version}",
        mandate_version=source_run.mandate_version,
        mandate_content_hash=mandate_content_hash(source_run.mandate),
        official_research_cycle_authority=(
            cycle.planning_request.authority.official_research_cycle_authority
        ),
        official_research_cycle_authority_hash=(
            cycle.planning_request.authority.official_research_cycle_authority_hash
        ),
        research_cycle_plan=cycle,
        completed_round_snapshots=(projected,),
        round_plan=directive.next_round_plan,
        source_team_run_ref=f"team-run:{source_run.id}",
        source_team_run_result_ref=f"live-research-team-result:{source_run.id}",
        source_team_run_result_hash=canonical_payload_hash(team_result),
        source_query_plan_artifact_ref=cycle.planning_request.lineage.query_plan_artifact_ref,
        source_query_plan_artifact_hash=cycle.planning_request.lineage.query_plan_artifact_hash,
        source_risk_review_artifact_ref=cycle.planning_request.lineage.risk_review_artifact_ref,
        source_risk_review_artifact_hash=cycle.planning_request.lineage.risk_review_artifact_hash,
        source_verifier_prompt_bundle_version=source_item.prompt_version,
        source_verifier_model_bundle_version=source_item.model_snapshot,
        source_execution_request=execution_requests[0],
        excluded_issuer_key_refs=directive.excluded_issuer_key_refs,
    )
    if (
        round_plan.round_number != 1
        or team_result.organization_id != intent.organization_id
        or team_result.team_run_id != f"team-run:{source_run.id}"
        or team_result.outcome.value != TeamRunOutcome.NOOP
        or persisted_snapshot != projected
        or persisted_decision != reduced
        or reduced != intent.decision
        or intent.next_run_input != expected_next_input
        or intent.next_run_input.source_team_run_result_ref
        != f"live-research-team-result:{source_run.id}"
        or intent.next_run_input.source_team_run_result_hash != canonical_payload_hash(team_result)
        or source_run.result_refs
        != canonical_live_research_initial_cycle_result_refs_v2(
            team_run_id=source_run.id,
            result=team_result,
            batch=batch,
            snapshot=projected,
            decision=reduced,
            terminals=terminals,
            scheduling_intent=intent,
        )
    ):
        raise ValueError("initial reducer closure drifted")


@transaction.atomic
def materialize_live_research_round_intent_v2(
    source_team_run_id: uuid.UUID | str,
) -> LiveResearchRoundMaterializationReceiptV2 | None:
    """Materialize or permanently close one intent under the control-plane lock."""

    source_stub = TeamRun.objects.only("id", "organization_id").get(pk=source_team_run_id)
    organization = Organization.objects.select_for_update().get(pk=source_stub.organization_id)
    source_run = (
        TeamRun.objects.select_for_update(of=("self",))
        .select_related("team", "runtime_binding", "mandate")
        .get(pk=source_stub.id, organization=organization)
    )
    raw_intent = source_run.usage.get(LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2)
    if raw_intent is None:
        return None
    raw_receipt = source_run.usage.get(LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2)
    if raw_receipt is not None:
        return LiveResearchRoundMaterializationReceiptV2.model_validate_json(
            json.dumps(raw_receipt, ensure_ascii=False, sort_keys=True)
        )
    try:
        intent = LiveResearchRoundSchedulingIntentV2.model_validate_json(
            json.dumps(raw_intent, ensure_ascii=False, sort_keys=True)
        )
    except (TypeError, ValidationError, ValueError):
        return _close_malformed_intent(source_run, raw_intent)
    team = source_run.team.__class__.objects.select_for_update(of=("self",)).get(
        pk=source_run.team_id,
        organization=organization,
    )
    binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
        pk=source_run.runtime_binding_id,
        organization=organization,
        team=team,
    )
    mandate = GrowthMandate.objects.select_for_update(of=("self",)).get(
        pk=source_run.mandate_id,
        organization=organization,
        company_growth_team=team,
    )
    now = timezone.now()
    close_reason = ""
    if (
        organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        close_reason = "AUTO_ROUND_ORGANIZATION_INACTIVE"
    elif (
        source_run.status != TeamRunStatus.COMPLETED
        or source_run.completed_at is None
        or source_run.outcome != TeamRunOutcome.NOOP
    ):
        close_reason = "AUTO_ROUND_SOURCE_RUN_NOT_COMPLETED"
    elif team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        close_reason = "AUTO_ROUND_TEAM_NOT_ACTIVE"
    elif (
        binding.execution_mode != ExecutionMode.LIVE
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
        or binding.simulation
        or binding.scenario_id is not None
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state
        not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
        or binding.activation_epoch != intent.activation_epoch
        or binding.generation != intent.binding_generation
        or binding.last_domain_revision != intent.source_domain_revision
    ):
        close_reason = "AUTO_ROUND_BINDING_FENCE_CLOSED"
    elif (
        mandate.status != MandateStatus.ACTIVE
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.version != intent.mandate_version
        or mandate.id != _uuid_ref(intent.mandate_ref, prefix="growth-mandate")
        or mandate_content_hash(mandate) != intent.mandate_content_hash
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        close_reason = "AUTO_ROUND_MANDATE_FENCE_CLOSED"
    elif (
        source_run.team_id != _uuid_ref(intent.team_id, prefix="company-growth-team")
        or source_run.runtime_binding_id
        != _uuid_ref(intent.runtime_binding_id, prefix="runtime-binding")
        or source_run.mandate_version != intent.mandate_version
        or intent.source_team_run_ref != f"team-run:{source_run.id}"
    ):
        close_reason = "AUTO_ROUND_SOURCE_LINEAGE_MISMATCH"
    else:
        try:
            _document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
                mandate.portfolio_scope
            )
        except ValueError:
            cycle_authority = None
        if (
            cycle_authority is None
            or cycle_authority.authority_ref != intent.official_research_cycle_authority_ref
            or cycle_authority.content_hash != intent.official_research_cycle_authority_hash
            or cycle_authority != intent.next_run_input.official_research_cycle_authority
        ):
            close_reason = "AUTO_ROUND_CYCLE_AUTHORITY_CLOSED"
    if close_reason:
        return _close_intent(source_run, intent, reason_code=close_reason)
    try:
        _assert_source_reducer_closure_v2(
            source_run=source_run,
            intent=intent,
        )
    except (KeyError, TypeError, ValidationError, ValueError):
        return _close_intent(
            source_run,
            intent,
            reason_code="AUTO_ROUND_SOURCE_DECISION_LEDGER_INVALID",
        )

    next_input = intent.next_run_input
    next_run_id = _uuid_ref(next_input.team_run_id, prefix="team-run")
    expected_run_id = deterministic_live_research_round_team_run_id_v2(
        research_cycle_ref=intent.research_cycle_ref,
        round_number=next_input.round_plan.round_number,
    )
    if next_run_id != expected_run_id:
        return _close_intent(
            source_run,
            intent,
            reason_code="AUTO_ROUND_TEAM_RUN_ID_INVALID",
        )

    # A user WAKE and an automatic intent serialize on the same binding.  The
    # exact domain revision check above makes whichever transaction commits
    # first authoritative; the manual path also rejects a pending intent.
    if has_unsettled_live_research_wake_command_v2(binding_id=binding.id):
        return _close_intent(
            source_run,
            intent,
            reason_code="AUTO_ROUND_CONFLICTING_WAKE_EXISTS",
        )
    if (
        TeamRun.objects.filter(
            runtime_binding=binding,
            status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
        )
        .exclude(pk=next_run_id)
        .exists()
    ):
        return _close_intent(
            source_run,
            intent,
            reason_code="AUTO_ROUND_BACKPRESSURE",
        )

    child_workflow_id = live_research_discovery_round_child_workflow_id_v2(
        team_id=str(team.id),
        activation_epoch=binding.activation_epoch,
        team_run_id=str(next_run_id),
    )
    next_run = TeamRun.objects.select_for_update(of=("self",)).filter(id=next_run_id).first()
    if next_run is None:
        next_run = TeamRun(
            id=next_run_id,
            organization=organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team=team,
            runtime_binding=binding,
            trigger_type=TeamRunTriggerType.SCHEDULED,
            mandate=mandate,
            mandate_version=mandate.version,
            input_cursor=next_input.round_plan.window_template.cursor.cursor_ref,
            limits=next_input.limits.model_dump(mode="json"),
            status=TeamRunStatus.QUEUED,
            outcome="",
            child_workflow_id=child_workflow_id,
            usage={
                "schema": "showra.growth.live-research-discovery-round-ledger.v2",
                LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2: (
                    next_input.model_dump(mode="json")
                ),
                "source_round_scheduling_intent_ref": intent.intent_ref,
                "source_round_scheduling_intent_hash": intent.intent_hash,
            },
            result_refs=[],
            deadline_at=now + timedelta(seconds=next_input.limits.deadline_seconds),
        )
        next_run.full_clean()
        next_run.save(force_insert=True)
    else:
        # TeamRun + command + outbox + source receipt are one transaction.
        # Therefore an existing deterministic ID without the source receipt
        # cannot be a legitimate partial commit.  Never attach a WAKE to it,
        # even if a subset of mutable-looking fields happens to match.
        return _close_intent(
            source_run,
            intent,
            reason_code="AUTO_ROUND_TEAM_RUN_PREEXISTS",
        )

    command_key = f"system:auto-research-round:{intent.intent_hash[7:]}"[:255]
    request_hash = canonical_request_hash(
        operation="company_growth_team.automatic_research_round.v2",
        payload={
            "intent_ref": intent.intent_ref,
            "intent_hash": intent.intent_hash,
            "team_run_id": str(next_run.id),
            "round_number": next_input.round_plan.round_number,
        },
    )
    binding.last_domain_revision += 1
    binding.save(update_fields=["last_domain_revision", "updated_at"])
    command = RuntimeCommand(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        team_run=next_run,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key=command_key,
        request_hash=request_hash,
        payload={
            "runtime_lane": LIVE_RESEARCH_DISCOVERY_ROUND_RUNTIME_LANE_V2,
            "live_research_child_lane": LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2,
            "wake_ref": f"automatic-round:{intent.intent_hash[7:39]}",
            "live_research_discovery_round_run_input": next_input.model_dump(mode="json"),
        },
        target_generation=binding.generation,
        expected_state="WAKE_ACCEPTED",
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=binding.last_domain_revision,
        actor_type=CommandActorType.SYSTEM,
        actor_id="live-research-round-materializer-v2",
    )
    command.full_clean()
    command.save()
    outbox_payload = {
        "command_id": str(command.id),
        "command_type": RuntimeCommandType.WAKE,
    }
    outbox = RuntimeOutboxMessage(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        command=command,
        destination=OutboxDestination.TEMPORAL,
        temporal_namespace=binding.temporal_namespace,
        workflow_id=binding.workflow_id,
        message_type=RuntimeCommandType.WAKE,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{command.id}",
        payload_hash=canonical_request_hash(
            operation="runtime_command_outbox.v1",
            payload=outbox_payload,
        ),
        idempotency_key=f"runtime-command-delivery:{command.id}",
        status=OutboxStatus.PENDING,
    )
    outbox.full_clean()
    outbox.save()
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        logical_operation_id=f"runtime-command:{command.id}",
        action_version=1,
        idempotency_key=command_key,
        operation_type=RuntimeCommandType.WAKE,
        target_entity_type="RuntimeCommand",
        target_entity_id=command.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"runtime-command:{command.id}",
        completed_at=now,
    )
    event = TeamEvent(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        source_system="GROWTH_CONTROL_PLANE",
        source_event_id=f"runtime-command:{command.id}",
        event_type="TEAM_WAKE",
        subject_type="CompanyGrowthTeam",
        subject_id=team.id,
        payload_ref=f"runtime-command:{command.id}",
        target_runtime_binding=binding,
        target_generation=binding.generation,
        causation_id=command.id,
        occurred_at=now,
        status=TeamEventStatus.ACCEPTED,
    )
    event.full_clean()
    event.save()
    next_run.trigger_event = event
    next_run.save(update_fields=["trigger_event", "updated_at"])
    team.last_team_run = next_run
    team.version += 1
    team.save(update_fields=["last_team_run", "version", "updated_at"])
    AuditEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.SYSTEM,
        actor_id="live-research-round-materializer-v2",
        action="growth_team.command.automatic_research_round",
        entity_type="RuntimeCommand",
        entity_id=command.id,
        before=None,
        after={
            "intent_ref": intent.intent_ref,
            "source_team_run_ref": intent.source_team_run_ref,
            "next_team_run_ref": f"team-run:{next_run.id}",
            "round_number": next_input.round_plan.round_number,
            "domain_revision": binding.last_domain_revision,
        },
        request_id="",
    )
    receipt = _materialization_receipt(
        intent=intent,
        state=LiveResearchRoundMaterializationStateV2.MATERIALIZED,
        reason_code="AUTO_ROUND_MATERIALIZED",
        team_run=next_run,
        command=command,
        outbox=outbox,
        domain_revision=binding.last_domain_revision,
    )
    _store_materialization_receipt(source_run, receipt)
    _schedule_outbox_after_commit(outbox.id)
    return receipt


def has_pending_live_research_round_intent_v2(*, binding_id: uuid.UUID) -> bool:
    """Called under the binding lock by manual WAKE to serialize the race."""

    for usage in TeamRun.objects.filter(
        runtime_binding_id=binding_id,
        status=TeamRunStatus.COMPLETED,
    ).values_list("usage", flat=True):
        if not isinstance(usage, dict):
            continue
        if (
            LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2 in usage
            and LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2 not in usage
        ):
            return True
    return False


def has_unsettled_live_research_wake_command_v2(*, binding_id: uuid.UUID) -> bool:
    """Return true while a WAKE's exact TeamRun is absent or non-terminal."""

    observed_state = (
        TeamRuntimeBinding.objects.filter(id=binding_id)
        .values_list("observed_state", flat=True)
        .first()
    )
    terminal_statuses = {
        TeamRunStatus.COMPLETED,
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }
    commands = RuntimeCommand.objects.filter(
        runtime_binding_id=binding_id,
        command_type=RuntimeCommandType.WAKE,
    ).exclude(status=RuntimeCommandStatus.FAILED)
    for command in commands.only("payload", "status"):
        payload = command.payload if isinstance(command.payload, dict) else {}
        raw_input = payload.get("live_research_discovery_round_run_input")
        if not isinstance(raw_input, dict):
            raw_input = payload.get("live_research_run_input")
        team_run_ref = raw_input.get("team_run_id") if isinstance(raw_input, dict) else None
        if not isinstance(team_run_ref, str):
            return True
        try:
            run_id = _uuid_ref(team_run_ref, prefix="team-run")
        except LiveResearchRoundMaterializationConflict:
            return True
        status = (
            TeamRun.objects.filter(
                id=run_id,
                runtime_binding_id=binding_id,
            )
            .values_list("status", flat=True)
            .first()
        )
        # A full-team recovery WAKE can fail in the ProductTruth child before
        # its integrated TeamRun row exists.  Once the durable root has
        # acknowledged that command and projected DEGRADED, the missing row is
        # a settled failed attempt, not permanent backpressure.  RUNNING and
        # unacknowledged commands remain blocked, while continuation WAKEs
        # always materialize their TeamRun before the command is created.
        if (
            status is None
            and command.status == RuntimeCommandStatus.APPLIED
            and observed_state == RuntimeObservedState.DEGRADED
        ):
            continue
        if status not in terminal_statuses:
            return True
    return False


def reconcile_pending_live_research_round_intents_v2(*, batch_size: int = 100) -> int:
    """Recover committed intents even if the finalizer or Celery process died."""

    candidate_ids = list(
        TeamRun.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            status=TeamRunStatus.COMPLETED,
            usage__has_key=LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
        )
        .exclude(usage__has_key=LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2)
        .order_by("completed_at", "id")
        .values_list("id", flat=True)[:batch_size]
    )
    for run_id in candidate_ids:
        try:
            materialize_live_research_round_intent_v2(run_id)
        except Exception:  # transient DB/runtime failures remain retryable next tick
            continue
    return len(candidate_ids)


__all__ = [
    "LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2",
    "LIVE_RESEARCH_DISCOVERY_ROUND_RUNTIME_LANE_V2",
    "LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2",
    "LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2",
    "LiveResearchRoundMaterializationReceiptV2",
    "LiveResearchRoundMaterializationStateV2",
    "LiveResearchRoundSchedulingIntentV2",
    "build_live_research_round_scheduling_intent_v2",
    "deterministic_live_research_round_team_run_id_v2",
    "has_pending_live_research_round_intent_v2",
    "has_unsettled_live_research_wake_command_v2",
    "materialize_live_research_round_intent_v2",
    "reconcile_pending_live_research_round_intents_v2",
    "record_live_research_round_scheduling_intent_v2",
]
