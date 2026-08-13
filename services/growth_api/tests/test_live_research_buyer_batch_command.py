from __future__ import annotations

import json
from argparse import ArgumentParser
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, timedelta
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management.base import CommandError
from django.utils import timezone

from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_batch_query_source import (
    LiveResearchBatchQuerySourceError,
    load_live_research_batch_query_source_v1,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_document_scope_v1,
    validate_live_research_official_document_scope_v1,
)
from growth_runtime.live_research_official_search import (
    LiveResearchOfficialSearchExecutionRequestV1,
    LiveResearchOfficialSearchExecutionResultV1,
    build_live_research_official_source_fetch_authority_v1,
)
from growth_runtime.management.commands import run_live_research_buyer_batch as command
from growth_runtime.pilot_account_discovery import (
    PilotOfficialDisclosureDiscoveryBatch,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from organizations.models import Organization, OrganizationStatus, OrganizationType
from providers.contracts import canonical_sha256
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)


class _Dump:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def model_dump(self, *, mode: str) -> dict[str, object]:
        assert mode == "json"
        return self.payload


class _Evidence(_Dump):
    def __init__(self, *, name: str, complete: bool) -> None:
        super().__init__(
            {
                "candidate_name_hint": name,
                "candidate_name_hint_kind": "ISSUER_NAME_HINT",
                "candidate_identity_status": "UNVERIFIED",
                "complete_for_test": complete,
            }
        )
        self.candidate_name_hint = name
        self.candidate_name_hint_kind = "ISSUER_NAME_HINT"
        self.evidence_index = SimpleNamespace(candidate_observation_ref=f"candidate:{name}")
        self.citations = ()
        self.complete = complete


class _Report(_Dump):
    def __init__(self) -> None:
        self.run_status = "PROPOSAL_READY"
        self.model_request_count = 1
        self.facts = (_Dump({"predicate": "DIRECT_ACCOUNT_ROLE"}),)
        self.inferences = (_Dump({"predicate": "DIRECT_ACCOUNT_ROLE", "status": "SUPPORTED"}),)
        self.unknowns = (_Dump({"predicate": "ACTIVE_BUYER_SIGNAL"}),)
        super().__init__(
            {
                "run_status": self.run_status,
                "model_request_count": self.model_request_count,
            }
        )


def _seed_accepted_source_team_run() -> tuple[Organization, GrowthMandate, TeamRun]:
    organization = Organization.objects.create(
        name="Buyer batch source",
        slug=f"buyer-batch-source-{uuid4()}",
        type=OrganizationType.SUPPLIER,
        status=OrganizationStatus.ACTIVE,
    )
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="company-growth-roster-v2",
    )
    now = timezone.now()
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=build_live_research_official_document_scope_v1(max_fetches_per_search=5),
        allowed_product_ids=[str(uuid4())],
        excluded_product_ids=[],
        allowed_regions=["CN"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["OEM"],
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget="0.00",
        budget_period="RESEARCH_ONLY",
        max_followups=0,
        allowed_claim_policy={"outbound_claims": False},
        handoff_rules={"customer_contact": "BLOCK"},
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=0,
        max_active_programs=0,
        experiment_budget_cap="0.00",
        program_budget_cap="0.00",
        effective_from=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=7),
        status=MandateStatus.ACTIVE,
        version=1,
    )
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        activation_epoch=1,
        scenario_version=None,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-live-shadow-v1",
        task_queue="showra-growth-live-research-team-v1",
        workflow_id=f"buyer-batch-source:{team.id}:epoch:1",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])

    run_id = uuid4()
    run = TeamRun.objects.create(
        id=run_id,
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.MANUAL_WAKE,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.COMPLETED,
        outcome=TeamRunOutcome.NOOP,
        child_workflow_id=f"buyer-batch-source-run:{run_id}",
        usage={},
        deadline_at=now + timedelta(hours=1),
        started_at=now - timedelta(minutes=2),
        completed_at=now - timedelta(minutes=1),
    )
    work_item_id = uuid4()
    subject_id = uuid4()
    work_item = TeamWorkItem.objects.create(
        id=work_item_id,
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=run,
        assigned_role=AgentRole.ACCOUNT_RESEARCHER,
        work_type="LIVE_RESEARCH_ACCOUNT_QUERY_PLAN",
        subject_type="PRODUCT_MARKET_HYPOTHESIS",
        subject_id=subject_id,
        input_refs=[],
        required_artifact_schema={},
        idempotency_key=f"buyer-batch-source-work-item:{work_item_id}",
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=now - timedelta(minutes=3),
        deadline_at=now + timedelta(hours=1),
        agent_definition_version="account-researcher-v2",
        prompt_version="live-research-prompts-v2",
        model_snapshot="approved-model:qwen-max",
        toolset_version="official-disclosure-discovery-v1",
        output_artifact_ids=[],
    )
    frozen_mandate_hash = mandate_content_hash(mandate)
    lineage = LiveResearchAgentLineageV2(
        organization_id=f"organization:{organization.id}",
        team_run_id=f"team-run:{run.id}",
        work_item_ref=f"team-work-item:{work_item.id}",
        mandate_ref=f"growth-mandate:{mandate.id}:v{mandate.version}",
        mandate_content_hash=frozen_mandate_hash,
        subject_ref=f"product-market-hypothesis:{subject_id}:v1",
        subject_content_hash="b" * 64,
        prompt_bundle_version=work_item.prompt_version,
        model_bundle_version=work_item.model_snapshot,
        toolset_version=work_item.toolset_version,
        policy_bundle_version="live-research-agent-application.v2",
    )
    variant = AccountDiscoveryQueryVariantV2(
        variant_id="query-variant:buyer-batch-official",
        intent_code="OFFICIAL_BUYER_EVIDENCE_DISCOVERY",
        product_terms=("inner and outer rotors",),
        application_terms=("oil pump",),
        direct_account_role_terms=("OEM",),
        negative_terms=("trading company",),
        regions=("CN",),
        language="zh-CN",
        source_types=("REGULATORY_DISCLOSURE",),
        max_pages=1,
        max_calls=1,
        max_cost_micros=0,
        cursor_strategy="FIRST_PAGE_ONLY",
        evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"),
        stop_condition_codes=("REQUIRED_BUYER_EVIDENCE_FOUND",),
    )
    query_plan = AccountDiscoveryQueryPlanV2(
        lineage=lineage,
        plan_ref="account-query-plan:buyer-batch-official",
        selected_hypothesis_ref=lineage.subject_ref,
        selected_hypothesis_hash=lineage.subject_content_hash,
        product_snapshot_ref="growth-product-snapshot:buyer-batch-official",
        product_snapshot_hash="4" * 64,
        allowed_regions=("CN",),
        allowed_account_types=("OEM",),
        variants=(variant,),
        total_max_pages=1,
        total_max_calls=1,
        total_max_cost_micros=0,
        deduplication_key_version="buyer-batch-dedup-v1",
        expected_unknown_codes=(
            "LEGAL_ENTITY_IDENTITY_UNKNOWN",
            "CANDIDATE_REGION_SCOPE_UNKNOWN",
        ),
    )
    query_plan_hash = canonical_live_research_agent_hash(query_plan)
    artifact = AgentArtifact.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=run,
        work_item=work_item,
        producer_role=AgentRole.ACCOUNT_RESEARCHER,
        artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
        schema_version=query_plan.schema_version,
        structured_payload=query_plan.model_dump(mode="json"),
        source_refs=[lineage.mandate_ref, lineage.subject_ref],
        evidence_refs=[],
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot=work_item.model_snapshot,
        prompt_version=work_item.prompt_version,
        toolset_version=work_item.toolset_version,
        policy_version="live-research-agent-application.v2",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=["ACCOUNT_DISCOVERY_QUERY_PLAN_ACCEPTED"],
        content_hash=query_plan_hash,
    )
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.save(update_fields=["output_artifact_ids", "updated_at"])
    ArtifactApplication.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        artifact=artifact,
        application_type="APPLY_ACCOUNT_RESEARCHER_PROPOSAL_V2",
        target_entity_type="PRODUCT_MARKET_HYPOTHESIS",
        target_entity_id=subject_id,
        target_version=1,
        application_service_version="live-research-agent-application-service.v2",
        policy_version="live-research-agent-application.v2",
    )

    document_authority = validate_live_research_official_document_scope_v1(mandate.portfolio_scope)
    source_fetch_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=document_authority,
        mandate_authority_hash=document_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    source_request = LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=f"organization:{organization.id}",
        team_run_id=f"team-run:{run.id}",
        query_plan=query_plan,
        query_plan_artifact_ref=f"agent-artifact:{artifact.id}",
        query_plan_artifact_hash=query_plan_hash,
        date_from=date(2024, 1, 1),
        date_to=date(2026, 8, 10),
        allowed_regions=("CN",),
        official_public_document_fetch_authority=document_authority,
        official_public_document_fetch_authority_hash=document_authority.content_hash,
        source_fetch_authority=source_fetch_authority,
        max_target_fetches=5,
    )
    discovery = PilotOfficialDisclosureDiscoveryBatch(
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=query_plan_hash,
        query_plan_artifact_ref=f"agent-artifact:{artifact.id}",
        query_plan_artifact_hash=query_plan_hash,
        variant_id=variant.variant_id,
        query_terms=(variant.product_terms[0], variant.application_terms[0]),
        disclosure_result_hash=f"sha256:{'1' * 64}",
        disclosure_receipt_ref="cninfo-discovery-receipt:buyer-batch-source",
        disclosure_receipt_hash=f"sha256:{'2' * 64}",
        upstream_total_record_count=0,
        returned_announcement_count=0,
        targets=(),
        official_document_target_count=0,
        unique_issuer_name_hint_count=0,
    )
    result_payload = {
        "schema_version": "showra.growth.live-research-official-search-result.v1",
        "organization_id": source_request.organization_id,
        "team_run_id": source_request.team_run_id,
        "execution_provider_version": "cninfo-query-first-official-pdf-fetch-v1",
        "query_plan_ref": query_plan.plan_ref,
        "query_plan_hash": query_plan_hash,
        "query_plan_artifact_ref": source_request.query_plan_artifact_ref,
        "query_plan_artifact_hash": query_plan_hash,
        "mandate_official_document_fetch_authority_ref": (
            source_fetch_authority.mandate_authority_ref
        ),
        "mandate_official_document_fetch_authority_hash": (
            source_fetch_authority.mandate_authority_hash
        ),
        "source_fetch_authority_ref": source_fetch_authority.authority_ref,
        "source_fetch_authority_hash": source_fetch_authority.authority_hash,
        "variant_id": variant.variant_id,
        "frozen_regions": ("CN",),
        "candidate_region_scope_status": "UNKNOWN",
        "candidate_identity_status": "UNVERIFIED",
        "discovery": discovery,
        "selected_target": None,
        "official_evidence": None,
        "verified_evidence_bundles": (),
        "discovery_provider_call_count": 1,
        "source_fetch_attempt_count": 0,
        "source_fetch_verified_document_count": 0,
        "selected_target_rank": None,
        "attempted_target_count": 0,
        "target_failure_codes": (),
        "research_provider_call_count": 1,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    source_result = LiveResearchOfficialSearchExecutionResultV1(
        **result_payload,
        result_hash=canonical_sha256(result_payload).removeprefix("sha256:"),
    )
    run.usage = {
        "live_research_official_search_results_v1": [
            {
                "idempotency_key": ("live-research-role:official:official-search-result"),
                "request_hash": canonical_payload_hash(source_request),
                "request": source_request.model_dump(mode="json"),
                "receipt": source_result.model_dump(mode="json"),
            }
        ]
    }
    run.save(update_fields=["usage", "updated_at"])
    return organization, mandate, run


def test_command_accepts_only_organization_and_source_team_run_inputs() -> None:
    parser = ArgumentParser(add_help=False)
    command.Command().add_arguments(parser)

    destinations = {action.dest for action in parser._actions}

    assert destinations == {"organization_id", "source_team_run_id"}


def test_command_runs_one_bounded_batch_and_models_only_complete_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    team_run_id = uuid4()
    complete = _Evidence(name="Complete Buyer", complete=True)
    incomplete = _Evidence(name="Incomplete Buyer", complete=False)
    source = SimpleNamespace(
        organization_id=f"organization:{organization_id}",
        team_run_ref=f"team-run:{team_run_id}",
        runtime_binding_ref=f"runtime-binding:{uuid4()}",
        mandate_ref=f"growth-mandate:{uuid4()}:v1",
        query_plan_artifact_ref=f"agent-artifact:{uuid4()}",
        query_plan_artifact_hash="a" * 64,
    )
    snapshots = {
        "agent_artifact": 10,
        "source_evidence_snapshot": 2,
        "shadow_qualification_decision": 0,
        "prospect_journey": 0,
        "personalized_page_version": 0,
        "channel_endpoint": 0,
        "delivery_attempt": 0,
    }
    calls = {"lookup": 0, "fetch": 0, "model": 0}

    monkeypatch.setattr(
        command,
        "_business_write_snapshot",
        lambda _organization_id: dict(snapshots),
    )
    monkeypatch.setattr(
        command,
        "load_live_research_batch_query_source_v1",
        lambda **_kwargs: source,
    )
    monkeypatch.setattr(command, "_build_batch_request_v2", lambda _source: "request")
    monkeypatch.setattr(command, "_selected_official_variant", lambda _source: "variant")

    class _Lookup:
        def discover(self, _request: object) -> str:
            calls["lookup"] += 1
            return "discovery"

        def verify_discovery_receipt(self, receipt: object) -> bool:
            assert receipt == "receipt"
            return True

    @contextmanager
    def providers(_source: object):
        yield _Lookup(), object()

    monkeypatch.setattr(
        command,
        "_build_live_research_buyer_batch_providers_v1",
        providers,
    )

    def fetch_callback(**_kwargs: object):
        def fetch(_request: object) -> str:
            calls["fetch"] += 1
            return "evidence"

        return fetch

    monkeypatch.setattr(command, "_fetch_callback", fetch_callback)

    result_payload = {
        "issuer_terminal_results": [
            {
                "issuer_key_ref": "issuer-key:complete",
                "official_evidence": complete.model_dump(mode="json"),
            },
            {
                "issuer_key_ref": "issuer-key:incomplete",
                "official_evidence": incomplete.model_dump(mode="json"),
            },
            {"issuer_key_ref": "issuer-key:no-evidence", "official_evidence": None},
        ],
        "candidate_identity_status": "UNVERIFIED",
        "candidate_region_scope_status": "UNKNOWN",
        "document_count": 3,
        "selected_issuer_count": 3,
        "customer_side_effect_count": 0,
    }

    def execute(
        request: object,
        *,
        lookup,
        verify_discovery_receipt,
        fetch,
    ) -> _Dump:
        assert request == "request"
        assert lookup("lookup-request") == "discovery"
        assert verify_discovery_receipt("receipt") is True
        assert fetch("fetch-request") == "evidence"
        return _Dump(result_payload)

    monkeypatch.setattr(command, "execute_live_research_official_batch_v2", execute)
    monkeypatch.setattr(
        command.PilotOfficialEvidenceBundleV1,
        "model_validate",
        classmethod(lambda _cls, value: complete if value["complete_for_test"] else incomplete),
    )
    monkeypatch.setattr(
        command,
        "_has_complete_core_evidence",
        lambda evidence: evidence.complete,
    )
    monkeypatch.setattr(
        command,
        "_evidence_facts",
        lambda _index, _citations: (_Dump({"predicate": "MAKE_OR_BUY"}),),
    )
    monkeypatch.setattr(
        command,
        "build_pilot_source_verifier_context_v1",
        lambda *_args, **_kwargs: "context",
    )

    async def run_verifier(*_args: object, **_kwargs: object) -> _Report:
        calls["model"] += 1
        return _Report()

    monkeypatch.setattr(command, "run_pilot_source_verifier", run_verifier)
    stdout = StringIO()

    command.Command(stdout=stdout).handle(
        organization_id=str(organization_id),
        source_team_run_id=str(team_run_id),
    )

    output = json.loads(stdout.getvalue())
    assert calls == {"lookup": 1, "fetch": 1, "model": 1}
    assert output["batch_rounds"] == 1
    assert output["maximum_batch_rounds"] == 3
    assert output["max3_not_yet_scheduled"] is True
    assert output["source_verifier_model_request_count"] == 1
    assert [item["model_request_count"] for item in output["candidate_reports"]] == [
        1,
        0,
        0,
    ]
    assert {item["identity_status"] for item in output["candidate_reports"]} == {"UNVERIFIED"}
    assert {item["region_status"] for item in output["candidate_reports"]} == {"UNKNOWN"}
    assert output["business_table_counts_before"] == snapshots
    assert output["business_table_counts_after"] == snapshots
    assert set(output["business_write_deltas"].values()) == {0}
    assert output["qualification_grant_count"] == 0
    assert output["journey_write_count"] == 0
    assert output["page_write_count"] == 0
    assert output["channel_write_count"] == 0
    assert output["external_send_count"] == 0


@pytest.mark.django_db
def test_query_source_rejects_tampered_execution_request_hash() -> None:
    organization, _mandate, run = _seed_accepted_source_team_run()
    source = load_live_research_batch_query_source_v1(
        organization_id=organization.id,
        team_run_id=run.id,
    )
    assert source.source_execution_request.team_run_id == f"team-run:{run.id}"
    batch_request = command._build_batch_request_v2(source)
    assert batch_request.query_plan_ref == source.query_plan.plan_ref
    assert batch_request.query_plan_hash == source.query_plan_artifact_hash
    assert batch_request.discovery_document_limit == 10
    assert batch_request.max_issuer_verifications == 5
    assert batch_request.max_source_fetches == 5
    assert batch_request.excluded_issuer_key_refs == ()
    usage = deepcopy(run.usage)
    usage["live_research_official_search_results_v1"][0]["request_hash"] = "0" * 64
    run.usage = usage
    run.save(update_fields=["usage", "updated_at"])

    with pytest.raises(
        LiveResearchBatchQuerySourceError,
        match="LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_INVALID",
    ):
        load_live_research_batch_query_source_v1(
            organization_id=organization.id,
            team_run_id=run.id,
        )


@pytest.mark.django_db
@pytest.mark.parametrize("mandate_state", ["REVOKED", "EXPIRED_WINDOW"])
def test_revoked_or_expired_mandate_fails_before_lookup(
    mandate_state: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, mandate, run = _seed_accepted_source_team_run()
    if mandate_state == "REVOKED":
        mandate.status = MandateStatus.REVOKED
        mandate.save(update_fields=["status", "updated_at"])
    else:
        mandate.expires_at = timezone.now() - timedelta(seconds=1)
        mandate.save(update_fields=["expires_at", "updated_at"])
    provider_build_count = 0

    @contextmanager
    def forbidden_providers(_source: object):
        nonlocal provider_build_count
        provider_build_count += 1
        yield object(), object()

    monkeypatch.setattr(
        command,
        "_build_live_research_buyer_batch_providers_v1",
        forbidden_providers,
    )

    with pytest.raises(CommandError, match="LIVE_RESEARCH_BATCH_SOURCE_RUNTIME_FENCE_CLOSED"):
        command.Command(stdout=StringIO()).handle(
            organization_id=str(organization.id),
            source_team_run_id=str(run.id),
        )

    assert provider_build_count == 0


def test_command_rejects_nonzero_business_write_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    team_run_id = uuid4()
    snapshots = iter(
        (
            {"prospect_journey": 0},
            {"prospect_journey": 1},
        )
    )
    source = SimpleNamespace(
        organization_id=f"organization:{organization_id}",
        team_run_ref=f"team-run:{team_run_id}",
        runtime_binding_ref=f"runtime-binding:{uuid4()}",
        mandate_ref=f"growth-mandate:{uuid4()}:v1",
        query_plan_artifact_ref=f"agent-artifact:{uuid4()}",
        query_plan_artifact_hash="a" * 64,
    )
    monkeypatch.setattr(command, "_business_write_snapshot", lambda _value: next(snapshots))
    monkeypatch.setattr(
        command,
        "load_live_research_batch_query_source_v1",
        lambda **_kwargs: source,
    )
    monkeypatch.setattr(command, "_build_batch_request_v2", lambda _source: "request")
    monkeypatch.setattr(command, "_selected_official_variant", lambda _source: "variant")

    @contextmanager
    def providers(_source: object):
        lookup = SimpleNamespace(discover=lambda _request: None)
        lookup.verify_discovery_receipt = lambda _receipt: True
        yield lookup, object()

    monkeypatch.setattr(
        command,
        "_build_live_research_buyer_batch_providers_v1",
        providers,
    )
    monkeypatch.setattr(command, "_fetch_callback", lambda **_kwargs: lambda _request: None)
    monkeypatch.setattr(
        command,
        "execute_live_research_official_batch_v2",
        lambda *_args, **_kwargs: _Dump({"issuer_terminal_results": []}),
    )

    with pytest.raises(
        CommandError,
        match="LIVE_RESEARCH_BUYER_BATCH_UNEXPECTED_BUSINESS_WRITE",
    ):
        command.Command(stdout=StringIO()).handle(
            organization_id=str(organization_id),
            source_team_run_id=str(team_run_id),
        )
