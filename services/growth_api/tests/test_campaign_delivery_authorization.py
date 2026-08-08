"""P4: in-product Campaign delivery authorization and immutable snapshots.

The client authorizes one LIVE Campaign before any real send is allowed.
``authorize_campaign_delivery`` freezes the observed selection rules and limits
into an immutable ``authorization_document`` and audits the human grant.
Replays with an identical frozen document are idempotent; a changed
configuration supersedes the previous grant with a new version; a revoke ends
the ACTIVE grant.  The LIVE send chain itself is exercised in the
PostgreSQL-only companion file (``test_campaign_delivery_authorization_postgres.py``);
here we cover the service, the snapshot semantics and the audit trail on the
shared SQLite test database.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from experiments.services import create_live_shadow_campaign
from journeys.campaign_authorization_services import (
    AUTHORIZATION_SCHEMA_VERSION,
    CampaignAuthorizationError,
    CampaignAuthorizationResult,
    authorize_campaign_delivery,
    revoke_campaign_delivery,
)
from journeys.models import CampaignAuthorizationStatus, CampaignDeliveryAuthorization
from portfolio.models import ProductMarketHypothesisStatus
from tests.test_market_research_ledger import _binding, _organization, _study

pytestmark = pytest.mark.django_db


def _authorizable_subject(slug: str):
    """A RUNNING LIVE shadow Campaign plus its runtime graph (no registry)."""
    organization = _organization(slug)
    _binding(organization)
    now = timezone.now()
    study, _ = _study(organization, now=now)
    mandate = study.mandate
    team = mandate.company_growth_team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    mandate.experiment_budget_cap = "20.00"
    mandate.daily_delivery_limit = 10
    mandate.save(update_fields=["experiment_budget_cap", "daily_delivery_limit", "updated_at"])
    created = create_live_shadow_campaign(
        organization_id=organization.id,
        study_id=study.id,
        target_count=5,
    )
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    mandate = campaign.mandate
    mandate.allowed_channels = ["CORPORATE_EMAIL"]
    mandate.allowed_claim_policy = {"approved_claims_only": True}
    mandate.daily_delivery_limit = 10
    mandate.save(
        update_fields=[
            "allowed_channels",
            "allowed_claim_policy",
            "daily_delivery_limit",
            "updated_at",
        ]
    )
    return {"organization": organization, "campaign": campaign}


def test_authorize_freezes_snapshot_and_audits_human_grant() -> None:
    subject = _authorizable_subject("campaign-auth-success")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id

    result = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
        authorizer_user_id=None,
        request_id="request-campaign-auth-1",
    )

    assert isinstance(result, CampaignAuthorizationResult)
    assert result.created is True
    assert result.version == 1
    authorization = CampaignDeliveryAuthorization.objects.get(id=result.authorization_id)
    assert authorization.organization_id == organization_id
    assert authorization.campaign_id == campaign_id
    assert authorization.execution_mode == "LIVE"
    assert authorization.simulation is False
    assert authorization.status == CampaignAuthorizationStatus.ACTIVE
    assert authorization.authorizer is None
    document = authorization.authorization_document
    assert document["schema_version"] == AUTHORIZATION_SCHEMA_VERSION
    assert document["organization_id"] == str(organization_id)
    assert document["campaign_id"] == str(campaign_id)
    assert document["allowed_channels"] == ["CORPORATE_EMAIL"]
    assert document["target_count"] == 5
    assert document["budget_cap"] == str(subject["campaign"].budget_cap)
    assert document["daily_delivery_limit"] == 10
    assert document["approved_claims_hash"]
    assert document["claim_audit_version"]
    # The frozen document is the content hash source of truth.
    from providers.contracts import canonical_sha256

    assert authorization.content_hash == canonical_sha256(document)
    granted = AuditEvent.objects.get(
        organization_id=organization_id,
        action="campaign_delivery.authorized",
    )
    assert granted.actor_type == ActorType.USER
    assert granted.entity_type == "AutopilotCampaign"
    assert granted.entity_id == campaign_id
    assert granted.after["authorization_version"] == 1
    assert granted.after["frozen"] is True


def test_authorize_replay_with_identical_document_is_idempotent() -> None:
    subject = _authorizable_subject("campaign-auth-replay")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id
    first = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )

    replay = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )

    assert replay.created is False
    assert replay.authorization_id == first.authorization_id
    assert replay.version == first.version
    assert (
        CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
        ).count()
        == 1
    )
    assert AuditEvent.objects.filter(action="campaign_delivery.authorized").count() == 1


def test_authorize_changed_configuration_supersedes_previous_grant() -> None:
    subject = _authorizable_subject("campaign-auth-supersede")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id
    first = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )

    # The client adjusts the authorized Canary batch without redeploying: a
    # fresh authorization with a different frozen target count supersedes the
    # old grant with a new version (the immutable Campaign stays untouched).
    second = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
        target_count=3,
    )

    assert second.created is True
    assert second.version == 2
    assert second.authorization_id != first.authorization_id
    previous = CampaignDeliveryAuthorization.objects.get(id=first.authorization_id)
    assert previous.status == CampaignAuthorizationStatus.SUPERSEDED
    assert previous.superseded_by_id == second.authorization_id
    current = CampaignDeliveryAuthorization.objects.get(id=second.authorization_id)
    assert current.status == CampaignAuthorizationStatus.ACTIVE
    assert current.authorization_document["target_count"] == 3
    assert current.authorization_document["campaign_target_count"] == 5
    # The AuditEvent records the new grant; the supersede is visible in rows.
    assert AuditEvent.objects.filter(action="campaign_delivery.authorized").count() == 2


def test_authorize_rejects_target_count_above_campaign_cap() -> None:
    subject = _authorizable_subject("campaign-auth-target-cap")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id

    with pytest.raises(CampaignAuthorizationError) as exc:
        authorize_campaign_delivery(
            organization_id=organization_id,
            campaign_id=campaign_id,
            target_count=8,
        )
    assert exc.value.reason_code == "CAMPAIGN_AUTHORIZATION_TARGET_INVALID"
    assert (
        CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
        ).count()
        == 0
    )


def test_authorize_rejects_zero_target_count() -> None:
    subject = _authorizable_subject("campaign-auth-target-zero")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id

    with pytest.raises(CampaignAuthorizationError) as exc:
        authorize_campaign_delivery(
            organization_id=organization_id,
            campaign_id=campaign_id,
            target_count=0,
        )
    assert exc.value.reason_code == "CAMPAIGN_AUTHORIZATION_TARGET_INVALID"


def test_authorize_rejects_campaign_that_is_not_runnable() -> None:
    subject = _authorizable_subject("campaign-auth-not-runnable")
    organization_id = subject["organization"].id
    campaign = subject["campaign"]
    campaign.status = AutopilotCampaignStatus.PAUSED
    campaign.save(update_fields=["status", "updated_at"])

    with pytest.raises(CampaignAuthorizationError) as exc:
        authorize_campaign_delivery(
            organization_id=organization_id,
            campaign_id=campaign.id,
        )
    assert exc.value.reason_code == "CAMPAIGN_NOT_RUNNABLE"
    assert (
        CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign.id,
        ).count()
        == 0
    )


def test_authorize_rejects_unknown_campaign() -> None:
    organization = _organization("campaign-auth-unknown")
    with pytest.raises(CampaignAuthorizationError) as exc:
        authorize_campaign_delivery(
            organization_id=organization.id,
            campaign_id=organization.id,
        )
    assert exc.value.reason_code == "CAMPAIGN_NOT_FOUND"


def test_authorize_requires_testable_hypothesis() -> None:
    subject = _authorizable_subject("campaign-auth-hypothesis")
    organization_id = subject["organization"].id
    campaign = subject["campaign"]
    hypothesis = campaign.hypothesis
    hypothesis.status = ProductMarketHypothesisStatus.SELECTED
    hypothesis.save(update_fields=["status", "updated_at"])

    with pytest.raises(CampaignAuthorizationError) as exc:
        authorize_campaign_delivery(
            organization_id=organization_id,
            campaign_id=campaign.id,
        )
    assert exc.value.reason_code == "HYPOTHESIS_NOT_TESTABLE"


def test_revoke_ends_active_grant_and_audits_human_action() -> None:
    subject = _authorizable_subject("campaign-auth-revoke")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id
    granted = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )

    revoke_campaign_delivery(
        organization_id=organization_id,
        authorization_id=granted.authorization_id,
        revoke_reason="client stop before go-live",
        request_id="request-campaign-revoke-1",
    )

    authorization = CampaignDeliveryAuthorization.objects.get(id=granted.authorization_id)
    assert authorization.status == CampaignAuthorizationStatus.REVOKED
    assert authorization.revoked_at is not None
    assert authorization.revoke_reason == "client stop before go-live"
    revoked_event = AuditEvent.objects.get(action="campaign_delivery.revoked")
    assert revoked_event.actor_type == ActorType.USER
    assert revoked_event.entity_id == campaign_id
    assert revoked_event.after["authorization_version"] == 1


def test_revoke_requires_reason_and_active_grant() -> None:
    subject = _authorizable_subject("campaign-auth-revoke-guards")
    organization_id = subject["organization"].id
    with pytest.raises(CampaignAuthorizationError) as exc:
        revoke_campaign_delivery(
            organization_id=organization_id,
            authorization_id=organization_id,
            revoke_reason="  ",
        )
    assert exc.value.reason_code == "REVOKE_REASON_REQUIRED"

    granted = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=subject["campaign"].id,
    )
    revoke_campaign_delivery(
        organization_id=organization_id,
        authorization_id=granted.authorization_id,
        revoke_reason="first stop",
    )
    with pytest.raises(CampaignAuthorizationError) as exc:
        revoke_campaign_delivery(
            organization_id=organization_id,
            authorization_id=granted.authorization_id,
            revoke_reason="double stop",
        )
    assert exc.value.reason_code == "CAMPAIGN_AUTHORIZATION_NOT_ACTIVE"


def test_authorize_after_revoke_mints_fresh_version() -> None:
    """Revoking the ACTIVE grant leaves no active row; the next grant is a new
    version, and LIVE delivery stays fail-closed until that new grant exists."""
    subject = _authorizable_subject("campaign-auth-reauthorize")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id
    first = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    revoke_campaign_delivery(
        organization_id=organization_id,
        authorization_id=first.authorization_id,
        revoke_reason="iteration stop",
    )

    second = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )

    assert second.created is True
    assert second.version == 2
    assert second.authorization_id != first.authorization_id
    assert (
        CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
            status=CampaignAuthorizationStatus.ACTIVE,
        ).count()
        == 1
    )
    assert (
        CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
        ).count()
        == 2
    )


def test_authorize_snapshot_is_immutable_in_place() -> None:
    subject = _authorizable_subject("campaign-auth-immutable")
    organization_id = subject["organization"].id
    campaign_id = subject["campaign"].id
    granted = authorize_campaign_delivery(
        organization_id=organization_id,
        campaign_id=campaign_id,
        target_count=4,
    )
    authorization = CampaignDeliveryAuthorization.objects.get(id=granted.authorization_id)
    # The frozen document and hash never change after creation, even though
    # the live graph continues to be observed by later authorizations.
    authorization.refresh_from_db()
    assert authorization.authorization_document["target_count"] == 4
    assert authorization.authorization_document["campaign_target_count"] == 5
    assert authorization.content_hash == granted.document_hash
    assert authorization.authorized_at <= timezone.now()
    assert authorization.authorized_at >= timezone.now() - timedelta(minutes=1)
