"""Campaign-level delivery authorization and immutable authorization snapshots.

The client authorizes one Campaign in-product before any real send is
allowed.  ``authorize_campaign_delivery`` freezes the selection rules and
limits observed at that moment (products, regions, account types, target
count, channel, budget, daily delivery limit, approved claims) into an
immutable ``authorization_document`` and audits the human grant.  A later
call with a different frozen configuration supersedes the previous
authorization (new version); a replay with the same document is idempotent.

The send linearization point in ``delivery_services`` re-verifies, inside
the PREPARED → SUBMITTED transaction, that an ACTIVE authorization exists
and that the current Campaign/Mandate still match its frozen snapshot.
Without it, LIVE delivery fails closed with
``CAMPAIGN_DELIVERY_AUTHORIZATION_REQUIRED``.  DRY_RUN/SANDBOX delivery
keeps its simulation ledger behavior and is not gated by this service.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal  # noqa: F401
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.models import ProductMarketHypothesisStatus
from providers.contracts import canonical_sha256
from team_runtime.models import (
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.models import CompanyGrowthTeam, GrowthMandate, MandateStatus, TeamStatus

from .models import (
    CampaignAuthorizationStatus,
    CampaignDeliveryAuthorization,
)

AUTHORIZATION_SCHEMA_VERSION = "showra.growth.campaign-delivery-authorization.v1"
AUTHORIZATION_SCHEMA_REVISION = 1

_RUNNABLE_PROGRAM_STATUSES = frozenset(
    {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }
)


class CampaignAuthorizationError(ValueError):
    """Fail-closed authorization error carrying a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class CampaignAuthorizationResult:
    authorization_id: UUID
    campaign_id: UUID
    version: int
    created: bool
    document_hash: str


def _fail(reason_code: str, message: str) -> None:
    raise CampaignAuthorizationError(reason_code, message)


def _locked_campaign_graph(
    *,
    organization_id: UUID,
    campaign_id: UUID,
) -> tuple[
    CompanyGrowthTeam,
    TeamRuntimeBinding,
    GrowthMandate,
    MarketExperiment | Any,
    AutopilotCampaign,
]:
    try:
        seed = AutopilotCampaign.objects.get(id=campaign_id, organization_id=organization_id)
    except AutopilotCampaign.DoesNotExist:
        _fail("CAMPAIGN_NOT_FOUND", "Campaign was not found in the organization")
    team = CompanyGrowthTeam.objects.get(id=seed.team_id)
    binding = TeamRuntimeBinding.objects.select_for_update().get(id=seed.runtime_binding_id)
    mandate = GrowthMandate.objects.get(id=seed.mandate_id)
    if seed.experiment_id:
        parent = MarketExperiment.objects.select_for_update().get(id=seed.experiment_id)
    else:
        parent = GrowthProgram.objects.select_for_update().get(id=seed.growth_program_id)
    campaign = (
        AutopilotCampaign.objects.select_for_update(of=("self",))
        .select_related("hypothesis", "product_snapshot")
        .get(id=seed.id)
    )
    return team, binding, mandate, parent, campaign


def _assert_authorizable_campaign(
    *,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    parent: MarketExperiment | Any,
    campaign: AutopilotCampaign,
    now: datetime,
) -> None:
    if campaign.status != AutopilotCampaignStatus.RUNNING:
        _fail("CAMPAIGN_NOT_RUNNABLE", "only a RUNNING Campaign can be authorized")
    if isinstance(parent, MarketExperiment):
        parent_running = (
            campaign.experiment_id == parent.id and parent.status == MarketExperimentStatus.RUNNING
        )
    else:
        parent_running = (
            campaign.growth_program_id == parent.id and parent.status in _RUNNABLE_PROGRAM_STATUSES
        )
    if not parent_running:
        _fail("CAMPAIGN_PARENT_NOT_RUNNABLE", "Campaign parent must be runnable")
    if (
        team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != campaign.activation_epoch
        or binding.generation != campaign.binding_generation
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "Campaign runtime binding must be current")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.version != campaign.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "Campaign Mandate must be effective and ACTIVE")
    if campaign.hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail("HYPOTHESIS_NOT_TESTABLE", "Campaign hypothesis is not testable")


def _authorization_document(
    *,
    organization_id: UUID,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    campaign: AutopilotCampaign,
    target_count: int,
) -> dict[str, object]:
    snapshot = campaign.product_snapshot
    approved_claims = sorted(
        (claim.get("claim_id") for claim in snapshot.approved_claims if isinstance(claim, dict)),
    )
    from .preparation_services import CLAIM_AUDIT_VERSION

    return {
        "schema_version": AUTHORIZATION_SCHEMA_VERSION,
        "schema_revision": AUTHORIZATION_SCHEMA_REVISION,
        "organization_id": str(organization_id),
        "campaign_id": str(campaign.id),
        "campaign_version": campaign.version,
        "team_id": str(team.id),
        "team_version": team.version,
        "runtime_binding_id": str(binding.id),
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
        "product_snapshot_id": str(snapshot.id),
        "product_snapshot_hash": snapshot.content_hash,
        "allowed_regions": sorted(mandate.allowed_regions),
        "allowed_account_types": sorted(mandate.allowed_account_types),
        "allowed_channels": sorted(mandate.allowed_channels),
        "target_count": target_count,
        "campaign_target_count": campaign.target_count,
        "budget_cap": str(campaign.budget_cap),
        "daily_delivery_limit": mandate.daily_delivery_limit,
        "approved_claims_hash": canonical_sha256(tuple(approved_claims)),
        "claim_audit_version": CLAIM_AUDIT_VERSION,
    }


def _existing_active(
    *, organization_id: UUID, campaign_id: UUID
) -> CampaignDeliveryAuthorization | None:
    return (
        CampaignDeliveryAuthorization.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
            status=CampaignAuthorizationStatus.ACTIVE,
        )
        .order_by("-version")
        .first()
    )


def authorize_campaign_delivery(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    authorizer_user_id: UUID | None = None,
    authorized_at: datetime | None = None,
    target_count: int | None = None,
    request_id: str = "",
) -> CampaignAuthorizationResult:
    """Grant one client-side, campaign-level delivery authorization.

    Freezes the observed selection rules and limits into an immutable
    snapshot.  ``target_count`` bounds how many LIVE deliveries this grant
    permits (defaults to the Campaign target, never exceeds it), so the
    client can shrink or extend the authorized Canary batch without touching
    the immutable Campaign.  Replays with an identical frozen document return
    the existing authorization; a changed configuration supersedes it with a
    new version.  Grants are always audited as human actions.
    """
    now = authorized_at or timezone.now()
    team, binding, mandate, parent, campaign = _locked_campaign_graph(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    authorized_target = campaign.target_count if target_count is None else target_count
    if not isinstance(authorized_target, int) or authorized_target < 1:
        _fail("CAMPAIGN_AUTHORIZATION_TARGET_INVALID", "authorized target must be >= 1")
    if authorized_target > campaign.target_count:
        _fail(
            "CAMPAIGN_AUTHORIZATION_TARGET_INVALID",
            "authorized target cannot exceed the immutable Campaign target",
        )
    with transaction.atomic():
        _assert_authorizable_campaign(
            team=team,
            binding=binding,
            mandate=mandate,
            parent=parent,
            campaign=campaign,
            now=now,
        )
        document = _authorization_document(
            organization_id=organization_id,
            team=team,
            binding=binding,
            mandate=mandate,
            campaign=campaign,
            target_count=authorized_target,
        )
        content_hash = canonical_sha256(document)
        existing = _existing_active(
            organization_id=organization_id,
            campaign_id=campaign_id,
        )
        if existing is not None and existing.content_hash == content_hash:
            return CampaignAuthorizationResult(
                authorization_id=existing.id,
                campaign_id=campaign_id,
                version=existing.version,
                created=False,
                document_hash=content_hash,
            )
        from django.db.models import Max

        latest = CampaignDeliveryAuthorization.objects.filter(
            organization_id=organization_id,
            campaign_id=campaign_id,
        ).aggregate(Max("version"))["version__max"]
        version = (latest or 0) + 1
        if existing is not None:
            # The old ACTIVE row must leave the one-active partial index
            # before the new ACTIVE row is inserted.
            existing.status = CampaignAuthorizationStatus.SUPERSEDED
            existing.save(update_fields=["status", "updated_at"])
        authorization = CampaignDeliveryAuthorization.objects.create(
            organization_id=organization_id,
            execution_mode=campaign.execution_mode,
            simulation=campaign.simulation,
            scenario_id=campaign.scenario_id,
            campaign_id=campaign_id,
            version=version,
            authorizer_id=authorizer_user_id,
            authorized_at=now,
            status=CampaignAuthorizationStatus.ACTIVE,
            authorization_document=document,
            content_hash=content_hash,
        )
        if existing is not None:
            # Back-link the supersede chain now that the successor row exists.
            existing.superseded_by = authorization
            existing.save(update_fields=["superseded_by", "updated_at"])
        AuditEvent.objects.create(
            organization_id=organization_id,
            execution_mode=campaign.execution_mode,
            actor_type=ActorType.USER,
            actor_id=(
                str(authorizer_user_id) if authorizer_user_id else "campaign-authorization-service"
            ),
            action="campaign_delivery.authorized",
            entity_type="AutopilotCampaign",
            entity_id=campaign_id,
            request_id=request_id,
            after={
                "authorization_id": str(authorization.id),
                "authorization_version": version,
                "document_hash": content_hash,
                "target_count": authorized_target,
                "budget_cap": str(campaign.budget_cap),
                "daily_delivery_limit": mandate.daily_delivery_limit,
                "frozen": True,
            },
        )
        return CampaignAuthorizationResult(
            authorization_id=authorization.id,
            campaign_id=campaign_id,
            version=version,
            created=True,
            document_hash=content_hash,
        )


def revoke_campaign_delivery(
    *,
    organization_id: UUID,
    authorization_id: UUID,
    revoke_reason: str,
    revoked_at: datetime | None = None,
    request_id: str = "",
) -> None:
    """Revoke an ACTIVE authorization; LIVE delivery then fails closed."""
    now = revoked_at or timezone.now()
    if not isinstance(revoke_reason, str) or not revoke_reason.strip():
        _fail("REVOKE_REASON_REQUIRED", "a revoke reason is required")
    with transaction.atomic():
        authorization = (
            CampaignDeliveryAuthorization.objects.select_for_update()
            .filter(
                id=authorization_id,
                organization_id=organization_id,
                status=CampaignAuthorizationStatus.ACTIVE,
            )
            .first()
        )
        if authorization is None:
            _fail(
                "CAMPAIGN_AUTHORIZATION_NOT_ACTIVE",
                "no ACTIVE authorization matches the request",
            )
        authorization.status = CampaignAuthorizationStatus.REVOKED
        authorization.revoked_at = now
        authorization.revoke_reason = revoke_reason.strip()
        authorization.save(update_fields=["status", "revoked_at", "revoke_reason", "updated_at"])
        AuditEvent.objects.create(
            organization_id=organization_id,
            execution_mode=authorization.execution_mode,
            actor_type=ActorType.USER,
            actor_id="campaign-authorization-service",
            action="campaign_delivery.revoked",
            entity_type="AutopilotCampaign",
            entity_id=authorization.campaign_id,
            request_id=request_id,
            after={
                "authorization_id": str(authorization.id),
                "authorization_version": authorization.version,
                "revoke_reason": authorization.revoke_reason,
            },
        )
