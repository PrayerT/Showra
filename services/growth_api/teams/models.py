import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from common.models import TimeStampedUUIDModel


class ExecutionMode(models.TextChoices):
    DRY_RUN = "DRY_RUN", "Dry run"
    SANDBOX = "SANDBOX", "Sandbox"
    LIVE = "LIVE", "Live"


class TeamStatus(models.TextChoices):
    PROVISIONING = "PROVISIONING", "Provisioning"
    READY = "READY", "Ready"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    DEGRADED = "DEGRADED", "Degraded"
    RETIRED = "RETIRED", "Retired"


class MandateStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    SUPERSEDED = "SUPERSEDED", "Superseded"
    EXPIRED = "EXPIRED", "Expired"
    REVOKED = "REVOKED", "Revoked"
    EXHAUSTED = "EXHAUSTED", "Exhausted"


class CompanyGrowthTeam(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="growth_teams",
    )
    status = models.CharField(
        max_length=16,
        choices=TeamStatus,
        default=TeamStatus.PROVISIONING,
    )
    active_runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="active_for_teams",
        null=True,
        blank=True,
    )
    agent_roster_version = models.CharField(max_length=64)
    last_event_cursor = models.CharField(max_length=255, blank=True)
    last_team_run = models.ForeignKey(
        "team_runtime.TeamRun",
        on_delete=models.PROTECT,
        related_name="last_for_teams",
        null=True,
        blank=True,
    )
    last_progress_at = models.DateTimeField(null=True, blank=True)
    next_wake_at = models.DateTimeField(null=True, blank=True)
    pause_reason = models.CharField(max_length=255, blank=True)
    degraded_reason = models.CharField(max_length=255, blank=True)
    version = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                condition=~Q(status=TeamStatus.RETIRED),
                name="teams_one_nonretired_per_org",
            ),
            models.CheckConstraint(
                condition=Q(status__in=TeamStatus.values),
                name="teams_team_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="teams_team_version_gte_1",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "status"], name="teams_team_org_status_idx"),
            models.Index(fields=["next_wake_at"], name="teams_team_wake_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.active_runtime_binding_id:
            binding = self.active_runtime_binding
            if binding.organization_id != self.organization_id or binding.team_id != self.id:
                errors["active_runtime_binding"] = (
                    "Active runtime binding must belong to this organization and team."
                )
            if binding.observed_state == "STOPPED":
                errors["active_runtime_binding"] = "A stopped runtime binding cannot be active."
        if self.last_team_run_id:
            team_run = self.last_team_run
            if team_run.organization_id != self.organization_id or team_run.team_id != self.id:
                errors["last_team_run"] = "Last team run must belong to this organization and team."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.organization_id}:{self.status}"


class GrowthMandate(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="growth_mandates",
    )
    company_growth_team = models.ForeignKey(
        CompanyGrowthTeam,
        on_delete=models.PROTECT,
        related_name="mandates",
    )
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)

    portfolio_scope = models.JSONField(default=dict, blank=True)
    allowed_product_ids = models.JSONField(null=True, blank=True)
    excluded_product_ids = models.JSONField(default=list, blank=True)
    allowed_regions = models.JSONField(default=list, blank=True)
    blocked_regions = models.JSONField(default=list, blank=True)
    blocked_industries = models.JSONField(default=list, blank=True)
    allowed_account_types = models.JSONField(default=list, blank=True)
    allowed_channels = models.JSONField(default=list, blank=True)

    daily_delivery_limit = models.PositiveIntegerField(default=0)
    total_budget = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    budget_period = models.CharField(max_length=32)
    max_followups = models.PositiveSmallIntegerField(default=0)
    allowed_claim_policy = models.JSONField(default=dict, blank=True)
    handoff_rules = models.JSONField(default=dict, blank=True)

    allow_auto_create_experiment = models.BooleanField(default=False)
    allow_auto_promote = models.BooleanField(default=False)
    max_active_experiments = models.PositiveSmallIntegerField(default=1)
    max_active_programs = models.PositiveSmallIntegerField(default=1)
    experiment_budget_cap = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    program_budget_cap = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    auto_expand_policy = models.JSONField(default=dict, blank=True)

    effective_from = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=MandateStatus,
        default=MandateStatus.DRAFT,
    )
    version = models.PositiveBigIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="successors",
        null=True,
        blank=True,
    )
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="activated_growth_mandates",
        null=True,
        blank=True,
    )
    activated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company_growth_team", "execution_mode", "version"],
                name="teams_mandate_team_mode_ver_uniq",
            ),
            models.UniqueConstraint(
                fields=["company_growth_team", "execution_mode"],
                condition=Q(status__in=[MandateStatus.ACTIVE, MandateStatus.PAUSED]),
                name="teams_one_current_mandate",
            ),
            models.CheckConstraint(
                condition=Q(execution_mode__in=ExecutionMode.values),
                name="teams_mandate_mode_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=MandateStatus.values),
                name="teams_mandate_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="teams_mandate_version_gte_1",
            ),
            models.CheckConstraint(
                condition=Q(total_budget__gte=0),
                name="teams_mandate_budget_nonneg",
            ),
            models.CheckConstraint(
                condition=Q(experiment_budget_cap__gte=0) & Q(program_budget_cap__gte=0),
                name="teams_mandate_caps_nonneg",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("effective_from")),
                name="teams_mandate_expiry_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="teams_mandate_org_mode_idx",
            ),
            models.Index(fields=["expires_at", "status"], name="teams_mandate_expiry_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.company_growth_team_id:
            team = self.company_growth_team
            if team.organization_id != self.organization_id:
                errors["company_growth_team"] = (
                    "Growth mandate and team must belong to the same organization."
                )
        if self.supersedes_id:
            previous = self.supersedes
            if (
                previous.organization_id != self.organization_id
                or previous.company_growth_team_id != self.company_growth_team_id
                or previous.execution_mode != self.execution_mode
            ):
                errors["supersedes"] = (
                    "A mandate can only supersede a version for the same organization, "
                    "team, and mode."
                )
            elif previous.version >= self.version:
                errors["version"] = "A superseding mandate must have a greater version."
        if self.expires_at and self.expires_at <= self.effective_from:
            errors["expires_at"] = "Expiry must be later than the effective time."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.company_growth_team_id}:{self.execution_mode}:v{self.version}"
