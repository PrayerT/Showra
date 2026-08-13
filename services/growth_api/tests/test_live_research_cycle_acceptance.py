from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO
from uuid import UUID

import pytest
from django.utils import timezone

from growth_runtime import live_research_cycle_acceptance as audit
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_discovery_round_contracts import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
)
from growth_runtime.live_research_round_planning import (
    build_live_research_source_verifier_terminal_v2,
)
from growth_runtime.live_research_round_scheduler import (
    materialize_live_research_round_intent_v2,
)
from growth_runtime.management.commands import audit_live_research_cycle as command
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
)
from growth_runtime.source_verifier_django_port import (
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
)
from providers.contracts import canonical_sha256
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeOutboxMessage,
    TeamRun,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode
from tests.test_live_research_round_scheduler import _create_graph

ORGANIZATION_ID = UUID("c9a45e22-2ab0-4e34-9e14-687a225c5132")
BINDING_ID = UUID("95be6e5e-571c-40ec-a4c5-754b157fc00b")
CYCLE_REF = "official-research-cycle:" + "a" * 32


def _round(
    number: int,
    *,
    issuer: str,
    action: str,
    date_from: date,
    date_to: date,
    proposal_roles: bool = False,
    model_requests: int = 1,
) -> audit.LiveResearchCycleRoundAuditRecordV2:
    role_counts = tuple((role, 1) for role in audit._PROPOSAL_AGENT_ROLES) if proposal_roles else ()
    return audit.LiveResearchCycleRoundAuditRecordV2(
        team_run_id=f"00000000-0000-0000-0000-00000000000{number}",
        status="COMPLETED",
        outcome="NOOP",
        round_number=number,
        date_from=date_from,
        date_to=date_to,
        observed_issuer_key_refs=(issuer,),
        net_new_issuer_key_refs=(issuer,),
        duplicate_issuer_key_refs=(),
        issuer_terminal_issuer_key_refs=(issuer,),
        evidence_complete_issuer_key_refs=(issuer,),
        source_verifier_terminal_issuer_key_refs=(issuer,),
        source_verifier_model_requests_by_issuer=((issuer, model_requests),),
        proposal_role_counts=role_counts,
        search_call_count=1,
        document_count=10,
        issuer_verification_count=5,
        official_pdf_fetch_count=5,
        source_verifier_model_request_count=model_requests,
        qualification_grant_count=0,
        journey_write_count=0,
        page_write_count=0,
        channel_write_count=0,
        provider_send_count=0,
        customer_side_effect_count=0,
        external_side_effect_count=0,
        decision_action=action,
        typed_lineage_exact=True,
    )


def _transition(
    source: audit.LiveResearchCycleRoundAuditRecordV2,
    target: audit.LiveResearchCycleRoundAuditRecordV2,
    *,
    actor_type: str = "SYSTEM",
) -> audit.LiveResearchCycleTransitionAuditRecordV2:
    return audit.LiveResearchCycleTransitionAuditRecordV2(
        source_round_number=source.round_number,
        next_round_number=target.round_number,
        source_team_run_id=source.team_run_id,
        next_team_run_id=target.team_run_id,
        actor_type=actor_type,
        command_type="WAKE",
        command_team_run_id=target.team_run_id,
        command_domain_revision=target.round_number,
        outbox_command_id=f"00000000-0000-0000-0000-00000000010{target.round_number}",
        outbox_destination="TEMPORAL",
        outbox_message_type="WAKE",
        materialization_state="MATERIALIZED",
        materialization_domain_revision=target.round_number,
        lineage_exact=True,
    )


def _three_rounds():
    rounds = (
        _round(
            1,
            issuer="cninfo-unverified-issuer:" + "1" * 32,
            action="ITERATE",
            date_from=date(2025, 9, 1),
            date_to=date(2026, 8, 10),
            proposal_roles=True,
        ),
        _round(
            2,
            issuer="cninfo-unverified-issuer:" + "2" * 32,
            action="ITERATE",
            date_from=date(2024, 9, 1),
            date_to=date(2025, 8, 31),
        ),
        _round(
            3,
            issuer="cninfo-unverified-issuer:" + "3" * 32,
            action="STOP",
            date_from=date(2023, 8, 11),
            date_to=date(2024, 8, 31),
        ),
    )
    transitions = (_transition(rounds[0], rounds[1]), _transition(rounds[1], rounds[2]))
    return rounds, transitions


def _verifier_audit_fixture(slug: str, *, succeeded: bool):
    graph = _create_graph(slug)
    team_run = TeamRun.objects.get(pk=graph.source_run.id)
    source_parent = TeamWorkItem.objects.get(
        team_run=team_run,
        assigned_role=AgentRole.SOURCE_VERIFIER,
        parent_work_item__isnull=True,
    )
    candidate_id = uuid.uuid4()
    candidate_ref = f"search-candidate-observation:{candidate_id}"
    issuer_digest = hashlib.sha256(slug.encode()).hexdigest()[:32]
    issuer_ref = f"cninfo-unverified-issuer:{issuer_digest}"
    source_work_item_id = uuid.uuid4()
    run_input = SourceVerifierRunInputV3(
        organization_id=f"organization:{graph.organization.id}",
        team_id=f"company-growth-team:{graph.team.id}",
        runtime_binding_id=f"runtime-binding:{graph.binding.id}",
        team_run_id=f"team-run:{team_run.id}",
        activation_epoch=graph.binding.activation_epoch,
        binding_generation=graph.binding.generation,
        mandate_ref=graph.next_input.mandate_ref,
        mandate_version=graph.next_input.mandate_version,
        mandate_content_hash=graph.next_input.mandate_content_hash,
        study_ref=f"official-initial-batch-verification:{issuer_digest}",
        candidate_observation_ref=candidate_ref,
        search_run_ref=f"search-run:{uuid.uuid4()}",
        account_researcher_work_item_ref=f"team-work-item:{uuid.uuid4()}",
        source_verifier_work_item_ref=f"team-work-item:{source_work_item_id}",
        evidence_index_ref=f"source-verifier-evidence-index:{uuid.uuid4()}",
        evidence_index_hash=hashlib.sha256(f"{slug}:evidence".encode()).hexdigest(),
        source_policy_set_ref="source-policy-set:official-public-documents-v1",
        source_policy_set_hash=hashlib.sha256(f"{slug}:policy".encode()).hexdigest(),
        prompt_bundle_version=source_parent.prompt_version,
        model_bundle_version=source_parent.model_snapshot,
    )
    run_input_hash = canonical_payload_hash(run_input)
    issuer_result_hash = f"sha256:{hashlib.sha256(f'{slug}:issuer'.encode()).hexdigest()}"
    plan_body = {
        "schema_version": "showra.growth.live-research-round-source-verifier-plan.v2",
        "issuer_key_ref": issuer_ref,
        "issuer_terminal_result_ref": f"official-issuer-terminal:{issuer_result_hash[7:39]}",
        "issuer_terminal_result_hash": issuer_result_hash,
        "evidence_index_ref": run_input.evidence_index_ref,
        "evidence_index_hash": run_input.evidence_index_hash,
        "run_input": run_input,
        "run_input_ref": f"source-verifier-run-input:{run_input_hash[:32]}",
        "run_input_hash": run_input_hash,
    }
    plan_hash = canonical_sha256(plan_body)
    plan = LiveResearchDiscoveryRoundSourceVerifierPlanV2(
        **plan_body,
        plan_ref=f"round-source-verifier-plan:{plan_hash[7:39]}",
        plan_hash=plan_hash,
    )
    initial_batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            team_run.usage[audit.LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    batch_body = initial_batch.model_dump(
        mode="json",
        exclude={"receipt_ref", "receipt_hash"},
    )
    batch_body["source_verifier_plans"] = [plan.model_dump(mode="json")]
    batch_hash = canonical_sha256(batch_body)
    batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            {
                **batch_body,
                "receipt_ref": f"discovery-round-batch-receipt:{batch_hash[7:39]}",
                "receipt_hash": batch_hash,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    admission = SourceVerifierRunAdmissionV3(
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
    usage = dict(team_run.usage)
    usage[audit.LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2] = batch.model_dump(mode="json")
    usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2] = {
        candidate_ref: {
            "input_hash": run_input_hash,
            "run_input": run_input.model_dump(mode="json"),
            "admission": admission.model_dump(mode="json"),
        }
    }
    artifact = None
    application = None
    if succeeded:
        work_item = TeamWorkItem.objects.create(
            id=source_work_item_id,
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=team_run,
            parent_work_item=source_parent,
            assigned_role=AgentRole.SOURCE_VERIFIER,
            work_type="LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER",
            subject_type="GROWTH_MANDATE",
            subject_id=graph.mandate.id,
            input_refs=[issuer_ref, run_input.evidence_index_ref],
            required_artifact_schema={"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3},
            idempotency_key=f"acceptance-verifier:{slug}",
            priority=61,
            status=TeamWorkItemStatus.SUCCEEDED,
            attempt_count=1,
            max_attempts=1,
            not_before=timezone.now() - timedelta(minutes=1),
            deadline_at=team_run.deadline_at,
            agent_definition_version="source-verifier-live-v3",
            prompt_version=run_input.prompt_bundle_version,
            model_snapshot=run_input.model_bundle_version,
            toolset_version="verified-evidence-no-tools-v3",
            output_artifact_ids=[],
        )
        payload = SourceVerificationArtifactV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=run_input.evidence_index_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            source_fetch_attempt_refs=(),
            evidence_snapshot_refs=(),
            evidence_content_hashes=(),
            predicate_proposals=tuple(
                SourceVerifierPredicateProposalV3(
                    predicate=predicate,
                    status=SourceVerifierProposalStatusV3.UNKNOWN,
                    reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
                )
                for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
            ),
            reason_codes=(
                "SOURCE_VERIFIER_PROPOSAL_ONLY",
                "DETERMINISTIC_APPLICATION_REQUIRED",
            ),
        )
        artifact_hash = canonical_payload_hash(payload)
        artifact = AgentArtifact.objects.create(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=team_run,
            work_item=work_item,
            producer_role=AgentRole.SOURCE_VERIFIER,
            artifact_type="SOURCE_VERIFICATION",
            schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
            structured_payload=payload.model_dump(mode="json"),
            source_refs=[
                run_input.search_run_ref,
                run_input.candidate_observation_ref,
                run_input.account_researcher_work_item_ref,
                run_input.source_verifier_work_item_ref,
                run_input.evidence_index_ref,
            ],
            evidence_refs=[],
            epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
            model_snapshot=run_input.model_bundle_version,
            prompt_version=run_input.prompt_bundle_version,
            toolset_version=work_item.toolset_version,
            policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            status=AgentArtifactStatus.ACCEPTED,
            reason_codes=list(payload.reason_codes),
            content_hash=artifact_hash,
        )
        application = ArtifactApplication.objects.create(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            artifact=artifact,
            application_type=SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
            target_entity_type=SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
            target_entity_id=candidate_id,
            target_version=1,
            application_service_version=SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
            policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
        )
        work_item.output_artifact_ids = [str(artifact.id)]
        work_item.save(update_fields=["output_artifact_ids", "updated_at"])
        artifact_receipt = SourceVerificationArtifactRefV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=f"agent-artifact:{artifact.id}",
            content_hash=artifact_hash,
        )
        application_receipt = SourceVerifierApplicationReceiptV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=artifact_receipt.artifact_ref,
            artifact_content_hash=artifact_hash,
            application_ref=f"artifact-application:{application.id}",
            status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
            proposal_application_recorded=True,
            reason_codes=("FETCH_VERIFIED_PROPOSAL_RECORDED",),
        )
        artifact_key_hash = hashlib.sha256(
            f"{run_input.team_run_id}:{artifact_hash}".encode()
        ).hexdigest()[:32]
        artifact_write = SourceVerificationArtifactWriteV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            structured_output=payload,
            content_hash=artifact_hash,
            idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
        )
        application_key_hash = hashlib.sha256(
            (f"{run_input.team_run_id}:{artifact_receipt.artifact_ref}:{artifact_hash}").encode()
        ).hexdigest()[:32]
        application_request = SourceVerifierApplicationRequestV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=artifact_receipt.artifact_ref,
            artifact_content_hash=artifact_hash,
            idempotency_key=f"source-verifier-application:{application_key_hash}",
        )
        usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2] = {
            artifact_write.idempotency_key: {
                "request_hash": canonical_payload_hash(artifact_write),
                "receipt": artifact_receipt.model_dump(mode="json"),
            }
        }
        usage[DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2] = {
            application_request.idempotency_key: {
                "request_hash": canonical_payload_hash(application_request),
                "receipt": application_receipt.model_dump(mode="json"),
            }
        }
        terminal = build_live_research_source_verifier_terminal_v2(
            issuer_key_ref=issuer_ref,
            run_input_ref=plan.run_input_ref,
            run_input_hash=plan.run_input_hash,
            evidence_index_ref=plan.evidence_index_ref,
            evidence_index_hash=plan.evidence_index_hash,
            source_verifier_result_ref=f"source-verifier-result:{issuer_digest}",
            source_verifier_result_hash=hashlib.sha256(f"{slug}:result".encode()).hexdigest(),
            state="SUCCEEDED",
            model_request_count=1,
            artifact_ref=artifact_receipt.artifact_ref,
            artifact_hash=artifact_hash,
            application_ref=application_receipt.application_ref,
            application_hash=canonical_payload_hash(application_receipt),
            application_status="PROPOSAL_RECORDED",
        )
    else:
        terminal = build_live_research_source_verifier_terminal_v2(
            issuer_key_ref=issuer_ref,
            run_input_ref=plan.run_input_ref,
            run_input_hash=plan.run_input_hash,
            evidence_index_ref=plan.evidence_index_ref,
            evidence_index_hash=plan.evidence_index_hash,
            source_verifier_result_ref=f"source-verifier-failure:{issuer_digest}",
            source_verifier_result_hash=hashlib.sha256(f"{slug}:unknown".encode()).hexdigest(),
            state="UNKNOWN",
            model_request_count=1,
            failure_code="SOURCE_VERIFIER_CHILD_OUTCOME_UNKNOWN",
        )
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])
    persisted_snapshot = audit._from_persisted_json(
        audit.LiveResearchRoundSnapshotV2,
        usage[audit.LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2],
    )
    snapshot = persisted_snapshot.model_copy(update={"source_verifier_terminals": (terminal,)})
    return graph, team_run, snapshot, run_input, artifact, application


def test_three_round_cycle_accepts_exact_bounded_zero_effect_lineage() -> None:
    rounds, transitions = _three_rounds()

    report = audit.evaluate_live_research_cycle_records_v2(
        research_cycle_ref=CYCLE_REF,
        rounds=rounds,
        transitions=transitions,
        business_write_counts={"qualification": 0, "journey": 0, "send": 0},
        cycle_plan_exact=True,
    )

    assert report["accepted"] is True
    assert report["round_numbers"] == [1, 2, 3]
    assert report["totals"] == {
        "search_calls": 3,
        "documents": 30,
        "issuer_verifications": 15,
        "official_pdf_fetches": 15,
        "source_verifier_model_requests": 3,
    }
    assert all(report["checks"].values())


def test_raw_provider_duplicate_is_accepted_only_when_excluded_from_fetch_and_sv() -> None:
    rounds, transitions = _three_rounds()
    first_issuer = rounds[0].observed_issuer_key_refs[0]
    rounds = (
        rounds[0],
        replace(
            rounds[1],
            observed_issuer_key_refs=(
                first_issuer,
                *rounds[1].observed_issuer_key_refs,
            ),
            duplicate_issuer_key_refs=(first_issuer,),
        ),
        rounds[2],
    )
    transitions = (_transition(rounds[0], rounds[1]), _transition(rounds[1], rounds[2]))

    report = audit.evaluate_live_research_cycle_records_v2(
        research_cycle_ref=CYCLE_REF,
        rounds=rounds,
        transitions=transitions,
        business_write_counts={"qualification": 0},
        cycle_plan_exact=True,
    )

    assert report["accepted"] is True


@pytest.mark.parametrize(
    ("mutation", "failure"),
    [
        ("duplicate_issuer", "CROSS_ROUND_ISSUER_DEDUP_INVALID"),
        ("overlapping_window", "ROUND_WINDOWS_OVERLAP_OR_ORDER_INVALID"),
        ("proposal_reexecution", "PROPOSAL_AGENT_REEXECUTION_INVALID"),
        ("two_models_one_candidate", "SOURCE_VERIFIER_TERMINAL_COVERAGE_INVALID"),
        ("user_wake", "SYSTEM_WAKE_OUTBOX_LINEAGE_INVALID"),
        ("unfinished_final_decision", "FINAL_CYCLE_DECISION_INVALID"),
    ],
)
def test_cycle_audit_rejects_cross_round_and_authority_drift(
    mutation: str,
    failure: str,
) -> None:
    rounds, transitions = _three_rounds()
    values = list(rounds)
    links = list(transitions)
    if mutation == "duplicate_issuer":
        values[1] = replace(
            values[1],
            observed_issuer_key_refs=values[0].observed_issuer_key_refs,
        )
    elif mutation == "overlapping_window":
        values[1] = replace(values[1], date_to=values[0].date_from)
    elif mutation == "proposal_reexecution":
        values[1] = replace(
            values[1],
            proposal_role_counts=((audit._PROPOSAL_AGENT_ROLES[0], 1),),
        )
    elif mutation == "two_models_one_candidate":
        values[1] = replace(
            values[1],
            source_verifier_model_requests_by_issuer=(
                (values[1].source_verifier_terminal_issuer_key_refs[0], 2),
            ),
            source_verifier_model_request_count=2,
        )
    elif mutation == "user_wake":
        links[0] = _transition(values[0], values[1], actor_type="USER")
    else:
        values[-1] = replace(values[-1], decision_action="ITERATE")

    report = audit.evaluate_live_research_cycle_records_v2(
        research_cycle_ref=CYCLE_REF,
        rounds=tuple(values),
        transitions=tuple(links),
        business_write_counts={"qualification": 0},
        cycle_plan_exact=True,
    )

    assert report["accepted"] is False
    assert failure in report["failures"]


def test_cycle_audit_rejects_business_write_even_when_usage_counters_are_zero() -> None:
    rounds, transitions = _three_rounds()

    report = audit.evaluate_live_research_cycle_records_v2(
        research_cycle_ref=CYCLE_REF,
        rounds=rounds,
        transitions=transitions,
        business_write_counts={"qualification": 1},
        cycle_plan_exact=True,
    )

    assert report["accepted"] is False
    assert "FORBIDDEN_BUSINESS_OR_CUSTOMER_WRITE_PRESENT" in report["failures"]


def test_database_snapshot_sets_postgres_transaction_read_only(monkeypatch) -> None:
    executed: list[str] = []

    @contextmanager
    def atomic():
        yield

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql: str) -> None:
            executed.append(sql)

    class Connection:
        vendor = "postgresql"

        @staticmethod
        def cursor():
            return Cursor()

    class Transaction:
        pass

    Transaction.atomic = staticmethod(atomic)

    monkeypatch.setattr(audit, "connection", Connection())
    monkeypatch.setattr(audit, "transaction", Transaction())

    with audit._read_only_database_snapshot():
        pass

    assert executed == ["SET TRANSACTION READ ONLY"]


def test_missing_settlement_ledgers_are_only_valid_for_zero_plans() -> None:
    assert audit._settlement_ledger_or_empty(None, plan_keys=()) == {}
    persisted: dict[str, object] = {}
    assert (
        audit._settlement_ledger_or_empty(
            persisted,
            plan_keys=("cninfo-unverified-issuer:" + "1" * 32,),
        )
        is persisted
    )

    with pytest.raises(ValueError, match="settlement ledger is missing"):
        audit._settlement_ledger_or_empty(
            None,
            plan_keys=("cninfo-unverified-issuer:" + "1" * 32,),
        )


@pytest.mark.django_db
def test_source_verifier_audit_requires_admission_for_unknown_model_outcome() -> None:
    graph, team_run, snapshot, run_input, _artifact, _application = _verifier_audit_fixture(
        "cycle-acceptance-unknown-admission", succeeded=False
    )
    assert audit._source_verifier_rows_are_exact(
        organization_id=graph.organization.id,
        team_run_id=team_run.id,
        snapshot=snapshot,
    )

    usage = dict(team_run.usage)
    usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2] = {}
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])

    assert not audit._source_verifier_rows_are_exact(
        organization_id=graph.organization.id,
        team_run_id=team_run.id,
        snapshot=snapshot,
    )
    assert (
        run_input.candidate_observation_ref
        not in team_run.usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2]
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "tamper",
    [
        "artifact-mode",
        "artifact-epistemic",
        "application-mode",
        "artifact-receipt-scope",
        "application-receipt-ref",
    ],
)
def test_source_verifier_audit_rejects_live_row_and_receipt_drift(tamper: str) -> None:
    graph, team_run, snapshot, _run_input, artifact, application = _verifier_audit_fixture(
        f"cycle-acceptance-{tamper}", succeeded=True
    )
    assert artifact is not None
    assert application is not None
    assert audit._source_verifier_rows_are_exact(
        organization_id=graph.organization.id,
        team_run_id=team_run.id,
        snapshot=snapshot,
    )

    if tamper == "artifact-mode":
        AgentArtifact.objects.filter(pk=artifact.id).update(execution_mode=ExecutionMode.DRY_RUN)
    elif tamper == "artifact-epistemic":
        AgentArtifact.objects.filter(pk=artifact.id).update(
            epistemic_classification=EpistemicClassification.HYPOTHESIS
        )
    elif tamper == "application-mode":
        ArtifactApplication.objects.filter(pk=application.id).update(
            execution_mode=ExecutionMode.DRY_RUN
        )
    else:
        usage = dict(team_run.usage)
        ledger_key = (
            DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2
            if tamper == "artifact-receipt-scope"
            else DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2
        )
        ledger = dict(usage[ledger_key])
        entry_key, entry = next(iter(ledger.items()))
        entry = dict(entry)
        receipt = dict(entry["receipt"])
        if tamper == "artifact-receipt-scope":
            receipt["candidate_observation_ref"] = f"search-candidate-observation:{uuid.uuid4()}"
        else:
            receipt["application_ref"] = f"artifact-application:{uuid.uuid4()}"
        entry["receipt"] = receipt
        ledger[entry_key] = entry
        usage[ledger_key] = ledger
        team_run.usage = usage
        team_run.save(update_fields=["usage", "updated_at"])

    assert not audit._source_verifier_rows_are_exact(
        organization_id=graph.organization.id,
        team_run_id=team_run.id,
        snapshot=snapshot,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "tamper",
    ["none", "command-payload", "command-status", "outbox-status"],
)
def test_transition_audit_requires_exact_applied_and_delivered_system_wake(
    settings,
    tamper: str,
) -> None:
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    graph = _create_graph(f"cycle-acceptance-transition-{tamper}")
    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert receipt is not None
    source_run = TeamRun.objects.get(pk=graph.source_run.id)
    next_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    command_row = RuntimeCommand.objects.get(team_run=next_run)
    outbox = RuntimeOutboxMessage.objects.get(command=command_row)
    command_row.status = RuntimeCommandStatus.APPLIED
    outbox.status = OutboxStatus.DELIVERED
    outbox.delivered_at = timezone.now()
    if tamper == "command-payload":
        command_row.payload = {**command_row.payload, "wake_ref": "automatic-round:drifted"}
    elif tamper == "command-status":
        command_row.status = RuntimeCommandStatus.OUTBOXED
    elif tamper == "outbox-status":
        outbox.status = OutboxStatus.PENDING
        outbox.delivered_at = None
    command_row.save(update_fields=["payload", "status", "updated_at"])
    outbox.save(update_fields=["status", "delivered_at", "updated_at"])
    first = replace(
        _round(
            1,
            issuer="cninfo-unverified-issuer:" + "1" * 32,
            action="ITERATE",
            date_from=date(2025, 9, 1),
            date_to=date(2026, 8, 10),
            proposal_roles=True,
        ),
        team_run_id=str(source_run.id),
    )
    second = replace(
        _round(
            2,
            issuer="cninfo-unverified-issuer:" + "2" * 32,
            action="STOP",
            date_from=date(2024, 9, 1),
            date_to=date(2025, 8, 31),
        ),
        team_run_id=str(next_run.id),
    )
    snapshot = audit._from_persisted_json(
        audit.LiveResearchRoundSnapshotV2,
        source_run.usage[audit.LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2],
    )

    transitions, failures = audit._collect_transitions(
        organization_id=graph.organization.id,
        binding_id=graph.binding.id,
        rounds=(first, second),
        usage_by_round={1: (source_run.usage, snapshot)},
    )

    assert failures == []
    assert len(transitions) == 1
    assert transitions[0].lineage_exact is (tamper == "none")


def test_orchestrator_is_reissuable_and_temporal_is_opt_in(monkeypatch) -> None:
    database = {
        "accepted": True,
        "research_cycle_ref": CYCLE_REF,
        "team_run_ids": ["00000000-0000-0000-0000-000000000001"],
    }
    monkeypatch.setattr(
        audit,
        "collect_live_research_cycle_database_audit_v2",
        lambda **_kwargs: database,
    )

    async def forbidden(_report):
        raise AssertionError("Temporal query must be opt-in")

    monkeypatch.setattr(
        audit,
        "collect_live_research_cycle_temporal_audit_v2",
        forbidden,
    )

    first = audit.run_live_research_cycle_acceptance_audit_v2(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
    )
    replayed = audit.run_live_research_cycle_acceptance_audit_v2(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
    )

    assert first == replayed
    assert first["accepted"] is True
    assert first["commands_dispatched"] == 0
    assert first["provider_calls"] == 0
    assert first["model_requests"] == 0
    assert first["temporal"]["state"] == "NOT_QUERIED"


def test_temporal_query_failure_is_redacted(monkeypatch) -> None:
    monkeypatch.setattr(
        audit,
        "collect_live_research_cycle_database_audit_v2",
        lambda **_kwargs: {"accepted": True, "research_cycle_ref": CYCLE_REF},
    )

    async def unavailable(_report):
        raise RuntimeError("secret endpoint details")

    monkeypatch.setattr(
        audit,
        "collect_live_research_cycle_temporal_audit_v2",
        unavailable,
    )

    report = audit.run_live_research_cycle_acceptance_audit_v2(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
        query_temporal=True,
    )

    assert report["accepted"] is False
    assert report["temporal"]["failures"] == ["TEMPORAL_READ_ONLY_QUERY_FAILED"]
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize(
    ("status", "pause_requested", "last_revision", "accepted"),
    [
        ("WAITING", False, 7, True),
        ("PAUSED", False, 7, False),
        ("WAITING", True, 7, False),
        ("WAITING", False, 6, False),
    ],
)
def test_temporal_cycle_idle_requires_waiting_and_exact_revision(
    monkeypatch,
    status: str,
    pause_requested: bool,
    last_revision: int,
    accepted: bool,
) -> None:
    snapshot = audit.LiveResearchSupervisorSnapshotV1(
        organization_id=f"organization:{ORGANIZATION_ID}",
        team_id="company-growth-team:acceptance",
        runtime_binding_id=f"runtime-binding:{BINDING_ID}",
        supervisor_workflow_id="live-research-supervisor:acceptance",
        activation_epoch=2,
        binding_generation=3,
        status=status,
        workflow_run_id="workflow-run:acceptance",
        continuation_count=0,
        completed_team_runs=3,
        failed_team_runs=0,
        active_child_workflow_id=None,
        active_team_run_id=None,
        pending_wake_count=0,
        pause_requested=pause_requested,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
        last_applied_revision=last_revision,
        last_team_run_id="team-run:00000000-0000-0000-0000-000000000003",
    )

    async def connect(_settings):
        return object()

    class Dispatcher:
        def __init__(self, *_args, **_kwargs):
            pass

        async def snapshot(self, _workflow_id):
            return snapshot.model_dump(mode="json")

    monkeypatch.setattr(audit, "connect_runtime_client", connect)
    monkeypatch.setattr(audit, "LiveResearchSupervisorDispatcherV1", Dispatcher)
    report = asyncio.run(
        audit.collect_live_research_cycle_temporal_audit_v2(
            {
                "runtime_binding_id": str(BINDING_ID),
                "team_run_ids": ["00000000-0000-0000-0000-000000000003"],
                "binding": {
                    "activation_epoch": 2,
                    "generation": 3,
                    "last_domain_revision": 7,
                    "workflow_id": "live-research-supervisor:acceptance",
                    "temporal_namespace": "showra-growth-live-shadow-v1",
                    "task_queue": "showra-growth-live-research-supervisor-v1",
                },
            }
        )
    )

    assert report["accepted"] is accepted
    assert report["checks"]["cycle_idle"] is accepted


def test_command_emits_one_json_line_and_passes_optional_cycle(monkeypatch) -> None:
    captured = {}
    expected = {
        "schema_version": audit.LIVE_RESEARCH_CYCLE_ACCEPTANCE_SCHEMA_V2,
        "accepted": True,
    }

    def run(**kwargs):
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(command, "run_live_research_cycle_acceptance_audit_v2", run)
    stdout = StringIO()
    instance = command.Command(stdout=stdout)

    instance.handle(
        organization_id=str(ORGANIZATION_ID),
        runtime_binding_id=str(BINDING_ID),
        research_cycle_ref=CYCLE_REF,
        query_temporal=False,
    )

    assert json.loads(stdout.getvalue()) == expected
    assert captured["research_cycle_ref"] == CYCLE_REF
    assert captured["query_temporal"] is False


def test_command_rejects_noncanonical_cycle_ref() -> None:
    instance = command.Command(stdout=StringIO())

    with pytest.raises(command.CommandError):
        instance.handle(
            organization_id=str(ORGANIZATION_ID),
            runtime_binding_id=str(BINDING_ID),
            research_cycle_ref="official-research-cycle:not-a-hash",
            query_temporal=False,
        )
