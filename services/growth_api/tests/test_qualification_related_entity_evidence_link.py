from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from pydantic_ai import UsageLimits
from pydantic_ai.models.function import FunctionModel

from growth_runtime import tasks as growth_tasks
from growth_runtime.canonical_direct_review_source_verifier_agents import (
    _canonical_direct_review_regression_model,
    canonical_direct_review_source_verifier_agent_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_django_port import (
    finalize_canonical_direct_review_run_v1,
    load_canonical_direct_review_agent_input_v1,
    persist_canonical_direct_review_proposal_v1,
    prepare_canonical_direct_review_source_verifier_run_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_preflight import (
    preflight_canonical_direct_review_start_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewFinalizeRequestV1,
    CanonicalDirectReviewModelUsageV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewRunResultV1,
    canonical_direct_review_runtime_hash_v1,
)
from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageProposalWriteV1,
    hydrate_controlled_private_page_proposal_v1,
)
from growth_runtime.controlled_private_page_receipt_operations import (
    ControlledPrivatePageReceiptOperationError,
    inspect_direct_review_completion_v1,
)
from growth_runtime.live_page_content_contracts import (
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_research_official_document_authority import (
    resolve_controlled_private_page_authority_v1,
)
from journeys.canonical_account_supplements import (
    CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2,
    project_canonical_supplement_evidence_review,
)
from journeys.canonical_direct_review_application import (
    apply_canonical_direct_review_decision,
    build_canonical_direct_review_decision_handoff_v1,
)
from journeys.canonical_evidence_review_preparation import (
    build_canonical_evidence_review_supplement_handoff_v1,
    prepare_canonical_evidence_review_supplement,
)
from journeys.controlled_private_page_content_services import (
    load_accepted_controlled_private_page_content_plan,
    load_controlled_private_page_content_input,
    persist_controlled_private_page_content_plan,
    prepare_controlled_private_page_content_run,
)
from journeys.controlled_private_page_services import (
    close_controlled_private_page_preview,
    drain_controlled_private_page_disable_outbox,
    materialize_controlled_private_page,
    prepare_controlled_private_page_case,
)
from journeys.models import (
    CanonicalAccountQualificationSupplement,
    ControlledPrivatePageCase,
)
from market_research import services as market_research_services
from market_research.jiangsu_official_registry_orchestration import (
    run_jiangsu_official_registry_from_identifier_receipt_v1,
)
from market_research.jiangsu_registry_identifier_orchestration import (
    run_jiangsu_registry_identifier_discovery_v1,
)
from market_research.jiangsu_registry_identity_orchestration import (
    apply_jiangsu_registry_identity_from_receipt_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    JiangsuOfficialRegistryAttempt,
    QualificationEvidenceLink,
    QualificationPredicate,
    QualificationRelatedEntityEvidenceLink,
    RelatedTargetDiscoveryAttempt,
    SearchCandidateObservation,
)
from market_research.related_target_discovery_orchestration import (
    execute_related_target_discovery_v1,
)
from market_research.services import _database_now
from providers.contracts import canonical_sha256
from providers.jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
)
from team_runtime.models import AgentArtifact, ArtifactApplication, TeamRun, TeamWorkItem
from tests.test_cninfo_canonical_orchestration import _environment
from tests.test_controlled_private_page_services import _RecordingControlledPageProvider
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)
from tests.test_related_target_discovery_exact_operation import (
    _committed_observation,
    _target_transport,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)

TARGET_LEGAL_NAME = "示例液压股份有限公司"
TARGET_USCC = "91320400773797680R"
TARGET_DOMAIN = "www.example-hydraulic.test"


def _registry_environment() -> dict[str, str]:
    return {
        **_environment(),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": ("qualification-related-registry-key-v1"),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": ("qualification-related-registry-key"),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION": "v1",
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY": (
            "qualification-related-identifier-key-v1"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_ID": (
            "qualification-related-identifier-key"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_VERSION": "v1",
    }


def _registry_transport(
    calls: list[httpx.Request],
    *,
    name_only: bool,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html;charset=UTF-8",
                    "set-cookie": "JSESSIONID=process-only; Path=/; HttpOnly",
                },
                content=b"<html><body>public registry</body></html>",
            )
        assert str(request.url.copy_with(query=None)) == (JIANGSU_OFFICIAL_REGISTRY_QUERY_URL)
        assert request.url.params["webQueryCondition[0].fieldQueryValue"] == TARGET_LEGAL_NAME
        if name_only:
            assert "QYZCH" not in str(request.url)
            assert "webQueryCondition[1].fieldQueryValue" not in request.url.params
        else:
            assert request.url.params["webQueryCondition[1].fieldQueryValue"] == TARGET_USCC
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=(
                "<table><tbody><tr>"
                f"<td>{TARGET_LEGAL_NAME}</td><td>{TARGET_USCC}</td>"
                "<td></td><td>在业</td></tr></tbody></table>"
            ).encode(),
        )

    return httpx.MockTransport(handler)


def _id(value: str, prefix: str) -> UUID:
    return UUID(value.removeprefix(f"{prefix}:"))


def _idempotency_key(*values: str) -> str:
    digest = hashlib.sha256(":".join(values).encode()).hexdigest()[:32]
    return f"canonical-direct-review:{digest}"


def _assert_actual_tenant_rls(*, organization_id: UUID, expected_count: int) -> None:
    table = "public.market_research_qualificationrelatedentityevidencelink"
    role = "showra_growth_live"
    with connection.cursor() as cursor:
        cursor.execute(f'GRANT SELECT ON TABLE {table} TO "{role}"')
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{role}"')
            cursor.execute("RESET showra.organization_id")
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone() == (0,)
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, false)",
                [str(uuid4())],
            )
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone() == (0,)
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, false)",
                [str(organization_id)],
            )
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone() == (expected_count,)
            cursor.execute("RESET ROLE")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
            cursor.execute("RESET showra.organization_id")
            cursor.execute(f'REVOKE SELECT ON TABLE {table} FROM "{role}"')


def _clone_related_link(
    link: QualificationRelatedEntityEvidenceLink,
    **overrides,
) -> QualificationRelatedEntityEvidenceLink:
    values = {
        field.attname: getattr(link, field.attname)
        for field in link._meta.concrete_fields
        if field.name not in {"id", "created_at", "updated_at"}
    }
    values.update(overrides)
    return QualificationRelatedEntityEvidenceLink(id=uuid4(), **values)


async def _run_source_verifier_agent(*, run_input, agent_input):
    return await canonical_direct_review_source_verifier_agent_v1.run(
        agent_input.model_dump_json(),
        usage_limits=UsageLimits(
            request_limit=1,
            tool_calls_limit=0,
            input_tokens_limit=run_input.limits.input_token_limit,
            output_tokens_limit=run_input.limits.output_token_limit,
            total_tokens_limit=run_input.limits.total_token_limit,
        ),
    )


def _run_source_verifier(preparation):
    run_input = preparation.run_input
    agent_input = load_canonical_direct_review_agent_input_v1(run_input)
    agent_result = asyncio.run(
        _run_source_verifier_agent(
            run_input=run_input,
            agent_input=agent_input,
        )
    )
    usage = agent_result.usage
    assert usage.requests == 1
    assert usage.tool_calls == 0
    model_usage = CanonicalDirectReviewModelUsageV1(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.input_tokens + usage.output_tokens,
    )
    write_body = {
        "schema_version": (
            "showra.growth.canonical-direct-review-source-verifier-proposal-write.v1"
        ),
        "run_input": run_input.model_dump(mode="json"),
        "agent_input": agent_input.model_dump(mode="json"),
        "semantic_decisions": agent_result.output.model_dump(mode="json"),
        "model_usage": model_usage.model_dump(mode="json"),
        "idempotency_key": _idempotency_key("proposal", run_input.team_run_id),
    }
    write = CanonicalDirectReviewProposalWriteV1(
        **write_body,
        write_hash=canonical_direct_review_runtime_hash_v1(write_body),
    )
    proposal = persist_canonical_direct_review_proposal_v1(write)
    result = CanonicalDirectReviewRunResultV1(
        run_input=run_input,
        proposal_receipt=proposal,
        model_usage=model_usage,
    )
    result_hash = canonical_direct_review_runtime_hash_v1(result)
    finalize_canonical_direct_review_run_v1(
        CanonicalDirectReviewFinalizeRequestV1(
            result=result,
            result_hash=result_hash,
            idempotency_key=_idempotency_key("finalize", run_input.team_run_id, result_hash),
        )
    )
    return run_input, proposal


def _full_cross_candidate_graph(tmp_path, monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("cross-candidate exact graph requires PostgreSQL broker fences")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.delenv("GROWTH_LLM_MODEL", raising=False)
    monkeypatch.delenv("GROWTH_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(
        canonical_direct_review_source_verifier_agent_v1,
        "model",
        FunctionModel(
            _canonical_direct_review_regression_model,
            model_name="showra-growth-canonical-direct-review-regression-v1",
        ),
    )

    graph, observation = _committed_observation(
        tmp_path,
        f"qualification-related-full-graph-{uuid4().hex[:8]}",
        controlled_private_page=True,
    )
    discovery_result = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport([]),
    )
    discovery = RelatedTargetDiscoveryAttempt.objects.get(
        id=discovery_result.related_target_discovery_attempt_id
    )
    target_candidate = SearchCandidateObservation.objects.get(
        id=discovery.target_candidate_observation_id
    )
    profile = CninfoIssuerProfileAttempt.objects.get(id=discovery.target_profile_attempt_id)
    identifier_calls: list[httpx.Request] = []
    identifier_execution = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=discovery.id,
        target_candidate_observation_id=target_candidate.id,
        environment=_registry_environment(),
        transport=_registry_transport(identifier_calls, name_only=True),
    )
    assert identifier_execution.result.registration_identifier == TARGET_USCC
    assert len(identifier_calls) == 2
    registry_calls: list[httpx.Request] = []
    registry_execution = run_jiangsu_official_registry_from_identifier_receipt_v1(
        organization_id=graph["organization"].id,
        identifier_lookup_attempt_id=identifier_execution.attempt_id,
        environment=_registry_environment(),
        transport=_registry_transport(registry_calls, name_only=False),
    )
    registry_attempt = JiangsuOfficialRegistryAttempt.objects.get(id=registry_execution.attempt_id)
    assert registry_attempt.identifier_lookup_attempt_id == identifier_execution.attempt_id
    assert len(registry_calls) == 2
    identity_execution = apply_jiangsu_registry_identity_from_receipt_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=registry_attempt.id,
    )
    applied = identity_execution.applied
    preparation = prepare_canonical_direct_review_source_verifier_run_v1(
        organization_id=graph["organization"].id,
        search_run_id=discovery.target_search_run_id,
        candidate_observation_id=target_candidate.id,
        registry_attempt_id=registry_attempt.id,
        issuer_profile_attempt_id=profile.id,
        identity_bundle_id=applied.identity_bundle_id,
        registry_evidence_snapshot_id=applied.source_evidence_snapshot_id,
        legal_entity_id=applied.legal_entity_id,
        source_search_run_id=discovery.source_search_run_id,
        source_candidate_observation_id=discovery.source_candidate_observation_id,
        source_fetch_attempt_id=discovery.source_evidence_snapshot.source_fetch_attempt_id,
        source_fetch_authority_pin_id=(
            discovery.source_evidence_snapshot.source_fetch_attempt.canonical_v2_authority_pin.id
        ),
        source_evidence_snapshot_id=discovery.source_evidence_snapshot_id,
        related_entity_observation_id=observation.observation_attempt_id,
        related_target_discovery_attempt_id=discovery.id,
    )
    run_input, proposal = _run_source_verifier(preparation)
    source_run = TeamRun.objects.get(id=_id(run_input.team_run_id, "team-run"))
    source_artifact = AgentArtifact.objects.get(id=_id(proposal.artifact_ref, "agent-artifact"))

    def receipt_id(key: str) -> str:
        return str(run_input.model_dump(mode="json")[key]).rsplit(":", 1)[1]

    receipt_ids = {
        "organization_id": str(graph["organization"].id),
        "search_run_id": receipt_id("search_run_ref"),
        "candidate_observation_id": receipt_id("candidate_observation_ref"),
        "registry_attempt_id": receipt_id("registry_attempt_ref"),
        "issuer_profile_attempt_id": receipt_id("issuer_profile_attempt_ref"),
        "identity_bundle_id": receipt_id("identity_bundle_ref"),
        "registry_evidence_snapshot_id": receipt_id("registry_evidence_snapshot_ref"),
        "legal_entity_id": receipt_id("legal_entity_ref"),
        "source_search_run_id": receipt_id("source_search_run_ref"),
        "source_candidate_observation_id": receipt_id("source_candidate_observation_ref"),
        "source_fetch_attempt_id": receipt_id("source_fetch_attempt_ref"),
        "source_fetch_authority_pin_id": receipt_id("source_fetch_authority_pin_ref"),
        "source_evidence_snapshot_id": receipt_id("source_evidence_snapshot_ref"),
        "related_entity_observation_id": receipt_id("related_entity_observation_ref"),
        "related_target_discovery_attempt_id": receipt_id("related_target_discovery_attempt_ref"),
    }
    with CaptureQueriesContext(connection) as captured:
        preflight = preflight_canonical_direct_review_start_v1(receipt_ids=receipt_ids)
    assert preflight.state == "ALREADY_COMPLETED"
    assert not any(
        query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for query in captured.captured_queries
    )
    inspection = inspect_direct_review_completion_v1(
        organization_id=graph["organization"].id,
        team_run_id=source_run.id,
    )
    assert inspection.source_verifier_artifact_id == str(source_artifact.id)
    assert inspection.source_verifier_artifact_hash == source_artifact.content_hash

    def assert_inspection_rejects_tamper(update) -> None:
        with transaction.atomic():
            update()
            with pytest.raises(ControlledPrivatePageReceiptOperationError):
                inspect_direct_review_completion_v1(
                    organization_id=graph["organization"].id,
                    team_run_id=source_run.id,
                )
            transaction.set_rollback(True)

    assert_inspection_rejects_tamper(
        lambda: AgentArtifact.objects.filter(id=source_artifact.id).update(
            structured_payload={"schema_version": "forged"}
        )
    )
    assert_inspection_rejects_tamper(
        lambda: AgentArtifact.objects.filter(id=source_artifact.id).update(content_hash="0" * 64)
    )
    assert_inspection_rejects_tamper(
        lambda: TeamRun.objects.filter(id=source_run.id).update(result_refs=[])
    )
    assert_inspection_rejects_tamper(
        lambda: TeamWorkItem.objects.filter(
            id=receipt_id("account_researcher_work_item_ref")
        ).update(output_artifact_ids=[])
    )
    source_application = ArtifactApplication.objects.get(
        id=_id(proposal.application_ref, "artifact-application")
    )

    def extra_application(*, artifact: AgentArtifact, application_type: str) -> None:
        ArtifactApplication.objects.create(
            organization_id=source_application.organization_id,
            execution_mode=source_application.execution_mode,
            simulation=source_application.simulation,
            scenario_id=source_application.scenario_id,
            correlation_id=source_application.correlation_id,
            artifact=artifact,
            application_type=application_type,
            target_entity_type=source_application.target_entity_type,
            target_entity_id=source_application.target_entity_id,
            target_version=source_application.target_version + 1,
            application_service_version=source_application.application_service_version,
            policy_version=source_application.policy_version,
        )

    assert_inspection_rejects_tamper(
        lambda: extra_application(
            artifact=source_artifact,
            application_type="FORGED_EXTRA_SOURCE_APPLICATION",
        )
    )
    account_item = TeamWorkItem.objects.get(id=receipt_id("account_researcher_work_item_ref"))
    account_artifact = AgentArtifact.objects.get(id=account_item.output_artifact_ids[0])
    assert_inspection_rejects_tamper(
        lambda: extra_application(
            artifact=account_artifact,
            application_type="FORGED_EXTRA_ACCOUNT_APPLICATION",
        )
    )
    handoff = build_canonical_direct_review_decision_handoff_v1(
        organization_id=graph["organization"].id,
        evaluated_at=_database_now(),
        search_run_id=discovery.target_search_run_id,
        candidate_observation_id=target_candidate.id,
        registry_attempt_id=registry_attempt.id,
        issuer_profile_attempt_id=profile.id,
        identity_bundle_id=applied.identity_bundle_id,
        registry_evidence_snapshot_id=applied.source_evidence_snapshot_id,
        legal_entity_id=applied.legal_entity_id,
        source_search_run_id=discovery.source_search_run_id,
        source_candidate_observation_id=discovery.source_candidate_observation_id,
        origin_source_fetch_attempt_id=(discovery.source_evidence_snapshot.source_fetch_attempt_id),
        origin_source_fetch_authority_pin_id=(
            discovery.source_evidence_snapshot.source_fetch_attempt.canonical_v2_authority_pin.id
        ),
        origin_evidence_snapshot_id=discovery.source_evidence_snapshot_id,
        related_entity_observation_id=observation.observation_attempt_id,
        related_target_discovery_attempt_id=discovery.id,
        source_verifier_team_run_id=_id(run_input.team_run_id, "team-run"),
        account_researcher_work_item_id=_id(
            run_input.account_researcher_work_item_ref, "team-work-item"
        ),
        source_verifier_work_item_id=_id(run_input.source_verifier_work_item_ref, "team-work-item"),
        source_verifier_artifact_id=_id(proposal.artifact_ref, "agent-artifact"),
        source_verifier_proposal_application_id=_id(
            proposal.application_ref, "artifact-application"
        ),
    )
    decision_result = apply_canonical_direct_review_decision(handoff=handoff)
    return graph, discovery, target_candidate, profile, registry_attempt, decision_result


def test_qualification_related_pg_security_catalog_is_closed() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only trigger, RLS, and role contract")
    table = "public.market_research_qualificationrelatedentityevidencelink"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            [table],
        )
        assert cursor.fetchone() == (True, True)
        cursor.execute(
            "SELECT tgname, pg_get_triggerdef(oid, true) FROM pg_trigger "
            "WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [table],
        )
        triggers = dict(cursor.fetchall())
        assert set(triggers) == {
            "market_qualification_related_evidence_guard",
            "market_qualification_related_evidence_reject_delete",
        }
        assert "BEFORE INSERT OR UPDATE" in triggers["market_qualification_related_evidence_guard"]
        assert "BEFORE DELETE" in triggers["market_qualification_related_evidence_reject_delete"]
        cursor.execute(
            "SELECT polname, pg_get_expr(polqual, polrelid), "
            "pg_get_expr(polwithcheck, polrelid) FROM pg_policy "
            "WHERE polrelid = %s::regclass",
            [table],
        )
        policies = cursor.fetchall()
        assert len(policies) == 1
        assert policies[0][0] == "growth_qualification_related_control_plane"
        for role in (
            "showra_growth_dry_run",
            "showra_growth_sandbox",
            "showra_growth_live",
            "showra_growth_live_shadow_broker",
            "showra_growth_live_shadow_ledger",
            "showra_growth_live_shadow_network",
        ):
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'REFERENCES')",
                [role, table, role, table, role, table, role, table],
            )
            assert cursor.fetchone() == (False, False, False, False)


def test_cross_candidate_decision_materializes_typed_v2_supplement_and_pg_guards(
    tmp_path,
    monkeypatch,
) -> None:
    content_dispatches: list[tuple[str, str]] = []
    disable_dispatches: list[str] = []
    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "delay",
        lambda organization_id, case_id: content_dispatches.append((organization_id, case_id)),
    )
    monkeypatch.setattr(
        growth_tasks.drain_controlled_private_page_disable_outbox_task,
        "delay",
        disable_dispatches.append,
    )
    (
        graph,
        discovery,
        target_candidate,
        profile,
        registry_attempt,
        decision_result,
    ) = _full_cross_candidate_graph(tmp_path, monkeypatch)
    decision = decision_result.qualification_decision_id
    related_links = list(
        QualificationRelatedEntityEvidenceLink.objects.filter(decision_id=decision).order_by(
            "predicate_code"
        )
    )
    assert {link.predicate_code for link in related_links} == {
        QualificationPredicate.DIRECT_ACCOUNT_ROLE,
        QualificationPredicate.ONE_HOP_DOWNSTREAM,
        QualificationPredicate.MAKE_OR_BUY,
    }
    assert not QualificationEvidenceLink.objects.filter(
        decision_id=decision,
        predicate_code__in={
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        },
    ).exists()
    for link in related_links:
        link.full_clean()
        assert link.related_target_discovery_attempt_id == discovery.id
        assert link.related_target_discovery_result_hash == discovery.result_hash

    supplement_handoff = build_canonical_evidence_review_supplement_handoff_v1(
        organization_id=graph["organization"].id,
        qualification_decision_id=decision_result.qualification_decision_id,
        qualification_decision_hash=decision_result.qualification_decision_hash,
        registry_attempt_id=registry_attempt.id,
        issuer_profile_attempt_id=profile.id,
        candidate_observation_id=target_candidate.id,
    )
    prepared = prepare_canonical_evidence_review_supplement(handoff=supplement_handoff)
    supplement = CanonicalAccountQualificationSupplement.objects.get(id=prepared.supplement_id)
    assert supplement.source_bindings["schema_version"] == (
        CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2
    )
    related_bindings = [
        item
        for fact in supplement.source_bindings["facts"].values()
        for item in fact.get("related_evidence", [])
    ]
    assert {item["link_id"] for item in related_bindings} == {
        str(link.id) for link in related_links
    }
    assert all(
        item["related_target_discovery_attempt_id"] == str(discovery.id)
        for item in related_bindings
    )
    projection = project_canonical_supplement_evidence_review(supplement)
    assert projection.review_outcome == "EVIDENCE_REVIEW"
    assert projection.qualification_grant is False
    assert projection.unknown_fact_codes == (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    authority = resolve_controlled_private_page_authority_v1(
        supplement.study.mandate.portfolio_scope
    )
    assert authority is not None
    case_result = prepare_controlled_private_page_case(
        organization_id=graph["organization"].id,
        supplement_id=supplement.id,
        expected_supplement_hash=supplement.supplement_hash,
        expected_authority_hash=authority.content_hash,
        admission_class="EVIDENCE_REVIEW",
    )
    page_case = ControlledPrivatePageCase.objects.get(id=case_result.case_id)
    assert content_dispatches == [(str(graph["organization"].id), str(page_case.id))]
    assert page_case.admission_class == "EVIDENCE_REVIEW"
    assert page_case.qualification_projection_hash == projection.projection_hash
    assert page_case.case_document["unknown_gate_codes"] == [
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    ]
    assert page_case.recipient_label == ""
    content_run = prepare_controlled_private_page_content_run(
        organization_id=graph["organization"].id,
        case_id=page_case.id,
    )
    content_input = load_controlled_private_page_content_input(content_run.run_input)
    assert content_input.admission_class == "EVIDENCE_REVIEW"
    content_proposal = hydrate_controlled_private_page_proposal_v1(
        content_input,
        LandingSemanticDecisionV1(
            selected_claim_ordinals=(1,),
            page_emphasis=PageEmphasisV1.EVIDENCE_TRACEABILITY,
            cta_intent=LandingCTAIntentV1.DRAWING_REVIEW,
            unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    )
    content_receipt = persist_controlled_private_page_content_plan(
        ControlledPrivatePageProposalWriteV1(
            run_input=content_run.run_input,
            proposal=content_proposal,
            proposal_hash=canonical_live_page_content_hash(content_proposal),
        )
    )
    accepted_plan = load_accepted_controlled_private_page_content_plan(case=page_case)
    assert content_receipt.target_entity_type == "ControlledPrivatePageCase"
    assert accepted_plan.artifact.status == "ACCEPTED"
    assert str(accepted_plan.application.target_entity_id) == str(page_case.id)

    page_provider = _RecordingControlledPageProvider()
    with override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://preview.showra.example.cn"):
        materialized_page = materialize_controlled_private_page(
            organization_id=graph["organization"].id,
            case_id=page_case.id,
            page_provider=page_provider,
            controlled_preview_origin="https://preview.showra.example.cn",
        )
    assert materialized_page.status == "READY"
    assert materialized_page.public_access is False
    assert materialized_page.delivery_authorization == "NONE"
    assert materialized_page.customer_side_effects is False
    assert page_provider.calls == ["CREATE", "CONTROLLED_PUBLISH", "VALIDATE"]
    closed = close_controlled_private_page_preview(
        organization_id=graph["organization"].id,
        preview_version_id=materialized_page.preview_version_id,
        reason_code="OPERATOR_DISABLED",
    )
    assert disable_dispatches == [str(closed.outbox_id)]
    disabled = drain_controlled_private_page_disable_outbox(
        outbox_id=closed.outbox_id,
        page_provider=page_provider,
    )
    assert disabled.local_status == "DISABLED"
    assert disabled.provider_disabled is True
    assert page_provider.calls[-1] == (f"DISABLE:{page_provider.page_version_id}:OPERATOR_DISABLED")

    original = related_links[0]
    forged = _clone_related_link(
        original,
        related_target_discovery_result_hash="sha256:" + "0" * 64,
    )
    forged.application_document = {
        **original.application_document,
        "related_target_discovery_result_hash": forged.related_target_discovery_result_hash,
    }
    forged.application_hash = canonical_sha256(forged.application_document)
    with (
        pytest.raises(DatabaseError, match="graph/hash reconstruction failed"),
        transaction.atomic(),
    ):
        forged.save(force_insert=True)

    monkeypatch.setattr(
        market_research_services,
        "_LIVE_SHADOW_MIN_DISPATCH_ISSUANCE_HEADROOM",
        timedelta(0),
    )
    wrong_graph, wrong_observation = _committed_observation(
        tmp_path,
        f"qualification-related-wrong-receipt-{uuid4().hex[:8]}",
    )
    wrong_discovery_result = execute_related_target_discovery_v1(
        organization_id=wrong_graph["organization"].id,
        related_entity_observation_id=wrong_observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport([]),
    )
    wrong_discovery = RelatedTargetDiscoveryAttempt.objects.get(
        id=wrong_discovery_result.related_target_discovery_attempt_id
    )
    wrong_receipt = _clone_related_link(
        original,
        related_target_discovery_attempt_id=wrong_discovery.id,
        related_target_discovery_result_hash=wrong_discovery.result_hash,
        related_target_discovery_authority_hash=wrong_discovery.authority_hash,
        related_target_discovery_lineage_hash=wrong_discovery.lineage_hash,
    )
    wrong_receipt.application_document = {
        **original.application_document,
        "related_target_discovery_attempt_ref": str(wrong_discovery.id),
        "related_target_discovery_result_hash": wrong_discovery.result_hash,
        "related_target_discovery_authority_hash": wrong_discovery.authority_hash,
        "related_target_discovery_lineage_hash": wrong_discovery.lineage_hash,
    }
    wrong_receipt.application_hash = canonical_sha256(wrong_receipt.application_document)
    with (
        pytest.raises(DatabaseError, match="graph/hash reconstruction failed"),
        transaction.atomic(),
    ):
        wrong_receipt.save(force_insert=True)

    wrong_target = _clone_related_link(
        original,
        target_candidate_observation_id=original.source_candidate_observation_id,
        target_candidate_observation_hash=(original.source_candidate_observation_hash),
    )
    wrong_target.application_document = {
        **original.application_document,
        "target_candidate_observation_ref": str(original.source_candidate_observation_id),
        "target_candidate_observation_hash": (original.source_candidate_observation_hash),
    }
    wrong_target.application_hash = canonical_sha256(wrong_target.application_document)
    with (
        pytest.raises(DatabaseError, match="graph/hash reconstruction failed"),
        transaction.atomic(),
    ):
        wrong_target.save(force_insert=True)

    missing = _clone_related_link(
        original,
        related_target_discovery_attempt_id=None,
    )
    missing.application_document = {
        **original.application_document,
        "related_target_discovery_attempt_ref": str(uuid4()),
    }
    missing.application_hash = canonical_sha256(missing.application_document)
    with pytest.raises(DatabaseError), transaction.atomic():
        missing.save(force_insert=True)

    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        QualificationRelatedEntityEvidenceLink.objects.filter(id=original.id).update(
            application_hash="sha256:" + "f" * 64
        )
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        original.delete()
    _assert_actual_tenant_rls(
        organization_id=graph["organization"].id,
        expected_count=3,
    )
