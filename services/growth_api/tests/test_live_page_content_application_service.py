from __future__ import annotations

import json
from uuid import uuid4

import pytest
from django.test import override_settings

from growth_runtime.live_page_content_django_port import (
    persist_and_apply_landing_proposal,
)
from journeys.live_page_services import (
    LivePageContentPlanBinding,
    LivePageMaterializationError,
    materialize_live_page_from_content_specialist,
)
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
)
from team_runtime.models import ArtifactApplication
from tests.test_live_page_content_django_port import _write
from tests.test_live_page_only_materialization import (
    PREVIEW_ORIGIN,
    _provider,
    _real_eligible_subject,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _configured_showroom_origin():
    with override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN=PREVIEW_ORIGIN):
        yield


def _plan(subject: dict[str, object]) -> tuple[LivePageContentPlanBinding, object]:
    _research_input, write = _write(subject)
    receipt = persist_and_apply_landing_proposal(write)
    return (
        LivePageContentPlanBinding(
            artifact_ref=receipt.artifact_ref,
            artifact_content_hash=receipt.artifact_content_hash,
            application_ref=receipt.application_ref,
            application_content_hash=receipt.application_content_hash,
            proposal=write.proposal,
        ),
        write,
    )


def test_accepted_content_specialist_plan_materializes_one_private_page() -> None:
    subject = _real_eligible_subject("content-plan-page")
    plan, _write_value = _plan(subject)
    provider, calls, _provider_page_id = _provider(subject)
    try:
        result = materialize_live_page_from_content_specialist(
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
            page_provider=provider,
            controlled_preview_origin=PREVIEW_ORIGIN,
            template_version="sintera-pm-dfm-v1",
            content_plan=plan,
            expires_at=subject["expires_at"],
            logical_operation_id=uuid4(),
            action_version=1,
            idempotency_key=f"content-plan-page-{uuid4().hex}",
        )
    finally:
        provider.close()

    payload = json.loads(calls[0].content)
    assert result.created is True
    assert len(calls) == 3
    assert payload["cta_intent"] == plan.proposal.cta_intent.value
    assert payload["approved_claim_refs"] == list(plan.proposal.selected_claim_refs)
    assert payload["modules"][0]["evidence_refs"] == list(
        plan.proposal.selected_claim_evidence_refs
    )
    page = PersonalizedPageVersion.objects.get(id=result.page_version_id)
    assert page.public_access is False
    assert ChannelEndpoint.objects.filter(journey_id=result.journey_id).count() == 0
    assert MessageVersion.objects.filter(journey_id=result.journey_id).count() == 0
    assert PolicyDecisionRecord.objects.filter(journey_id=result.journey_id).count() == 0
    assert DeliveryAttempt.objects.filter(journey_id=result.journey_id).count() == 0


def test_drifted_durable_application_is_rejected_before_catalog_io() -> None:
    subject = _real_eligible_subject("content-plan-drift")
    plan, _write_value = _plan(subject)
    application_id = plan.application_ref.removeprefix("artifact-application:")
    ArtifactApplication.objects.filter(id=application_id).update(policy_version="drifted-policy-v1")
    provider, calls, _provider_page_id = _provider(subject)
    try:
        with pytest.raises(LivePageMaterializationError) as captured:
            materialize_live_page_from_content_specialist(
                organization_id=subject["organization"].id,
                journey_id=subject["journey"].id,
                page_provider=provider,
                controlled_preview_origin=PREVIEW_ORIGIN,
                template_version="sintera-pm-dfm-v1",
                content_plan=plan,
                expires_at=subject["expires_at"],
                logical_operation_id=uuid4(),
                action_version=1,
                idempotency_key=f"content-plan-drift-{uuid4().hex}",
            )
    finally:
        provider.close()

    assert captured.value.reason_code == "LIVE_PAGE_CONTENT_PLAN_DRIFT"
    assert calls == []
    assert not PersonalizedPageVersion.objects.filter(journey=subject["journey"]).exists()
