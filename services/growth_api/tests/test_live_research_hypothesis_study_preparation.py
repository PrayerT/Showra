from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from django.conf import settings as django_settings
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from audit.models import AuditEvent
from growth_runtime.live_research_exact_search_contracts import (
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactSearchPreparationRequestV1,
)
from growth_runtime.live_research_hypothesis_application import (
    apply_live_research_exact_preparation_to_hypothesis_v1,
)
from growth_runtime.live_research_hypothesis_study_preparation import (
    LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1,
    LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
    LiveResearchHypothesisStudyHandoffBuildRequestV1,
    LiveResearchHypothesisStudyHandoffBuildRequestV2,
    LiveResearchHypothesisStudyHandoffBuildRequestV3,
    LiveResearchHypothesisStudyHandoffBuildRequestV4,
    LiveResearchHypothesisStudyHandoffV3,
    LiveResearchHypothesisStudyPreparationError,
    LiveResearchNoResultSuccessorBuildRequestV1,
    build_live_research_hypothesis_study_handoff_v1,
    build_live_research_hypothesis_study_handoff_v2,
    build_live_research_hypothesis_study_handoff_v3,
    build_live_research_hypothesis_study_handoff_v4,
    build_live_research_no_result_successor_study_v1,
    check_live_research_no_result_successor_study_v1,
    prepare_live_research_hypothesis_study_v1,
    prepare_live_research_hypothesis_study_v2,
    prepare_live_research_hypothesis_study_v3,
    prepare_live_research_hypothesis_study_v4,
    prepare_live_research_no_result_successor_study_v1,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_controlled_private_page_scope_v1,
)
from growth_runtime.live_research_team_contracts import (
    LiveResearchExactPreparationCompletionRequestV3,
    LiveResearchExecutionLaneRequestV3,
)
from growth_runtime.live_research_team_django_port import (
    _execution_lane_idempotency_key,
    _timeline_entries,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from market_research.cninfo_canonical_preparation import (
    CninfoCanonicalPreparationConflict,
)
from market_research.models import (
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    SearchAttempt,
    SearchCandidateObservation,
    SearchPageReceipt,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    SearchRunStatus,
)
from market_research.services import (
    begin_search_attempt_network,
    commit_search_page_receipt,
    complete_search_run,
    create_search_provider_binding,
    issue_search_provider_admission,
    reserve_search_attempt,
    start_production_search_run,
)
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.cninfo_canonical_search import CninfoCanonicalSearchProviderV1
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import canonical_sha256
from providers.pii_safety import contains_personal_data_in_identifier
from providers.registry import ProviderRegistry, RegistryPurpose
from team_runtime.models import (
    ArtifactApplication,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeObservedState,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from teams.live_research_team_services import (
    authorize_and_start_live_research_cycle_cutover,
)
from teams.models import MandateStatus, TeamStatus
from teams.services import control_team, create_mandate_version
from tests import test_live_research_exact_search_django_persistence as exact_fixture
from tests.test_cninfo_canonical_search_provider import (
    LOCATOR_KEY,
    SEARCH_RECEIPT_KEY,
    TERMS_HASH,
    _provider,
)
from tests.test_market_research_ledger import _signed_result_page_document
from tests.test_production_search_round import _redirect_broker_database_to_test

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in django_settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)


def _zulu(value) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _canonical_provider_authority(organization, *, now):
    handoffs = []
    lookup, provider = _provider(
        issuer_name="江苏雷利电机股份有限公司",
        handoffs=handoffs,
    )
    capabilities = provider.capabilities()
    registry = ProviderRegistry(
        execution_mode=ProviderExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=provider.network_policy_hash(),
    )
    registry.register_live_search(provider)
    snapshot = registry.seal()
    binding = create_search_provider_binding(
        organization_id=organization.id,
        registry_snapshot=snapshot,
        registration=snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=capabilities.source_policies[0],
        binding_version="cninfo-v8-ref-bound-binding-v1",
        admitted_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=3),
    )
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"cninfo-v8-ref-bound-admission:{organization.id}",
        issuer_id="showra-v8-ref-bound-study-policy-v1",
        expires_at=now + timedelta(days=2),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
        reservation_ttl_seconds=30,
    )
    return lookup, provider, handoffs, binding, admission


def _persist_exact_preparation(
    port,
    run_input,
    query_plan,
    risk_review,
    artifacts,
    *,
    complete_preparation_only: bool = False,
):
    lane = None
    if complete_preparation_only:
        lane_key = _execution_lane_idempotency_key(run_input)
        lane = async_to_sync(port.resolve_execution_lane)(
            LiveResearchExecutionLaneRequestV3(
                run_input=run_input,
                idempotency_key=lane_key,
            )
        )
    search_receipt = async_to_sync(port.execute_search_stage)(
        exact_fixture._search_request(
            run_input,
            query_plan,
            risk_review,
            artifacts,
        )
    )
    run = exact_fixture.TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    record = run.usage["live_research_exact_search_preparations_v1"][0]
    request = LiveResearchExactSearchPreparationRequestV1.model_validate(record["request"])
    entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(record["receipt"])
    if complete_preparation_only:
        assert lane is not None
        assert search_receipt.exact_search_preparation_ref is not None
        assert search_receipt.exact_search_preparation_hash is not None
        async_to_sync(port.complete_exact_preparation)(
            LiveResearchExactPreparationCompletionRequestV3(
                run_input=run_input,
                lane_receipt_ref=lane.lane_receipt_ref,
                lane_receipt_hash=lane.lane_receipt_hash,
                search_stage_receipt_ref=search_receipt.search_stage_receipt_ref,
                exact_search_preparation_ref=search_receipt.exact_search_preparation_ref,
                exact_search_preparation_hash=search_receipt.exact_search_preparation_hash,
                completed_prefix=_timeline_entries(run),
                idempotency_key=f"{lane_key}:complete-exact-preparation",
            )
        )
        run.refresh_from_db()
    return run, request, entry


def _stopped_old_runtime(*, organization, actor, binding, settings):
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    stop = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.STOP,
        idempotency_key=f"v8-ref-bound-stop:{binding.id}",
        request_id="v8-ref-bound-stop",
    )
    stopped_at = timezone.now()
    TeamRuntimeBinding.objects.filter(id=binding.id).update(
        observed_state=RuntimeObservedState.STOPPED,
        stopped_at=stopped_at,
    )
    RuntimeCommand.objects.filter(id=stop.id).update(
        status=RuntimeCommandStatus.APPLIED,
        applied_at=stopped_at,
    )
    binding.team.__class__.objects.filter(id=binding.team_id).update(
        active_runtime_binding=None,
        status=TeamStatus.READY,
        pause_reason="",
    )
    binding.refresh_from_db()
    stop.refresh_from_db()
    return stop


def _graph(monkeypatch, settings, slug: str, *, official_virtual: bool = False):
    _redirect_broker_database_to_test()
    if _BROKER_ALIAS_AVAILABLE:
        broker_connection = connections["live_shadow_broker"]
        broker_connection.close()
        broker_connection.settings_dict["NAME"] = connections["default"].settings_dict["NAME"]
    captured: dict[str, object] = {}
    original_graph_builder = exact_fixture._live_graph_with_ready_count

    def capture_old_graph(**kwargs):
        result = original_graph_builder(**kwargs)
        captured["gateway"] = result[2]
        return result

    monkeypatch.setattr(
        exact_fixture,
        "_live_graph_with_ready_count",
        capture_old_graph,
    )
    (
        organization,
        old_port,
        old_run_input,
        old_query_plan,
        old_risk_review,
        old_artifacts,
    ) = exact_fixture._ready_exact_search_graph(f"{slug}-v7")
    old_run = exact_fixture.TeamRun.objects.get(
        id=old_run_input.team_run_id.removeprefix("team-run:")
    )
    actor = old_run.mandate.activated_by
    old_mandate = old_run.mandate
    old_binding = old_run.runtime_binding
    gateway = captured["gateway"]
    now = timezone.now()
    lookup, provider, handoffs, provider_binding, provider_admission = (
        _canonical_provider_authority(organization, now=now)
    )
    old_run, _old_request, old_entry = _persist_exact_preparation(
        old_port,
        old_run_input,
        old_query_plan,
        old_risk_review,
        old_artifacts,
    )
    monkeypatch.setattr(
        "portfolio.live_hypothesis_services.direct_account_type_allowlist_for_product",
        lambda _product: frozenset({"液压设备 OEM"}),
    )
    old_hypothesis = apply_live_research_exact_preparation_to_hypothesis_v1(
        organization=organization,
        actor=actor,
        research_team_run_id=old_run.id,
        preparation_receipt_hash=old_entry.preparation_receipt_hash,
        request_id=f"{slug}-old-hypothesis",
    ).hypothesis

    successor = create_mandate_version(
        organization=organization,
        mandate_id=old_mandate.id,
        actor=actor,
        overrides={
            "portfolio_scope": build_live_research_controlled_private_page_scope_v1(
                allowed_regions=("CN-JS",),
                allowed_account_types=("液压设备 OEM",),
            ),
            "total_budget": "0.00",
            "allowed_claim_policy": {"approved_claims_only": True},
            "daily_delivery_limit": 0,
            "max_followups": 0,
            "allow_auto_create_experiment": False,
            "allow_auto_promote": False,
            "max_active_experiments": 0,
            "max_active_programs": 0,
            "experiment_budget_cap": "0.00",
            "program_budget_cap": "0.00",
        },
        idempotency_key=f"{slug}-v8-mandate",
        request_id=f"{slug}-v8-mandate",
    )
    stop = _stopped_old_runtime(
        organization=organization,
        actor=actor,
        binding=old_binding,
        settings=settings,
    )
    started = authorize_and_start_live_research_cycle_cutover(
        organization=organization,
        mandate_id=successor.id,
        actor=actor,
        idempotency_key=f"{slug}-v8-start",
        request_id=f"{slug}-v8-start",
    )
    successor = started.mandate
    new_binding = started.runtime_binding
    TeamRuntimeBinding.objects.filter(id=new_binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        started_at=timezone.now(),
    )
    new_binding.refresh_from_db()

    monkeypatch.setattr(
        exact_fixture,
        "_live_graph_with_ready_count",
        lambda **_kwargs: (
            organization,
            actor,
            gateway,
            successor,
            new_binding,
        ),
    )
    (
        _new_organization,
        new_port,
        new_run_input,
        new_query_plan,
        new_risk_review,
        new_artifacts,
    ) = exact_fixture._ready_exact_search_graph(
        f"{slug}-v8",
        official_executor_enabled=official_virtual,
        controlled_private_page=True,
    )
    if official_virtual:
        new_port._official_search_executor = exact_fixture._ForbiddenOfficialExecutor()
    new_run, request, entry = _persist_exact_preparation(
        new_port,
        new_run_input,
        new_query_plan,
        new_risk_review,
        new_artifacts,
        complete_preparation_only=True,
    )
    assert new_run.status == TeamRunStatus.COMPLETED
    old_mandate.refresh_from_db()
    successor.refresh_from_db()
    old_binding.refresh_from_db()
    stop.refresh_from_db()
    old_hypothesis.refresh_from_db()
    assert old_mandate.status == MandateStatus.SUPERSEDED
    assert successor.status == MandateStatus.ACTIVE
    assert old_hypothesis.status == ProductMarketHypothesisStatus.SELECTED
    if official_virtual:
        assert request.provider_snapshot.provider_binding_ref.startswith(
            "official-provider-binding:"
        )
        assert request.provider_snapshot.provider_admission_ref.startswith(
            "official-provider-admission:"
        )
    else:
        assert request.provider_snapshot.provider_binding_ref == (
            f"search-provider-binding:{provider_binding.id}"
        )
        assert request.provider_snapshot.provider_admission_ref == (
            f"search-provider-admission:{provider_admission.id}"
        )
    plan = entry.preparation_receipt.hypothesis_preparation
    assert plan is not None
    variant = entry.preparation_receipt.variant_plans[0]
    study_plan = variant.study_plan
    study_expires_at = min(
        study_plan.scheduled_for + timedelta(hours=1),
        provider_admission.expires_at,
        provider_binding.expires_at,
        successor.expires_at,
    )
    document: dict[str, object] = {
        "schema_version": "showra.growth.live-research-hypothesis-study-handoff.v1",
        "organization_id": str(organization.id),
        "actor_id": actor.id,
        "request_id": f"{slug}-hypothesis-study",
        "research_team_run_ref": f"team-run:{new_run.id}",
        "exact_preparation_ref": entry.preparation_ref,
        "exact_preparation_receipt_hash": entry.preparation_receipt_hash,
        "exact_preparation_request_hash": entry.request_hash,
        "product_truth_receipt_hash": request.product_truth_receipt_hash,
        "product_truth_materialization_team_run_ref": (
            request.product_truth_receipt.materialization_team_run_ref
        ),
        "successor_mandate_ref": request.authority.mandate_ref,
        "successor_mandate_version": request.authority.mandate_version,
        "successor_mandate_content_hash": request.authority.mandate_content_hash,
        "runtime_binding_ref": request.authority.runtime_binding_id,
        "runtime_activation_epoch": request.authority.activation_epoch,
        "runtime_generation": request.authority.binding_generation,
        "portfolio_snapshot_ref": plan.portfolio_snapshot_ref,
        "portfolio_snapshot_hash": plan.portfolio_snapshot_hash,
        "catalog_product_ref": plan.catalog_product_ref,
        "product_snapshot_ref": plan.product_snapshot_ref,
        "product_snapshot_hash": plan.product_snapshot_hash,
        "promotion_assessment_ref": plan.promotion_assessment_ref,
        "promotion_assessment_hash": plan.promotion_assessment_hash,
        "target_account_type": plan.target_account_type,
        "geographic_regions": list(plan.geographic_regions),
        "proposal_artifact_ref": plan.proposal_artifact_ref,
        "proposal_artifact_hash": plan.proposal_artifact_hash,
        "proposal_application_ref": plan.proposal_application_ref,
        "proposal_application_hash": plan.proposal_application_hash,
        "growth_selection_artifact_ref": plan.growth_selection_artifact_ref,
        "growth_selection_artifact_hash": plan.growth_selection_artifact_hash,
        "growth_selection_application_ref": plan.growth_selection_application_ref,
        "growth_selection_application_hash": plan.growth_selection_application_hash,
        "study_variant_id": variant.variant_id,
        "study_plan_ref": study_plan.study_plan_ref,
        "study_plan_hash": study_plan.study_plan_hash,
        "query_plan_artifact_ref": study_plan.query_plan_artifact_ref,
        "query_plan_artifact_hash": study_plan.query_plan_artifact_hash,
        "query_plan_application_ref": study_plan.query_plan_application_ref,
        "query_plan_application_hash": study_plan.query_plan_application_hash,
        "risk_review_artifact_ref": study_plan.risk_review_artifact_ref,
        "risk_review_hash": study_plan.risk_review_hash,
        "risk_review_application_ref": study_plan.risk_review_application_ref,
        "risk_review_application_hash": study_plan.risk_review_application_hash,
        "provider_binding_ref": request.provider_snapshot.provider_binding_ref,
        "provider_binding_fingerprint": (request.provider_snapshot.provider_binding_fingerprint),
        "preparation_provider_admission_ref": (request.provider_snapshot.provider_admission_ref),
        "preparation_provider_admission_hash": (request.provider_snapshot.provider_admission_hash),
        "provider_registry_hash": request.provider_snapshot.provider_registry_hash,
        "provider_capabilities_hash": (request.provider_snapshot.provider_capabilities_hash),
        "source_policy_hash": request.provider_snapshot.source_policy_hash,
        "network_policy_hash": request.provider_snapshot.network_policy_hash,
        "response_receipt_key_id": request.provider_snapshot.response_receipt_key_id,
        "response_receipt_key_version": (request.provider_snapshot.response_receipt_key_version),
        "terms_content_hash": TERMS_HASH,
        "study_admission_key": f"v8-zero-cost-study-admission:{new_run.id}",
        "study_admission_issuer_id": "showra-v8-zero-cost-study-policy-v1",
        "study_admission_expires_at": _zulu(provider_admission.expires_at),
        "study_request_limit_per_minute": 10,
        "study_reservation_ttl_seconds": 30,
        "study_key": f"v8-ref-bound-study:{new_run.id}",
        "study_admitted_at": _zulu(study_plan.scheduled_for),
        "study_expires_at": _zulu(study_expires_at),
        "scheduled_for": _zulu(study_plan.scheduled_for),
        "initial_query_strategy_hash": study_plan.initial_query_strategy_hash,
        "superseded_lineage": {
            "predecessor_mandate_ref": (f"growth-mandate:{old_mandate.id}:v{old_mandate.version}"),
            "predecessor_mandate_content_hash": mandate_content_hash(old_mandate),
            "predecessor_hypothesis_ref": (f"product-market-hypothesis:{old_hypothesis.id}"),
            "predecessor_hypothesis_content_hash": old_hypothesis.content_hash,
            "predecessor_hypothesis_version": old_hypothesis.version,
            "predecessor_hypothesis_status": old_hypothesis.status,
            "runtime_stop_proofs": [
                {
                    "runtime_binding_ref": f"runtime-binding:{old_binding.id}",
                    "activation_epoch": old_binding.activation_epoch,
                    "generation": old_binding.generation,
                    "binding_stopped_at": _zulu(old_binding.stopped_at),
                    "stop_command_ref": f"runtime-command:{stop.id}",
                    "stop_command_request_hash": stop.request_hash,
                    "stop_command_domain_revision": stop.domain_revision,
                    "stop_command_applied_at": _zulu(stop.applied_at),
                }
            ],
        },
    }
    document["handoff_hash"] = canonical_sha256(document)
    build_request = LiveResearchHypothesisStudyHandoffBuildRequestV1(
        organization_id=organization.id,
        actor_id=actor.id,
        research_team_run_id=new_run.id,
        predecessor_hypothesis_id=old_hypothesis.id,
        stop_command_ids=(stop.id,),
        request_id=f"{slug}-hypothesis-study",
    )
    if not official_virtual:
        built = build_live_research_hypothesis_study_handoff_v1(request=build_request)
        assert build_live_research_hypothesis_study_handoff_v1(request=build_request) == built
        # The read-only builder derives all business refs/hashes from the same
        # explicit locked graph.  This manual projection remains only an
        # independent focused-test oracle for the frozen factual fields.
        built_document = built.model_dump(mode="json")
        for field in (
            "research_team_run_ref",
            "exact_preparation_ref",
            "exact_preparation_receipt_hash",
            "exact_preparation_request_hash",
            "product_truth_receipt_hash",
            "successor_mandate_ref",
            "runtime_binding_ref",
            "product_snapshot_ref",
            "product_snapshot_hash",
            "proposal_artifact_ref",
            "proposal_application_ref",
            "growth_selection_artifact_ref",
            "growth_selection_application_ref",
            "study_plan_ref",
            "study_plan_hash",
            "query_plan_application_ref",
            "risk_review_application_ref",
            "provider_binding_ref",
            "preparation_provider_admission_ref",
        ):
            assert built_document[field] == document[field]
        document = built_document
    return {
        "organization": organization,
        "provider": provider,
        "lookup": lookup,
        "handoffs": handoffs,
        "handoff": document,
        "old_hypothesis": old_hypothesis,
        "old_mandate": old_mandate,
        "successor": successor,
        "new_run": new_run,
        "entry": entry,
        "stop": stop,
        "build_request": build_request,
    }


def _v3_handoff_and_provider(graph, *, request_id: str):
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    request = LiveResearchHypothesisStudyHandoffBuildRequestV3(
        **graph["build_request"].model_dump(
            mode="python",
            exclude={"schema_version", "request_id"},
        ),
        request_id=request_id,
        scheduled_rounds=(
            study_plan.scheduled_for,
            study_plan.scheduled_for + timedelta(minutes=5),
        ),
    )
    handoff = build_live_research_hypothesis_study_handoff_v3(request=request)
    plan = handoff.canonical_study_provider_plan
    provider = CninfoCanonicalSearchProviderV1(
        lookup=graph["lookup"],
        source_locator_hmac_key=LOCATOR_KEY,
        response_receipt_hmac_key=SEARCH_RECEIPT_KEY,
        response_receipt_key_id=plan.response_receipt_key_id,
        response_receipt_key_version=plan.response_receipt_key_version,
        terms_content_hash=plan.terms_content_hash,
        network_policy_hash=plan.network_policy_hash,
        locator_handoff_sink=graph["handoffs"].extend,
        regions=plan.geographic_regions,
    )
    return request, handoff, provider


def _v4_handoff_and_provider(graph, *, request_id: str):
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    request = LiveResearchHypothesisStudyHandoffBuildRequestV4(
        **graph["build_request"].model_dump(
            mode="python",
            exclude={"schema_version", "request_id"},
        ),
        request_id=request_id,
        scheduled_rounds=(
            study_plan.scheduled_for,
            study_plan.scheduled_for + timedelta(minutes=5),
        ),
    )
    handoff = build_live_research_hypothesis_study_handoff_v4(request=request)
    plan = handoff.canonical_study_provider_plan
    provider = CninfoCanonicalSearchProviderV1(
        lookup=graph["lookup"],
        source_locator_hmac_key=LOCATOR_KEY,
        response_receipt_hmac_key=SEARCH_RECEIPT_KEY,
        response_receipt_key_id=plan.response_receipt_key_id,
        response_receipt_key_version=plan.response_receipt_key_version,
        terms_content_hash=plan.terms_content_hash,
        network_policy_hash=plan.network_policy_hash,
        locator_handoff_sink=graph["handoffs"].extend,
        regions=plan.geographic_regions,
    )
    return request, handoff, provider


def test_v4_freezes_four_hour_evidence_page_window_without_changing_v3(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-v4-page-window",
        official_virtual=True,
    )
    _v3_request, legacy_handoff, _legacy_provider = _v3_handoff_and_provider(
        graph,
        request_id="hypothesis-study-v3-legacy-window",
    )
    _request, handoff, provider = _v4_handoff_and_provider(
        graph,
        request_id="hypothesis-study-v4-page-window",
    )
    assert legacy_handoff.study_expires_at == (legacy_handoff.scheduled_for + timedelta(hours=1))
    assert legacy_handoff.schema_version.endswith("handoff.v3")
    assert handoff.study_expires_at == (
        handoff.scheduled_for + LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
    )
    assert handoff.schema_version.endswith("handoff.v4")
    # A positive evidence-processing delay still leaves the private-page
    # service's strict one-hour minimum validity intact.
    page_case_created_at = handoff.scheduled_for + timedelta(hours=2, minutes=30)
    assert handoff.study_expires_at >= page_case_created_at + timedelta(hours=1)
    try:
        result = prepare_live_research_hypothesis_study_v4(
            handoff=handoff,
            provider=provider,
        )
    finally:
        graph["lookup"].close()

    study = LiveShadowStudy.objects.get(id=result.study_ref.removeprefix("live-shadow-study:"))
    assert study.expires_at == handoff.study_expires_at
    assert result.provider_call_count == result.source_fetch_count == 0
    assert result.customer_side_effect_count == result.external_write_count == 0


def test_v4_rejects_provider_authority_shorter_than_full_page_window(
    monkeypatch,
    settings,
) -> None:
    monkeypatch.setattr(
        "growth_runtime.live_research_team_django_port."
        "LIVE_RESEARCH_OFFICIAL_PROVIDER_AUTHORITY_WINDOW_V2",
        timedelta(hours=3),
    )
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-v4-short-provider-window",
        official_virtual=True,
    )
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    request = LiveResearchHypothesisStudyHandoffBuildRequestV4(
        **graph["build_request"].model_dump(
            mode="python",
            exclude={"schema_version", "request_id"},
        ),
        request_id="hypothesis-study-v4-short-provider-window",
        scheduled_rounds=(
            study_plan.scheduled_for,
            study_plan.scheduled_for + timedelta(minutes=5),
        ),
    )
    counts_before = (
        ProductMarketHypothesis.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    )
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="LIVE_HYPOTHESIS_STUDY_BUILD_EVIDENCE_PAGE_WINDOW_INSUFFICIENT",
        ):
            build_live_research_hypothesis_study_handoff_v4(request=request)
    finally:
        graph["lookup"].close()
    assert (
        ProductMarketHypothesis.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    ) == counts_before


def test_no_result_successor_reuses_same_active_lineage_without_mutating_predecessor(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-no-result-successor",
        official_virtual=True,
    )
    base_build_request, base_handoff, provider = _v3_handoff_and_provider(
        graph,
        request_id="hypothesis-study-no-result-base",
    )
    base_build_request = base_build_request.model_copy(
        update={
            "exact_preparation_receipt_hash": (base_handoff.exact_preparation_receipt_hash),
            "study_variant_id": base_handoff.study_variant_id,
            "study_plan_ref": base_handoff.study_plan_ref,
            "study_plan_hash": base_handoff.study_plan_hash,
        }
    )
    base_result = prepare_live_research_hypothesis_study_v3(
        handoff=base_handoff,
        provider=provider,
    )

    predecessor = LiveShadowStudy.objects.get(
        id=base_result.study_ref.removeprefix("live-shadow-study:")
    )
    run = start_production_search_run(
        organization_id=graph["organization"].id,
        study_id=predecessor.id,
        round_number=1,
        scheduled_for=predecessor.admitted_at,
    )
    attempt = reserve_search_attempt(
        organization_id=graph["organization"].id,
        search_run_id=run.id,
        reservation_key=f"no-result-successor:{run.id}:attempt:1",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=0,
        quota_window_start=predecessor.admitted_at.replace(second=0, microsecond=0),
        quota_window_end=(
            predecessor.admitted_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
        ),
        quota_request_limit=10,
        quota_cost_limit_micros=0,
        reserved_at=predecessor.admitted_at,
    )
    attempt = begin_search_attempt_network(
        organization_id=graph["organization"].id,
        search_attempt_id=attempt.id,
        network_started_at=predecessor.admitted_at,
    )
    result_document = _signed_result_page_document(
        attempt=attempt,
        observations=(),
        captured_at=predecessor.admitted_at,
        next_cursor=None,
    )

    class EmptyReceiptVerifier:
        @staticmethod
        def capabilities():
            return provider.capabilities()

        @staticmethod
        def verify_search_receipt(_page):
            return True

    page = commit_search_page_receipt(
        organization_id=graph["organization"].id,
        search_attempt_id=attempt.id,
        result_page=result_document,
        receipt_verifier=EmptyReceiptVerifier(),
        actual_cost_micros=0,
    )
    run = complete_search_run(
        organization_id=graph["organization"].id,
        search_run_id=run.id,
        completed_at=predecessor.admitted_at,
    )
    predecessor_admission = SearchProviderAdmission.objects.get(
        provider_binding=predecessor.search_provider_binding,
        admission_key=base_handoff.study_admission_key,
    )
    SearchAttempt.objects.filter(id=attempt.id).update(
        operation_key=f"canonical-search:{run.id}:page:1:attempt:1",
        provider_admission=predecessor_admission,
        reservation_expires_at=predecessor.admitted_at + timedelta(seconds=30),
        ledger_completed_at=predecessor.admitted_at,
    )
    attempt.refresh_from_db()
    assert run.status == SearchRunStatus.COMPLETED
    assert run.candidate_count == page.candidate_count == 0
    assert run.output_cursor is None and page.next_cursor is None
    predecessor_snapshot = (
        predecessor.expires_at,
        predecessor.research_scope_hash,
        predecessor.schedule_hash,
        predecessor.multiround_authority_hash,
    )

    checked_at = predecessor.expires_at + timedelta(seconds=1)
    clock = [checked_at]
    monkeypatch.setattr(
        "growth_runtime.live_research_hypothesis_study_preparation._database_now",
        lambda: clock[0],
    )
    build_request = LiveResearchNoResultSuccessorBuildRequestV1(
        base_build_request=base_build_request,
        predecessor_study_id=predecessor.id,
        predecessor_search_run_id=run.id,
        predecessor_search_attempt_id=attempt.id,
        predecessor_page_receipt_id=page.id,
        scheduled_rounds=(checked_at, checked_at + timedelta(minutes=5)),
    )
    wrong_admission = issue_search_provider_admission(
        organization_id=graph["organization"].id,
        provider_binding_id=predecessor.search_provider_binding_id,
        admission_key=f"wrong-no-result-admission:{predecessor.id}",
        issuer_id="wrong-no-result-test-v1",
        expires_at=predecessor.expires_at,
        request_limit_per_minute=1,
        cost_limit_micros_per_minute=0,
        max_cost_micros_per_request=0,
        reservation_ttl_seconds=30,
    )
    SearchAttempt.objects.filter(id=attempt.id).update(provider_admission=wrong_admission)
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_LINEAGE_DRIFT",
    ):
        build_live_research_no_result_successor_study_v1(request=build_request)
    SearchAttempt.objects.filter(id=attempt.id).update(provider_admission=predecessor_admission)
    attempt.refresh_from_db()
    downstream = LiveShadowStrategyDecision.objects.create(
        organization=graph["organization"],
        study=predecessor,
        search_run=run,
        round_number=1,
        action="INCONCLUSIVE",
        reason_codes=["EMPTY_RESULT"],
        decision_input_document={},
        decision_input_hash=canonical_sha256({}),
        decision_document={},
        decision_hash=canonical_sha256({}),
        evaluated_at=checked_at,
    )
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_PREDECESSOR_NOT_EMPTY_TERMINAL",
    ):
        build_live_research_no_result_successor_study_v1(request=build_request)
    downstream.delete()
    handoff = build_live_research_no_result_successor_study_v1(request=build_request)
    phone_like_digest = "13800138000" + ("a" * 53)
    assert not contains_personal_data_in_identifier(
        f"cninfo-no-result-study:{predecessor.id}:{phone_like_digest}"
    )
    assert contains_personal_data_in_identifier(
        f"cninfo-no-result-study:{predecessor.id}:13800138000"
    )
    clock[0] = checked_at + timedelta(seconds=1)
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_SCHEDULE_INVALID",
    ):
        prepare_live_research_no_result_successor_study_v1(
            handoff=handoff,
            provider=provider,
        )
    clock[0] = checked_at
    first = prepare_live_research_no_result_successor_study_v1(
        handoff=handoff,
        provider=provider,
    )
    clock[0] = handoff.study_expires_at + timedelta(seconds=1)
    counts_after_commit = (
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
    )

    def forbidden_replay_clock() -> None:
        raise AssertionError("committed replay must not read or advance the DB clock")

    monkeypatch.setattr(
        "growth_runtime.live_research_hypothesis_study_preparation._database_now",
        forbidden_replay_clock,
    )
    rebuilt_after_expiry = build_live_research_no_result_successor_study_v1(request=build_request)
    assert rebuilt_after_expiry == handoff
    replay = prepare_live_research_no_result_successor_study_v1(
        handoff=rebuilt_after_expiry,
        provider=provider,
    )

    @contextmanager
    def loaded_provider(**_kwargs):
        yield SimpleNamespace(provider=provider)

    monkeypatch.setattr(
        "growth_runtime.management.commands."
        "prepare_live_research_no_result_successor_study."
        "load_cninfo_canonical_search_v1",
        loaded_provider,
    )
    command_output = StringIO()
    command_args = [
        "--organization-id",
        str(build_request.base_build_request.organization_id),
        "--actor-id",
        str(build_request.base_build_request.actor_id),
        "--research-team-run-id",
        str(build_request.base_build_request.research_team_run_id),
        "--predecessor-hypothesis-id",
        str(build_request.base_build_request.predecessor_hypothesis_id),
    ]
    for item in build_request.base_build_request.stop_command_ids:
        command_args.extend(("--stop-command-id", str(item)))
    command_args.extend(
        (
            "--preparation-receipt-hash",
            handoff.exact_preparation_receipt_hash,
            "--study-variant-id",
            handoff.study_variant_id,
            "--study-plan-ref",
            handoff.study_plan_ref,
            "--study-plan-hash",
            handoff.study_plan_hash,
            "--base-request-id",
            build_request.base_build_request.request_id,
        )
    )
    for item in build_request.base_build_request.scheduled_rounds:
        command_args.extend(("--base-scheduled-round", item.isoformat()))
    command_args.extend(
        (
            "--predecessor-study-id",
            str(build_request.predecessor_study_id),
            "--predecessor-search-run-id",
            str(build_request.predecessor_search_run_id),
            "--predecessor-search-attempt-id",
            str(build_request.predecessor_search_attempt_id),
            "--predecessor-page-receipt-id",
            str(build_request.predecessor_page_receipt_id),
        )
    )
    for item in build_request.scheduled_rounds:
        command_args.extend(("--scheduled-round", item.isoformat()))
    command_args.append("--execute-approved-preparation")
    call_command(
        "prepare_live_research_no_result_successor_study",
        *command_args,
        stdout=command_output,
    )
    assert '"provider_call_count": 0' in command_output.getvalue()
    assert (
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
    ) == counts_after_commit
    successor = LiveShadowStudy.objects.get(id=first.study_ref.removeprefix("live-shadow-study:"))
    successor_admission = SearchProviderAdmission.objects.get(
        provider_binding=successor.search_provider_binding,
        admission_key=handoff.study_admission_key,
    )
    original_admission_document = deepcopy(successor_admission.admission_document)
    tampered_admission_document = {
        **original_admission_document,
        "cost_limit_micros_per_minute": 1,
    }
    SearchProviderAdmission.objects.filter(id=successor_admission.id).update(
        cost_limit_micros_per_minute=1,
        admission_document=tampered_admission_document,
        admission_hash=canonical_sha256(tampered_admission_document),
    )
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_CONFLICT",
    ):
        check_live_research_no_result_successor_study_v1(
            handoff=handoff,
            provider=provider,
        )
    SearchProviderAdmission.objects.filter(id=successor_admission.id).update(
        cost_limit_micros_per_minute=0,
        admission_document=original_admission_document,
        admission_hash=canonical_sha256(original_admission_document),
    )
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_CONFLICT",
    ):
        build_live_research_no_result_successor_study_v1(
            request=build_request.model_copy(
                update={
                    "scheduled_rounds": (
                        handoff.scheduled_rounds[0] + timedelta(minutes=1),
                        handoff.scheduled_rounds[1] + timedelta(minutes=1),
                    )
                }
            )
        )

    altered_outer = handoff.model_dump(mode="json")
    altered_outer["product_snapshot_ref"] = f"product-snapshot:{'f' * 32}"
    altered_outer["handoff_hash"] = canonical_sha256(
        {key: value for key, value in altered_outer.items() if key != "handoff_hash"}
    )
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_INVALID",
    ):
        prepare_live_research_no_result_successor_study_v1(
            handoff=altered_outer,
            provider=provider,
        )

    different_key = handoff.model_dump(mode="json")
    different_key["study_key"] = f"{handoff.study_key}f"
    different_key["study_admission_key"] = f"{handoff.study_admission_key}f"
    different_key["study_schedule_extension"]["authority_ref"] = (
        f"{handoff.study_schedule_extension.authority_ref}f"
    )
    different_key["study_schedule_extension"]["extension_hash"] = canonical_sha256(
        {
            key: value
            for key, value in different_key["study_schedule_extension"].items()
            if key != "extension_hash"
        }
    )
    different_key["handoff_hash"] = canonical_sha256(
        {key: value for key, value in different_key.items() if key != "handoff_hash"}
    )
    with pytest.raises(
        LiveResearchHypothesisStudyPreparationError,
        match="LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_INVALID",
    ):
        prepare_live_research_no_result_successor_study_v1(
            handoff=different_key,
            provider=provider,
        )

    monkeypatch.setattr(
        "market_research.services._database_now",
        lambda: successor.admitted_at,
    )
    monkeypatch.setattr(
        "market_research.services.timezone.now",
        lambda: successor.admitted_at,
    )
    scope_v2_run = start_production_search_run(
        organization_id=graph["organization"].id,
        study_id=successor.id,
        round_number=1,
        scheduled_for=successor.admitted_at,
    )
    scope_v2_attempt = reserve_search_attempt(
        organization_id=graph["organization"].id,
        search_run_id=scope_v2_run.id,
        reservation_key=f"scope-v2-retry:{scope_v2_run.id}:attempt:1",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=0,
        quota_window_start=successor.admitted_at.replace(second=0, microsecond=0),
        quota_window_end=(
            successor.admitted_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
        ),
        quota_request_limit=1,
        quota_cost_limit_micros=0,
        reserved_at=successor.admitted_at,
    )
    scope_v2_attempt = begin_search_attempt_network(
        organization_id=graph["organization"].id,
        search_attempt_id=scope_v2_attempt.id,
        network_started_at=successor.admitted_at,
    )
    scope_v2_page = commit_search_page_receipt(
        organization_id=graph["organization"].id,
        search_attempt_id=scope_v2_attempt.id,
        result_page=_signed_result_page_document(
            attempt=scope_v2_attempt,
            observations=(),
            captured_at=successor.admitted_at,
            next_cursor=None,
        ),
        receipt_verifier=EmptyReceiptVerifier(),
        actual_cost_micros=0,
    )
    scope_v2_run = complete_search_run(
        organization_id=graph["organization"].id,
        search_run_id=scope_v2_run.id,
        completed_at=successor.admitted_at,
    )
    SearchAttempt.objects.filter(id=scope_v2_attempt.id).update(
        operation_key=f"canonical-search:{scope_v2_run.id}:page:1:attempt:1",
        provider_admission=successor_admission,
        reservation_expires_at=successor.admitted_at + timedelta(seconds=30),
        ledger_completed_at=successor.admitted_at,
    )
    scope_v2_attempt.refresh_from_db()
    retry_checked_at = successor.expires_at + timedelta(seconds=1)
    monkeypatch.setattr(
        "growth_runtime.live_research_hypothesis_study_preparation._database_now",
        lambda: retry_checked_at,
    )
    retry_request = LiveResearchNoResultSuccessorBuildRequestV1(
        base_build_request=handoff.base_build_request,
        predecessor_study_id=successor.id,
        predecessor_search_run_id=scope_v2_run.id,
        predecessor_search_attempt_id=scope_v2_attempt.id,
        predecessor_page_receipt_id=scope_v2_page.id,
        scheduled_rounds=(
            retry_checked_at,
            retry_checked_at + timedelta(minutes=5),
        ),
    )
    retry_handoff = build_live_research_no_result_successor_study_v1(request=retry_request)
    retry_result = prepare_live_research_no_result_successor_study_v1(
        handoff=retry_handoff,
        provider=provider,
    )
    retry_study = LiveShadowStudy.objects.get(
        id=retry_result.study_ref.removeprefix("live-shadow-study:")
    )
    assert retry_handoff.study_key != handoff.study_key
    assert retry_handoff.predecessor_study_ref == f"live-shadow-study:{successor.id}"
    assert retry_study.research_scope_document["schema_version"] == (
        "live-shadow-research-scope-v2"
    )
    assert SearchRun.objects.filter(study__mandate=successor.mandate).count() == 2

    predecessor.refresh_from_db()
    successor = LiveShadowStudy.objects.get(id=first.study_ref.removeprefix("live-shadow-study:"))
    assert replay.as_document() == first.as_document()
    assert successor.id != predecessor.id
    assert successor.mandate_id == predecessor.mandate_id
    assert successor.runtime_binding_id == predecessor.runtime_binding_id
    assert successor.product_market_hypothesis_id == (predecessor.product_market_hypothesis_id)
    assert successor.research_scope_document["schema_version"] == ("live-shadow-research-scope-v2")
    assert successor.expires_at == checked_at + timedelta(hours=4)
    assert (
        predecessor.expires_at,
        predecessor.research_scope_hash,
        predecessor.schedule_hash,
        predecessor.multiround_authority_hash,
    ) == predecessor_snapshot
    assert SearchRun.objects.filter(study=successor).count() == 1
    assert first.provider_call_count == first.source_fetch_count == 0
    assert first.customer_side_effect_count == first.external_write_count == 0
    graph["lookup"].close()


def test_v3_virtual_official_preparation_materializes_distinct_canonical_study_and_replays(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-v3-official",
        official_virtual=True,
    )
    _request, handoff, provider = _v3_handoff_and_provider(
        graph,
        request_id="hypothesis-study-v3-official",
    )
    binding_count = SearchProviderBinding.objects.filter(organization=graph["organization"]).count()
    admission_count = SearchProviderAdmission.objects.filter(
        organization=graph["organization"]
    ).count()
    try:
        first = prepare_live_research_hypothesis_study_v3(
            handoff=handoff,
            provider=provider,
        )
        replay = prepare_live_research_hypothesis_study_v3(
            handoff=handoff,
            provider=provider,
        )
    finally:
        graph["lookup"].close()

    study = LiveShadowStudy.objects.select_related("search_provider_binding").get(
        id=first.study_ref.removeprefix("live-shadow-study:")
    )
    actual_binding_ref = f"search-provider-binding:{study.search_provider_binding_id}"
    assert handoff.provider_binding_ref.startswith("official-provider-binding:")
    assert handoff.preparation_provider_admission_ref.startswith("official-provider-admission:")
    assert actual_binding_ref != handoff.provider_binding_ref
    assert study.multiround_authority_document["schema_version"] == (
        "showra.growth.live-research-study-schedule-extension.v2"
    )
    assert study.multiround_authority_document["provider_binding_ref"] == actual_binding_ref
    assert study.planned_round_count == 2
    assert study.lineage_state == "BOUND"
    assert replay.as_document() == first.as_document()
    assert (
        SearchProviderBinding.objects.filter(organization=graph["organization"]).count()
        == binding_count + 1
    )
    assert (
        SearchProviderAdmission.objects.filter(organization=graph["organization"]).count()
        == admission_count + 1
    )
    assert (
        ProductMarketHypothesis.objects.filter(
            mandate=graph["successor"],
            status=ProductMarketHypothesisStatus.SELECTED,
        ).count()
        == 1
    )
    assert not SearchRun.objects.filter(organization=graph["organization"]).exists()
    assert first.provider_call_count == first.source_fetch_count == 0
    assert first.customer_side_effect_count == first.external_write_count == 0


def test_v3_self_rehashed_window_drift_fails_before_any_materialization(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-v3-window-drift",
        official_virtual=True,
    )
    _request, handoff, provider = _v3_handoff_and_provider(
        graph,
        request_id="hypothesis-study-v3-window-drift",
    )
    document = handoff.model_dump(mode="json")
    drifted_admitted_at = handoff.study_admitted_at - timedelta(minutes=1)
    plan = document["canonical_study_provider_plan"]
    plan["binding_admitted_at"] = _zulu(drifted_admitted_at)
    plan.pop("plan_hash")
    plan["plan_hash"] = canonical_sha256(plan)
    extension = document["study_schedule_extension"]
    extension["canonical_study_provider_plan_hash"] = plan["plan_hash"]
    extension.pop("extension_hash")
    extension["extension_hash"] = canonical_sha256(extension)
    document["study_admitted_at"] = _zulu(drifted_admitted_at)
    document.pop("handoff_hash")
    document["handoff_hash"] = canonical_sha256(document)
    drifted = LiveResearchHypothesisStudyHandoffV3.model_validate(document)
    counts_before = (
        ProductMarketHypothesis.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    )
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="LIVE_HYPOTHESIS_STUDY_CANONICAL_PROVIDER_PLAN_DRIFT",
        ):
            prepare_live_research_hypothesis_study_v3(
                handoff=drifted,
                provider=provider,
            )
    finally:
        graph["lookup"].close()

    assert (
        ProductMarketHypothesis.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    ) == counts_before
    graph["old_hypothesis"].refresh_from_db()
    assert graph["old_hypothesis"].status == ProductMarketHypothesisStatus.SELECTED


def test_v3_post_create_validation_failure_rolls_back_the_whole_handoff(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(
        monkeypatch,
        settings,
        "hypothesis-study-v3-atomic-rollback",
        official_virtual=True,
    )
    _request, handoff, provider = _v3_handoff_and_provider(
        graph,
        request_id="hypothesis-study-v3-atomic-rollback",
    )
    counts_before = (
        ProductMarketHypothesis.objects.count(),
        ArtifactApplication.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    )

    def fail_after_create(**_kwargs):
        raise LiveResearchHypothesisStudyPreparationError(
            "FOCUSED_POST_CREATE_FAILURE",
            "prove the outer transaction rolls back every materialized row",
        )

    monkeypatch.setattr(
        "growth_runtime.live_research_hypothesis_study_preparation._assert_study_result",
        fail_after_create,
    )
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="FOCUSED_POST_CREATE_FAILURE",
        ):
            prepare_live_research_hypothesis_study_v3(
                handoff=handoff,
                provider=provider,
            )
    finally:
        graph["lookup"].close()

    assert (
        ProductMarketHypothesis.objects.count(),
        ArtifactApplication.objects.count(),
        LiveShadowStudy.objects.count(),
        SearchProviderBinding.objects.count(),
        SearchProviderAdmission.objects.count(),
        AuditEvent.objects.count(),
    ) == counts_before
    graph["old_hypothesis"].refresh_from_db()
    assert graph["old_hypothesis"].status == ProductMarketHypothesisStatus.SELECTED
    assert not ProductMarketHypothesis.objects.filter(mandate=graph["successor"]).exists()


def test_exact_cutover_retires_only_old_lineage_selects_new_hypothesis_and_replays(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-success")
    try:
        first = prepare_live_research_hypothesis_study_v1(
            handoff=graph["handoff"],
            provider=graph["provider"],
        )
        rebuilt_after_retirement = build_live_research_hypothesis_study_handoff_v1(
            request=graph["build_request"]
        )
        replay = prepare_live_research_hypothesis_study_v1(
            handoff=graph["handoff"],
            provider=graph["provider"],
        )
    finally:
        graph["lookup"].close()

    graph["old_hypothesis"].refresh_from_db()
    new_hypothesis = ProductMarketHypothesis.objects.get(
        mandate=graph["successor"],
        status=ProductMarketHypothesisStatus.SELECTED,
    )
    study = LiveShadowStudy.objects.get(id=first.study_ref.removeprefix("live-shadow-study:"))
    assert rebuilt_after_retirement.model_dump(mode="json") == graph["handoff"]
    assert replay.as_document() == first.as_document()
    assert graph["old_hypothesis"].status == ProductMarketHypothesisStatus.STALE
    assert "MANDATE_SUPERSEDED" in graph["old_hypothesis"].stale_reason_codes
    assert first.retired_hypothesis_ref == (
        f"product-market-hypothesis:{graph['old_hypothesis'].id}"
    )
    assert first.hypothesis_ref == f"product-market-hypothesis:{new_hypothesis.id}"
    assert study.product_market_hypothesis_id == new_hypothesis.id
    assert study.lineage_state == "BOUND"
    assert study.budget_limit_micros == 0
    assert first.provider_call_count == first.model_request_count == 0
    assert first.source_fetch_count == first.customer_side_effect_count == 0
    assert graph["handoffs"] == []
    assert (
        AuditEvent.objects.filter(
            organization=graph["organization"],
            action=LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
            entity_id=graph["old_hypothesis"].id,
        ).count()
        == 1
    )
    assert not SearchRun.objects.filter(organization=graph["organization"]).exists()
    assert not SearchAttempt.objects.filter(organization=graph["organization"]).exists()
    assert not SearchPageReceipt.objects.filter(organization=graph["organization"]).exists()
    assert not SearchCandidateObservation.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_v2_freezes_exactly_two_rounds_and_reconstructs_multiround_authority(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-v2-success")
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    scheduled_rounds = (
        study_plan.scheduled_for,
        study_plan.scheduled_for + timedelta(minutes=5),
    )
    base_request = graph["build_request"].model_dump(
        mode="python",
        exclude={"schema_version", "request_id"},
    )
    request = LiveResearchHypothesisStudyHandoffBuildRequestV2(
        **base_request,
        request_id="hypothesis-study-v2-success",
        scheduled_rounds=scheduled_rounds,
    )
    handoff = build_live_research_hypothesis_study_handoff_v2(request=request)
    try:
        result = prepare_live_research_hypothesis_study_v2(
            handoff=handoff,
            provider=graph["provider"],
        )
    finally:
        graph["lookup"].close()

    study = LiveShadowStudy.objects.get(id=result.study_ref.removeprefix("live-shadow-study:"))
    extension = handoff.study_schedule_extension
    assert study.planned_round_count == 2
    assert [item["round_number"] for item in study.schedule_document["rounds"]] == [1, 2]
    assert study.multiround_authority_document == extension.model_dump(
        mode="json",
        exclude={"extension_hash"},
    )
    assert study.multiround_authority_hash == extension.extension_hash
    assert extension.product_snapshot_hash == study.product_snapshot_hash.removeprefix("sha256:")
    assert extension.scheduled_rounds == scheduled_rounds
    assert result.search_run_write_count == result.provider_call_count == 0


def test_v1_entry_point_cannot_expand_a_v2_handoff(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-v1-no-expand")
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    request = LiveResearchHypothesisStudyHandoffBuildRequestV2(
        **graph["build_request"].model_dump(
            mode="python",
            exclude={"schema_version", "request_id"},
        ),
        request_id="hypothesis-study-v1-no-expand",
        scheduled_rounds=(
            study_plan.scheduled_for,
            study_plan.scheduled_for + timedelta(minutes=5),
        ),
    )
    handoff = build_live_research_hypothesis_study_handoff_v2(request=request)
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="LIVE_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_MISMATCH",
        ):
            prepare_live_research_hypothesis_study_v1(
                handoff=handoff,
                provider=graph["provider"],
            )
    finally:
        graph["lookup"].close()
    assert not LiveShadowStudy.objects.filter(mandate=graph["successor"]).exists()


def test_v2_rejects_self_rehashed_extension_provenance_not_in_exact_plan(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-v2-provenance")
    study_plan = graph["entry"].preparation_receipt.variant_plans[0].study_plan
    build_request = LiveResearchHypothesisStudyHandoffBuildRequestV2(
        **graph["build_request"].model_dump(
            mode="python",
            exclude={"schema_version", "request_id"},
        ),
        request_id="hypothesis-study-v2-provenance",
        scheduled_rounds=(
            study_plan.scheduled_for,
            study_plan.scheduled_for + timedelta(minutes=5),
        ),
    )
    handoff = build_live_research_hypothesis_study_handoff_v2(request=build_request).model_dump(
        mode="json"
    )
    try:
        for field_name, replacement in (
            ("query_plan_ref", "query-plan:tampered-authority"),
            ("query_plan_hash", "f" * 64),
            ("query_plan_application_service_version", "tampered-query-service-v1"),
            ("query_plan_application_policy_version", "tampered-query-policy-v1"),
            ("risk_review_application_service_version", "tampered-risk-service-v1"),
            ("risk_review_application_policy_version", "tampered-risk-policy-v1"),
        ):
            tampered = deepcopy(handoff)
            extension = tampered["study_schedule_extension"]
            extension[field_name] = replacement
            extension["extension_hash"] = canonical_sha256(
                {key: value for key, value in extension.items() if key != "extension_hash"}
            )
            tampered["handoff_hash"] = canonical_sha256(
                {key: value for key, value in tampered.items() if key != "handoff_hash"}
            )
            with pytest.raises(
                LiveResearchHypothesisStudyPreparationError,
                match="LIVE_HYPOTHESIS_STUDY_HANDOFF_MISMATCH",
            ):
                prepare_live_research_hypothesis_study_v2(
                    handoff=tampered,
                    provider=graph["provider"],
                )
    finally:
        graph["lookup"].close()

    assert not ProductMarketHypothesis.objects.filter(mandate=graph["successor"]).exists()
    assert not LiveShadowStudy.objects.filter(mandate=graph["successor"]).exists()


def test_missing_applied_stop_proof_blocks_before_retirement_or_new_writes(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-stop-conflict")
    stop_ref = graph["handoff"]["superseded_lineage"]["runtime_stop_proofs"][0]["stop_command_ref"]
    RuntimeCommand.objects.filter(id=stop_ref.removeprefix("runtime-command:")).update(
        status=RuntimeCommandStatus.DELIVERED,
        applied_at=None,
    )
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="LIVE_HYPOTHESIS_RETIREMENT_STOP_PROOF_INVALID",
        ):
            prepare_live_research_hypothesis_study_v1(
                handoff=graph["handoff"],
                provider=graph["provider"],
            )
    finally:
        graph["lookup"].close()

    graph["old_hypothesis"].refresh_from_db()
    assert graph["old_hypothesis"].status == ProductMarketHypothesisStatus.SELECTED
    assert not ProductMarketHypothesis.objects.filter(mandate=graph["successor"]).exists()
    assert not LiveShadowStudy.objects.filter(mandate=graph["successor"]).exists()
    assert not AuditEvent.objects.filter(
        action=LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
        entity_id=graph["old_hypothesis"].id,
    ).exists()


def test_study_failure_rolls_back_retirement_audit_and_new_hypothesis(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-rollback")

    def fail_after_hypothesis(**_kwargs):
        raise CninfoCanonicalPreparationConflict("FOCUSED_STUDY_FAILURE")

    monkeypatch.setattr(
        "growth_runtime.live_research_hypothesis_study_preparation."
        "prepare_cninfo_canonical_search_study_v1",
        fail_after_hypothesis,
    )
    preexisting_applications = ArtifactApplication.objects.filter(
        organization=graph["organization"]
    ).count()
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="FOCUSED_STUDY_FAILURE",
        ):
            prepare_live_research_hypothesis_study_v1(
                handoff=graph["handoff"],
                provider=graph["provider"],
            )
    finally:
        graph["lookup"].close()

    graph["old_hypothesis"].refresh_from_db()
    graph["new_run"].refresh_from_db()
    assert graph["old_hypothesis"].status == ProductMarketHypothesisStatus.SELECTED
    assert not ProductMarketHypothesis.objects.filter(mandate=graph["successor"]).exists()
    assert not LiveShadowStudy.objects.filter(mandate=graph["successor"]).exists()
    assert not AuditEvent.objects.filter(
        action=LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
        entity_id=graph["old_hypothesis"].id,
    ).exists()
    assert (
        ArtifactApplication.objects.filter(organization=graph["organization"]).count()
        == preexisting_applications
    )
    assert "live_research_hypothesis_materializations_v1" not in graph["new_run"].usage


def test_handoff_hash_closes_every_explicit_artifact_application_and_study_ref(
    monkeypatch,
    settings,
) -> None:
    graph = _graph(monkeypatch, settings, "hypothesis-study-tamper")
    tampered = dict(graph["handoff"])
    tampered["query_plan_application_hash"] = "f" * 64
    tampered["handoff_hash"] = canonical_sha256(
        {key: value for key, value in tampered.items() if key != "handoff_hash"}
    )
    try:
        with pytest.raises(
            LiveResearchHypothesisStudyPreparationError,
            match="LIVE_HYPOTHESIS_STUDY_HANDOFF_MISMATCH",
        ):
            prepare_live_research_hypothesis_study_v1(
                handoff=tampered,
                provider=graph["provider"],
            )
    finally:
        graph["lookup"].close()
    assert not ProductMarketHypothesis.objects.filter(mandate=graph["successor"]).exists()
    assert not LiveShadowStudy.objects.filter(mandate=graph["successor"]).exists()
