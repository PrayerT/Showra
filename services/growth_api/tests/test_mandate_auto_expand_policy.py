from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone

from organizations.models import OrganizationType
from organizations.services import create_organization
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
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.mandate_auto_expand import (
    AutoExpandBlocked,
    evaluate_auto_expand,
    normalize_auto_expand_policy,
)
from teams.mandate_scope_application import (
    MANDATE_SCOPE_APPLICATION_TYPE,
    MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE,
    MANDATE_SCOPE_PROPOSAL_SCHEMA_V1,
    MANDATE_SCOPE_TARGET_ENTITY,
    MandateScopeProposalV1,
    apply_mandate_scope_proposal,
    apply_mandate_scope_proposal_artifact,
)
from teams.models import ExecutionMode, MandateStatus
from teams.services import (
    activate_growth_mandate,
    create_growth_mandate,
    propose_mandate_auto_expand,
)

pytestmark = pytest.mark.django_db


def _policy_document(**overrides):
    policy = {
        "schema_version": "showra.growth.mandate-auto-expand-policy.v1",
        "enabled": True,
        "regions": ["CN"],
        "industries": ["电动工具", "机械制造"],
        "account_types": ["MANUFACTURER"],
        "channels": ["email"],
        "product_ids": [],
        "required_blocked_regions": [],
        "required_blocked_industries": ["采矿"],
        "budget": {
            "max_total_budget": "5000.00",
            "max_daily_delivery_limit": 50,
            "max_followups": 3,
            "max_experiment_budget_cap": "2000.00",
            "max_program_budget_cap": "3000.00",
            "max_active_experiments": 3,
            "max_active_programs": 2,
        },
    }
    policy.update(overrides)
    return policy


def _policy(**overrides):
    return normalize_auto_expand_policy(_policy_document(**overrides))


def _current():
    return {
        "allowed_regions": ["CN-JS"],
        "blocked_regions": [],
        "blocked_industries": ["电动工具"],
        "allowed_account_types": [],
        "allowed_channels": [],
        "allowed_product_ids": [],
        "daily_delivery_limit": 10,
        "max_followups": 1,
        "total_budget": Decimal("1000.00"),
        "experiment_budget_cap": Decimal("500.00"),
        "program_budget_cap": Decimal("500.00"),
        "max_active_experiments": 1,
        "max_active_programs": 1,
    }


def test_policy_disabled_blocks_everything():
    policy = normalize_auto_expand_policy({})
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"allowed_regions": ["CN-JS"]},
        policy=policy,
    )
    assert decision.allowed is False
    assert "AUTO_EXPAND_DISABLED" in decision.reason_codes


def test_region_expansion_within_prefix_is_allowed():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"allowed_regions": ["CN-JS", "CN-GD"]},
        policy=_policy(),
    )
    assert decision.allowed is True


def test_region_expansion_outside_prefix_is_blocked():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"allowed_regions": ["CN-JS", "DE-BW"]},
        policy=_policy(),
    )
    assert decision.allowed is False
    assert decision.reason_codes == ("AUTO_EXPAND_ALLOWED_REGIONS_OUTSIDE_POLICY",)


def test_industry_expansion_within_policy_is_allowed():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"blocked_industries": []},
        policy=_policy(),
    )
    assert decision.allowed is True


def test_required_blocked_industry_cannot_be_removed():
    current = {**_current(), "blocked_industries": ["采矿"]}
    decision = evaluate_auto_expand(
        current=current,
        proposed={"blocked_industries": []},
        policy=_policy(),
    )
    assert decision.allowed is False
    assert "AUTO_EXPAND_REQUIRED_BLOCKED_INDUSTRY_REMOVED" in decision.reason_codes


def test_numeric_increase_within_ceiling_is_allowed():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"daily_delivery_limit": 40},
        policy=_policy(),
    )
    assert decision.allowed is True


def test_numeric_increase_above_ceiling_is_blocked():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"daily_delivery_limit": 51},
        policy=_policy(),
    )
    assert decision.allowed is False
    assert decision.reason_codes == ("AUTO_EXPAND_DAILY_DELIVERY_LIMIT_EXCEEDS_CEILING",)


def test_unsupported_field_is_blocked():
    decision = evaluate_auto_expand(
        current=_current(),
        proposed={"budget_period": "WEEKLY"},
        policy=_policy(),
    )
    assert decision.allowed is False
    assert decision.reason_codes == ("AUTO_EXPAND_UNSUPPORTED_FIELD",)


def test_normalize_rejects_unknown_policy_key():
    with pytest.raises(AutoExpandBlocked) as exc:
        normalize_auto_expand_policy(
            {
                "schema_version": "showra.growth.mandate-auto-expand-policy.v1",
                "enabled": True,
                "unknown": True,
            }
        )
    assert "POLICY_UNKNOWN_KEYS" in exc.value.reason_codes


def test_scope_proposal_rejects_unsupported_field():
    with pytest.raises(ValueError):
        MandateScopeProposalV1(
            proposal_ref="proposal:scope:1",
            mandate_ref="mandate:test",
            overrides={"budget_period": "WEEKLY"},
        )


def test_scope_proposal_application_auto_activates():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    proposal = MandateScopeProposalV1(
        proposal_ref="proposal:scope:auto",
        mandate_ref=f"mandate:{mandate.id}",
        overrides={"allowed_regions": ["CN-JS", "CN-GD"]},
        reason_codes=("AGENT_SCOPE_EXPANSION",),
    )
    result = apply_mandate_scope_proposal(
        organization=org,
        mandate_id=mandate.id,
        proposal=proposal,
        actor=None,
        idempotency_key=f"scope-proposal-{uuid4()}",
        request_id="test-scope-application-auto",
    )
    assert result.activated is True
    assert result.mandate.status == MandateStatus.ACTIVE
    assert result.mandate.allowed_regions == ["CN-JS", "CN-GD"]


def test_apply_mandate_scope_proposal_command_auto_activates():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    call_command(
        "apply_mandate_scope_proposal",
        organization_id=str(org.id),
        mandate_id=str(mandate.id),
        proposal_ref="proposal:scope:command",
        proposal_json=json.dumps(
            {
                "overrides": {"allowed_regions": ["CN-JS", "CN-GD"]},
                "reason_codes": ["AGENT_SCOPE_EXPANSION"],
            }
        ),
        idempotency_key=f"scope-command-{uuid4()}",
        request_id="test-scope-command-auto",
    )
    mandate = mandate.company_growth_team.mandates.order_by("-version").first()
    assert mandate is not None
    assert mandate.status == MandateStatus.ACTIVE
    assert mandate.allowed_regions == ["CN-JS", "CN-GD"]


def _create_scope_artifact(*, org, mandate, proposal):
    now = timezone.now()
    team = mandate.company_growth_team
    binding = TeamRuntimeBinding.objects.create(
        organization=org,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        activation_epoch=1,
        execution_profile=ExecutionProfile.RUNTIME_PROBE,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="test-namespace",
        task_queue="test-task-queue",
        workflow_id=f"scope-wf-{uuid4()}",
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
    )
    team_run = TeamRun.objects.create(
        organization=org,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.RUNTIME_PROBE,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"scope-child-wf-{uuid4()}",
        deadline_at=now + timedelta(minutes=5),
    )
    work_item = TeamWorkItem.objects.create(
        organization=org,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        assigned_role=AgentRole.GROWTH_LEAD,
        work_type=MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE,
        subject_type=MANDATE_SCOPE_TARGET_ENTITY,
        subject_id=mandate.id,
        input_refs=[f"mandate:{mandate.id}"],
        required_artifact_schema={"schema_version": MANDATE_SCOPE_PROPOSAL_SCHEMA_V1},
        idempotency_key=f"scope-work-item-{uuid4()}",
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=now,
        deadline_at=now + timedelta(minutes=5),
        agent_definition_version="growth-lead-v1",
        prompt_version="scope-prompt-v1",
        model_snapshot="scope-model-v1",
        toolset_version="no-tools-v1",
    )
    payload = proposal.model_dump(mode="json")
    return AgentArtifact.objects.create(
        organization=org,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        work_item=work_item,
        producer_role=AgentRole.GROWTH_LEAD,
        artifact_type=MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE,
        schema_version=payload["schema_version"],
        structured_payload=payload,
        source_refs=[],
        evidence_refs=[],
        epistemic_classification=EpistemicClassification.HYPOTHESIS,
        model_snapshot="scope-model-v1",
        prompt_version="scope-prompt-v1",
        toolset_version="no-tools-v1",
        policy_version="mandate-auto-expand-policy-v1",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=list(proposal.reason_codes),
        content_hash=canonical_sha256(payload),
    )


def test_apply_mandate_scope_proposal_artifact_path():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    proposal = MandateScopeProposalV1(
        proposal_ref="proposal:scope:artifact",
        mandate_ref=f"mandate:{mandate.id}",
        overrides={"allowed_regions": ["CN-JS", "CN-GD"]},
        reason_codes=("AGENT_SCOPE_EXPANSION",),
    )
    artifact = _create_scope_artifact(org=org, mandate=mandate, proposal=proposal)

    result, application = apply_mandate_scope_proposal_artifact(
        organization_id=org.id,
        artifact_id=artifact.id,
        mandate_id=mandate.id,
        actor=None,
        idempotency_key=f"scope-artifact-{uuid4()}",
        request_id="test-scope-artifact-application",
    )

    assert result.activated is True
    assert result.mandate.status == MandateStatus.ACTIVE
    assert result.mandate.allowed_regions == ["CN-JS", "CN-GD"]
    assert application.application_type == MANDATE_SCOPE_APPLICATION_TYPE
    assert application.target_entity_type == MANDATE_SCOPE_TARGET_ENTITY
    assert application.target_entity_id == result.mandate.id
    assert ArtifactApplication.objects.filter(artifact=artifact).count() == 1


def test_apply_mandate_scope_proposal_artifact_command():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    proposal = MandateScopeProposalV1(
        proposal_ref="proposal:scope:artifact-command",
        mandate_ref=f"mandate:{mandate.id}",
        overrides={"allowed_regions": ["CN-JS", "CN-GD"]},
        reason_codes=("AGENT_SCOPE_EXPANSION",),
    )
    artifact = _create_scope_artifact(org=org, mandate=mandate, proposal=proposal)

    call_command(
        "apply_mandate_scope_proposal_artifact",
        organization_id=str(org.id),
        artifact_id=str(artifact.id),
        mandate_id=str(mandate.id),
        idempotency_key=f"scope-artifact-command-{uuid4()}",
        request_id="test-scope-artifact-command",
    )

    mandate = mandate.company_growth_team.mandates.order_by("-version").first()
    assert mandate is not None
    assert mandate.status == MandateStatus.ACTIVE
    assert mandate.allowed_regions == ["CN-JS", "CN-GD"]
    assert ArtifactApplication.objects.filter(artifact=artifact).count() == 1


def _make_org_and_mandate(actor):
    org = create_organization(
        actor=actor,
        name=f"auto-expand-{uuid4()}",
        slug=f"auto-expand-{uuid4()}",
        organization_type=OrganizationType.SUPPLIER,
    )
    mandate = create_growth_mandate(
        organization=org,
        actor=actor,
        values={
            "execution_mode": ExecutionMode.DRY_RUN,
            "budget_period": "MANDATE",
            "allowed_regions": ["CN-JS"],
            "blocked_industries": ["采矿"],
            "daily_delivery_limit": 10,
            "total_budget": "1000.00",
            "max_followups": 1,
            "auto_expand_policy": _policy_document(),
        },
    )
    mandate = activate_growth_mandate(
        organization=org,
        mandate_id=mandate.id,
        actor=actor,
    )
    return org, mandate


def test_service_auto_activates_inside_policy():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    result = propose_mandate_auto_expand(
        organization=org,
        mandate_id=mandate.id,
        actor=None,
        overrides={"allowed_regions": ["CN-JS", "CN-GD"]},
        idempotency_key=f"auto-expand-{uuid4()}",
        request_id="test-auto-activate",
    )
    assert result.activated is True
    assert result.mandate.status == MandateStatus.ACTIVE
    assert result.mandate.allowed_regions == ["CN-JS", "CN-GD"]


def test_service_creates_draft_outside_policy():
    actor = get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        password="test-password",
    )
    org, mandate = _make_org_and_mandate(actor)
    result = propose_mandate_auto_expand(
        organization=org,
        mandate_id=mandate.id,
        actor=None,
        overrides={"allowed_regions": ["CN-JS", "DE-BW"]},
        idempotency_key=f"auto-expand-{uuid4()}",
        request_id="test-draft-fallback",
    )
    assert result.activated is False
    assert result.mandate.status == MandateStatus.DRAFT
    assert result.mandate.allowed_regions == ["CN-JS", "DE-BW"]
