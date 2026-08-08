import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from common.models import TimeStampedUUIDModel
from teams.models import ExecutionMode


class ExecutionProfile(models.TextChoices):
    RUNTIME_PROBE = "RUNTIME_PROBE", "Runtime probe"
    OFFLINE_REPLAY = "OFFLINE_REPLAY", "Offline replay"
    CONNECTED_AI = "CONNECTED_AI", "Connected AI"
    SANDBOX_CONTROLLED = "SANDBOX_CONTROLLED", "Sandbox controlled"
    LIVE_SHADOW = "LIVE_SHADOW", "Live shadow"
    LIVE_CANARY = "LIVE_CANARY", "Live canary"
    LIVE_ACTIVE = "LIVE_ACTIVE", "Live active"


class RuntimeDesiredState(models.TextChoices):
    RUNNING = "RUNNING", "Running"
    PAUSED = "PAUSED", "Paused"
    STOPPED = "STOPPED", "Stopped"


class RuntimeObservedState(models.TextChoices):
    PROVISIONED = "PROVISIONED", "Provisioned"
    STARTING = "STARTING", "Starting"
    RUNNING = "RUNNING", "Running"
    DRAINING = "DRAINING", "Draining"
    PAUSED = "PAUSED", "Paused"
    DEGRADED = "DEGRADED", "Degraded"
    STOPPING = "STOPPING", "Stopping"
    STOPPED = "STOPPED", "Stopped"


class TeamRunTriggerType(models.TextChoices):
    ACTIVATION = "ACTIVATION", "Activation"
    MANUAL_WAKE = "MANUAL_WAKE", "Manual wake"
    TEAM_EVENT = "TEAM_EVENT", "Team event"
    SCHEDULED = "SCHEDULED", "Scheduled"
    RECOVERY = "RECOVERY", "Recovery"
    RUNTIME_PROBE = "RUNTIME_PROBE", "Runtime probe"


class TeamRunStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    COMPLETED = "COMPLETED", "Completed"
    CANCELLED = "CANCELLED", "Cancelled"
    FAILED = "FAILED", "Failed"
    TIMED_OUT = "TIMED_OUT", "Timed out"


class TeamRunOutcome(models.TextChoices):
    NOOP = "NOOP", "No-op"
    PROGRESSED = "PROGRESSED", "Progressed"
    BLOCKED = "BLOCKED", "Blocked"
    HANDOFF_CREATED = "HANDOFF_CREATED", "Handoff created"
    DEGRADED = "DEGRADED", "Degraded"


class AgentRole(models.TextChoices):
    GROWTH_LEAD = "GROWTH_LEAD", "Growth lead"
    PORTFOLIO_STRATEGIST = "PORTFOLIO_STRATEGIST", "Portfolio strategist"
    MARKET_RESEARCHER = "MARKET_RESEARCHER", "Market researcher"
    ACCOUNT_RESEARCHER = "ACCOUNT_RESEARCHER", "Account researcher"
    SOURCE_VERIFIER = "SOURCE_VERIFIER", "Source verifier"
    CONTENT_SPECIALIST = "CONTENT_SPECIALIST", "Content specialist"
    EXPERIMENT_MANAGER = "EXPERIMENT_MANAGER", "Experiment manager"
    ENGAGEMENT_AGENT = "ENGAGEMENT_AGENT", "Engagement agent"
    RISK_REVIEWER = "RISK_REVIEWER", "Risk reviewer"


class TeamWorkItemStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    RETRY_WAIT = "RETRY_WAIT", "Retry wait"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"
    CANCELLED = "CANCELLED", "Cancelled"
    SKIPPED = "SKIPPED", "Skipped"


class AgentArtifactStatus(models.TextChoices):
    PRODUCED = "PRODUCED", "Produced"
    ACCEPTED = "ACCEPTED", "Accepted"
    REJECTED = "REJECTED", "Rejected"
    SUPERSEDED = "SUPERSEDED", "Superseded"


class EpistemicClassification(models.TextChoices):
    VERIFIED_FACT = "VERIFIED_FACT", "Verified fact"
    SUPPORTED_INFERENCE = "SUPPORTED_INFERENCE", "Supported inference"
    HYPOTHESIS = "HYPOTHESIS", "Hypothesis"
    UNKNOWN = "UNKNOWN", "Unknown"


class TeamEventStatus(models.TextChoices):
    RECEIVED = "RECEIVED", "Received"
    ACCEPTED = "ACCEPTED", "Accepted"
    PROCESSED = "PROCESSED", "Processed"
    DUPLICATE = "DUPLICATE", "Duplicate"
    REJECTED = "REJECTED", "Rejected"
    DEAD_LETTER = "DEAD_LETTER", "Dead letter"


class MemoryRecordStatus(models.TextChoices):
    CANDIDATE = "CANDIDATE", "Candidate"
    ACTIVE = "ACTIVE", "Active"
    REJECTED = "REJECTED", "Rejected"
    SUPERSEDED = "SUPERSEDED", "Superseded"
    INVALIDATED = "INVALIDATED", "Invalidated"
    EXPIRED = "EXPIRED", "Expired"


class RuntimeCommandType(models.TextChoices):
    START = "START", "Start"
    PAUSE = "PAUSE", "Pause"
    RESUME = "RESUME", "Resume"
    STOP = "STOP", "Stop"
    WAKE = "WAKE", "Wake"
    CANCEL_TEAM_RUN = "CANCEL_TEAM_RUN", "Cancel team run"


class RuntimeCommandStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    OUTBOXED = "OUTBOXED", "Outboxed"
    DELIVERED = "DELIVERED", "Delivered"
    APPLIED = "APPLIED", "Applied"
    FAILED = "FAILED", "Failed"


class CommandActorType(models.TextChoices):
    USER = "USER", "User"
    SYSTEM = "SYSTEM", "System"


class InboxStatus(models.TextChoices):
    RECEIVED = "RECEIVED", "Received"
    DISPATCHING = "DISPATCHING", "Dispatching"
    DISPATCHED = "DISPATCHED", "Dispatched"
    PROCESSED = "PROCESSED", "Processed"
    FAILED = "FAILED", "Failed"
    DEAD_LETTER = "DEAD_LETTER", "Dead letter"


class OutboxStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    DISPATCHING = "DISPATCHING", "Dispatching"
    DELIVERED = "DELIVERED", "Delivered"
    FAILED = "FAILED", "Failed"
    DEAD_LETTER = "DEAD_LETTER", "Dead letter"


class OutboxDestination(models.TextChoices):
    TEMPORAL = "TEMPORAL", "Temporal"


class IdempotencyStatus(models.TextChoices):
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"
    UNKNOWN = "UNKNOWN", "Unknown"


class RuntimeModeBoundModel(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    simulation = models.BooleanField(default=False)
    scenario_id = models.UUIDField(null=True, blank=True)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode__in=ExecutionMode.values),
                name="%(app_label)s_%(class)s_mode_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(simulation=False, scenario_id__isnull=True)
                    | Q(
                        simulation=True,
                        scenario_id__isnull=False,
                        execution_mode__in=[ExecutionMode.DRY_RUN, ExecutionMode.SANDBOX],
                    )
                ),
                name="%(app_label)s_%(class)s_sim_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.simulation != bool(self.scenario_id):
            errors["scenario_id"] = "Simulation records require a scenario, and vice versa."
        if self.execution_mode == ExecutionMode.LIVE and self.simulation:
            errors["simulation"] = "LIVE records cannot contain simulation context."
        if self.pk:
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values("execution_mode", "simulation", "scenario_id")
                .first()
            )
            if stored and any(
                (
                    stored["execution_mode"] != self.execution_mode,
                    stored["simulation"] != self.simulation,
                    stored["scenario_id"] != self.scenario_id,
                )
            ):
                errors["execution_mode"] = "Execution and simulation context is immutable."
        if errors:
            raise ValidationError(errors)


class TeamRuntimeBinding(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="runtime_bindings",
    )
    activation_epoch = models.PositiveBigIntegerField()
    scenario_version = models.PositiveBigIntegerField(null=True, blank=True)
    scenario_content_hash = models.CharField(max_length=128, blank=True)
    execution_profile = models.CharField(max_length=32, choices=ExecutionProfile)
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="runtime_bindings",
    )
    mandate_version = models.PositiveBigIntegerField()
    temporal_namespace = models.CharField(max_length=255)
    task_queue = models.CharField(max_length=255)
    workflow_id = models.CharField(max_length=512, unique=True)
    latest_workflow_run_id = models.CharField(max_length=255, blank=True)
    generation = models.PositiveBigIntegerField(default=1)
    desired_state = models.CharField(
        max_length=16,
        choices=RuntimeDesiredState,
        default=RuntimeDesiredState.RUNNING,
    )
    observed_state = models.CharField(
        max_length=16,
        choices=RuntimeObservedState,
        default=RuntimeObservedState.PROVISIONED,
    )
    last_domain_revision = models.PositiveBigIntegerField(default=0)
    last_event_id = models.UUIDField(null=True, blank=True)
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["team", "activation_epoch"],
                name="runtime_binding_team_epoch_uniq",
            ),
            models.UniqueConstraint(
                fields=["team"],
                condition=~Q(observed_state=RuntimeObservedState.STOPPED),
                name="runtime_one_open_binding_team",
            ),
            models.CheckConstraint(
                condition=Q(execution_profile__in=ExecutionProfile.values),
                name="runtime_binding_profile_valid",
            ),
            models.CheckConstraint(
                condition=Q(desired_state__in=RuntimeDesiredState.values),
                name="runtime_binding_desired_valid",
            ),
            models.CheckConstraint(
                condition=Q(observed_state__in=RuntimeObservedState.values),
                name="runtime_binding_observed_valid",
            ),
            models.CheckConstraint(
                condition=Q(activation_epoch__gte=1) & Q(generation__gte=1),
                name="runtime_binding_fences_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        execution_mode=ExecutionMode.DRY_RUN,
                        execution_profile=ExecutionProfile.RUNTIME_PROBE,
                        simulation=False,
                        scenario_id__isnull=True,
                        scenario_version__isnull=True,
                        scenario_content_hash="",
                    )
                    | Q(
                        execution_mode=ExecutionMode.DRY_RUN,
                        execution_profile__in=[
                            ExecutionProfile.OFFLINE_REPLAY,
                            ExecutionProfile.CONNECTED_AI,
                        ],
                        simulation=True,
                        scenario_id__isnull=False,
                        scenario_version__isnull=False,
                    )
                    & ~Q(scenario_content_hash="")
                    | Q(
                        execution_mode=ExecutionMode.SANDBOX,
                        execution_profile=ExecutionProfile.SANDBOX_CONTROLLED,
                        simulation=True,
                        scenario_id__isnull=False,
                        scenario_version__isnull=False,
                    )
                    & ~Q(scenario_content_hash="")
                    | Q(
                        execution_mode=ExecutionMode.LIVE,
                        execution_profile__in=[
                            ExecutionProfile.LIVE_SHADOW,
                            ExecutionProfile.LIVE_CANARY,
                            ExecutionProfile.LIVE_ACTIVE,
                        ],
                        simulation=False,
                        scenario_id__isnull=True,
                        scenario_version__isnull=True,
                        scenario_content_hash="",
                    )
                ),
                name="runtime_binding_profile_context",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "observed_state"],
                name="runtime_binding_org_mode_idx",
            ),
            models.Index(
                fields=["desired_state", "observed_state", "last_heartbeat_at"],
                name="runtime_binding_reconcile_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Runtime binding and team must belong to the same organization."
        if self.mandate_id:
            mandate = self.mandate
            if (
                mandate.organization_id != self.organization_id
                or mandate.company_growth_team_id != self.team_id
            ):
                errors["mandate"] = (
                    "Runtime binding and mandate must belong to the same organization and team."
                )
            if mandate.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Runtime binding mode must match the mandate."
            if mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version does not match the mandate."
        if errors:
            raise ValidationError(errors)


class TeamRun(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="team_runs",
    )
    runtime_binding = models.ForeignKey(
        TeamRuntimeBinding,
        on_delete=models.PROTECT,
        related_name="team_runs",
    )
    trigger_type = models.CharField(max_length=24, choices=TeamRunTriggerType)
    trigger_event = models.ForeignKey(
        "TeamEvent",
        on_delete=models.PROTECT,
        related_name="triggered_team_runs",
        null=True,
        blank=True,
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="team_runs",
    )
    mandate_version = models.PositiveBigIntegerField()
    portfolio_snapshot_id = models.UUIDField(null=True, blank=True)
    input_cursor = models.CharField(max_length=255, blank=True)
    limits = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16,
        choices=TeamRunStatus,
        default=TeamRunStatus.QUEUED,
    )
    outcome = models.CharField(max_length=24, choices=TeamRunOutcome, blank=True)
    child_workflow_id = models.CharField(max_length=512, unique=True)
    child_workflow_run_id = models.CharField(max_length=255, blank=True)
    usage = models.JSONField(default=dict, blank=True)
    recovery_count = models.PositiveIntegerField(default=0)
    result_refs = models.JSONField(default=list, blank=True)
    error_code = models.CharField(max_length=120, blank=True)
    deadline_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(trigger_type__in=TeamRunTriggerType.values),
                name="runtime_run_trigger_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=TeamRunStatus.values),
                name="runtime_run_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(outcome="") | Q(outcome__in=TeamRunOutcome.values),
                name="runtime_run_outcome_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
                        completed_at__isnull=True,
                    )
                    | Q(
                        status__in=[
                            TeamRunStatus.COMPLETED,
                            TeamRunStatus.CANCELLED,
                            TeamRunStatus.FAILED,
                            TeamRunStatus.TIMED_OUT,
                        ],
                        completed_at__isnull=False,
                    )
                ),
                name="runtime_run_completion_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status", "created_at"],
                name="runtime_run_org_status_idx",
            ),
            models.Index(
                fields=["runtime_binding", "status"],
                name="runtime_run_binding_idx",
            ),
            models.Index(fields=["deadline_at", "status"], name="runtime_run_deadline_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        parents = {
            "team": self.team if self.team_id else None,
            "runtime_binding": self.runtime_binding if self.runtime_binding_id else None,
            "mandate": self.mandate if self.mandate_id else None,
        }
        for field, parent in parents.items():
            if parent and parent.organization_id != self.organization_id:
                errors[field] = (
                    f"{field.replace('_', ' ').title()} must belong to the organization."
                )
        if self.runtime_binding_id:
            if self.runtime_binding.team_id != self.team_id:
                errors["runtime_binding"] = "Runtime binding must belong to the team."
            if self.runtime_binding.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Team run mode must match its runtime binding."
        if self.mandate_id:
            if self.mandate.company_growth_team_id != self.team_id:
                errors["mandate"] = "Mandate must belong to the team."
            if self.mandate.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Team run mode must match its mandate."
            if self.mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version does not match the mandate."
        if errors:
            raise ValidationError(errors)


class TeamWorkItem(RuntimeModeBoundModel):
    team_run = models.ForeignKey(
        TeamRun,
        on_delete=models.PROTECT,
        related_name="work_items",
    )
    parent_work_item = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="child_work_items",
        null=True,
        blank=True,
    )
    assigned_role = models.CharField(max_length=32, choices=AgentRole)
    work_type = models.CharField(max_length=120)
    subject_type = models.CharField(max_length=80)
    subject_id = models.UUIDField()
    input_refs = models.JSONField(default=list, blank=True)
    required_artifact_schema = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=255)
    priority = models.PositiveSmallIntegerField(default=100)
    status = models.CharField(
        max_length=16,
        choices=TeamWorkItemStatus,
        default=TeamWorkItemStatus.QUEUED,
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=1)
    not_before = models.DateTimeField(default=timezone.now)
    deadline_at = models.DateTimeField()
    agent_definition_version = models.CharField(max_length=64)
    prompt_version = models.CharField(max_length=64)
    model_snapshot = models.CharField(max_length=255)
    toolset_version = models.CharField(max_length=64)
    output_artifact_ids = models.JSONField(default=list, blank=True)
    error_code = models.CharField(max_length=120, blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="runtime_workitem_idem_uniq",
            ),
            models.CheckConstraint(
                condition=Q(assigned_role__in=AgentRole.values),
                name="runtime_workitem_role_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=TeamWorkItemStatus.values),
                name="runtime_workitem_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(max_attempts__gte=1) & Q(attempt_count__lte=models.F("max_attempts")),
                name="runtime_workitem_attempt_valid",
            ),
            models.CheckConstraint(
                condition=Q(deadline_at__gt=models.F("not_before")),
                name="runtime_workitem_deadline",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status", "priority"],
                name="runtime_workitem_queue_idx",
            ),
            models.Index(fields=["team_run", "status"], name="runtime_workitem_run_idx"),
            models.Index(fields=["not_before", "status"], name="runtime_workitem_due_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_run_id:
            if self.team_run.organization_id != self.organization_id:
                errors["team_run"] = "Work item and run must belong to the same organization."
            if self.team_run.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Work item mode must match the run."
        if self.parent_work_item_id:
            parent = self.parent_work_item
            if parent.team_run_id != self.team_run_id:
                errors["parent_work_item"] = "Parent work item must belong to the same run."
        if errors:
            raise ValidationError(errors)


class AgentArtifact(RuntimeModeBoundModel):
    team_run = models.ForeignKey(
        TeamRun,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    work_item = models.ForeignKey(
        TeamWorkItem,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    producer_role = models.CharField(max_length=32, choices=AgentRole)
    artifact_type = models.CharField(max_length=120)
    schema_version = models.CharField(max_length=64)
    structured_payload = models.JSONField(default=dict, blank=True)
    source_refs = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    epistemic_classification = models.CharField(
        max_length=32,
        choices=EpistemicClassification,
    )
    model_snapshot = models.CharField(max_length=255)
    prompt_version = models.CharField(max_length=64)
    toolset_version = models.CharField(max_length=64)
    policy_version = models.CharField(max_length=64)
    status = models.CharField(
        max_length=16,
        choices=AgentArtifactStatus,
        default=AgentArtifactStatus.PRODUCED,
    )
    reason_codes = models.JSONField(default=list, blank=True)
    content_hash = models.CharField(max_length=128)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["work_item", "artifact_type", "content_hash"],
                name="runtime_artifact_work_type_hash_uniq",
            ),
            models.CheckConstraint(
                condition=Q(producer_role__in=AgentRole.values),
                name="runtime_artifact_role_valid",
            ),
            models.CheckConstraint(
                condition=Q(epistemic_classification__in=EpistemicClassification.values),
                name="runtime_artifact_epistemic",
            ),
            models.CheckConstraint(
                condition=Q(status__in=AgentArtifactStatus.values),
                name="runtime_artifact_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "artifact_type", "status"],
                name="runtime_artifact_lookup_idx",
            ),
            models.Index(fields=["team_run", "created_at"], name="runtime_artifact_run_idx"),
            models.Index(fields=["content_hash"], name="runtime_artifact_hash_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_run_id:
            if self.team_run.organization_id != self.organization_id:
                errors["team_run"] = "Artifact and run must belong to the same organization."
            if self.team_run.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Artifact mode must match the run."
            if (
                self.team_run.simulation != self.simulation
                or self.team_run.scenario_id != self.scenario_id
                or self.team_run.correlation_id != self.correlation_id
            ):
                errors["team_run"] = "Artifact and run must share the execution context."
        if self.work_item_id:
            if self.work_item.team_run_id != self.team_run_id:
                errors["work_item"] = "Artifact work item must belong to the run."
            if self.work_item.organization_id != self.organization_id:
                errors["work_item"] = "Artifact and work item must share an organization."
            if (
                self.work_item.execution_mode != self.execution_mode
                or self.work_item.simulation != self.simulation
                or self.work_item.scenario_id != self.scenario_id
                or self.work_item.correlation_id != self.correlation_id
            ):
                errors["work_item"] = "Artifact and work item must share the execution context."
            if self.work_item.assigned_role != self.producer_role:
                errors["producer_role"] = (
                    "Artifact producer must match the assigned work item role."
                )
        if errors:
            raise ValidationError(errors)


class ArtifactApplication(RuntimeModeBoundModel):
    artifact = models.ForeignKey(
        AgentArtifact,
        on_delete=models.PROTECT,
        related_name="applications",
    )
    application_type = models.CharField(max_length=120)
    target_entity_type = models.CharField(max_length=80)
    target_entity_id = models.UUIDField()
    target_version = models.PositiveBigIntegerField()
    application_service_version = models.CharField(max_length=64)
    policy_version = models.CharField(max_length=64)
    applied_at = models.DateTimeField(default=timezone.now)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "artifact",
                    "application_type",
                    "target_entity_type",
                    "target_entity_id",
                    "target_version",
                ],
                name="runtime_artifact_application_uniq",
            ),
            models.CheckConstraint(
                condition=Q(target_version__gte=1),
                name="runtime_application_target_ver",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "target_entity_type", "target_entity_id"],
                name="runtime_application_target_idx",
            ),
            models.Index(fields=["artifact", "applied_at"], name="runtime_application_art_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if self.artifact_id and (
            self.artifact.organization_id != self.organization_id
            or self.artifact.execution_mode != self.execution_mode
        ):
            raise ValidationError(
                {"artifact": "Application and artifact must share organization and mode."}
            )


class TeamEvent(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="team_events",
    )
    source_system = models.CharField(max_length=80)
    source_event_id = models.CharField(max_length=255)
    event_type = models.CharField(max_length=120)
    subject_type = models.CharField(max_length=80)
    subject_id = models.UUIDField()
    payload_ref = models.CharField(max_length=1024)
    target_runtime_binding = models.ForeignKey(
        TeamRuntimeBinding,
        on_delete=models.PROTECT,
        related_name="targeted_events",
        null=True,
        blank=True,
    )
    target_generation = models.PositiveBigIntegerField(null=True, blank=True)
    causation_id = models.UUIDField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=16,
        choices=TeamEventStatus,
        default=TeamEventStatus.RECEIVED,
    )
    processed_by_team_run = models.ForeignKey(
        TeamRun,
        on_delete=models.PROTECT,
        related_name="processed_events",
        null=True,
        blank=True,
    )

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "source_system", "source_event_id"],
                name="runtime_event_source_uniq",
            ),
            models.CheckConstraint(
                condition=Q(status__in=TeamEventStatus.values),
                name="runtime_event_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(target_runtime_binding__isnull=True, target_generation__isnull=True)
                    | Q(target_runtime_binding__isnull=False, target_generation__isnull=False)
                ),
                name="runtime_event_target_pair",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=TeamEventStatus.PROCESSED, processed_by_team_run__isnull=False)
                    | ~Q(status=TeamEventStatus.PROCESSED)
                ),
                name="runtime_event_processed_run",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status", "received_at"],
                name="runtime_event_inbox_idx",
            ),
            models.Index(fields=["team", "occurred_at"], name="runtime_event_team_idx"),
            models.Index(
                fields=["target_runtime_binding", "target_generation", "status"],
                name="runtime_event_target_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Event and team must belong to the same organization."
        if self.target_runtime_binding_id:
            binding = self.target_runtime_binding
            if binding.team_id != self.team_id or binding.organization_id != self.organization_id:
                errors["target_runtime_binding"] = (
                    "Target binding must belong to the event organization and team."
                )
            if binding.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Event mode must match its target binding."
        if self.processed_by_team_run_id:
            run = self.processed_by_team_run
            if run.team_id != self.team_id or run.organization_id != self.organization_id:
                errors["processed_by_team_run"] = (
                    "Processing run must belong to the event organization and team."
                )
        if errors:
            raise ValidationError(errors)


class MemoryRecord(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="memory_records",
    )
    scope_type = models.CharField(max_length=80)
    scope_id = models.UUIDField()
    memory_type = models.CharField(max_length=120)
    structured_value = models.JSONField(default=dict, blank=True)
    epistemic_classification = models.CharField(
        max_length=32,
        choices=EpistemicClassification,
    )
    source_refs = models.JSONField(default=list, blank=True)
    source_artifact = models.ForeignKey(
        AgentArtifact,
        on_delete=models.PROTECT,
        related_name="memory_records",
        null=True,
        blank=True,
    )
    business_outcome_ref = models.CharField(max_length=1024, blank=True)
    status = models.CharField(
        max_length=16,
        choices=MemoryRecordStatus,
        default=MemoryRecordStatus.CANDIDATE,
    )
    confidence = models.DecimalField(max_digits=5, decimal_places=4, default=0)
    valid_from = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="successors",
        null=True,
        blank=True,
    )
    created_by_role = models.CharField(max_length=32, choices=AgentRole)
    version = models.PositiveBigIntegerField(default=1)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "team",
                    "execution_mode",
                    "scope_type",
                    "scope_id",
                    "memory_type",
                    "version",
                ],
                name="runtime_memory_version_uniq",
            ),
            models.CheckConstraint(
                condition=Q(epistemic_classification__in=EpistemicClassification.values),
                name="runtime_memory_epistemic",
            ),
            models.CheckConstraint(
                condition=Q(status__in=MemoryRecordStatus.values),
                name="runtime_memory_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(created_by_role__in=AgentRole.values),
                name="runtime_memory_role_valid",
            ),
            models.CheckConstraint(
                condition=Q(confidence__gte=0) & Q(confidence__lte=1),
                name="runtime_memory_confidence",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("valid_from")),
                name="runtime_memory_expiry",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status", "memory_type"],
                name="runtime_memory_lookup_idx",
            ),
            models.Index(
                fields=["team", "scope_type", "scope_id"],
                name="runtime_memory_scope_idx",
            ),
            models.Index(fields=["expires_at", "status"], name="runtime_memory_expiry_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Memory and team must belong to the same organization."
        if self.source_artifact_id:
            artifact = self.source_artifact
            if (
                artifact.organization_id != self.organization_id
                or artifact.execution_mode != self.execution_mode
            ):
                errors["source_artifact"] = (
                    "Source artifact must share the memory organization and mode."
                )
        if self.supersedes_id:
            previous = self.supersedes
            if (
                previous.organization_id != self.organization_id
                or previous.team_id != self.team_id
                or previous.execution_mode != self.execution_mode
                or previous.scope_type != self.scope_type
                or previous.scope_id != self.scope_id
                or previous.memory_type != self.memory_type
            ):
                errors["supersedes"] = "Memory can only supersede the same scoped memory stream."
            elif previous.version >= self.version:
                errors["version"] = "A superseding memory must have a greater version."
        if errors:
            raise ValidationError(errors)


class RuntimeCommand(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="runtime_commands",
    )
    runtime_binding = models.ForeignKey(
        TeamRuntimeBinding,
        on_delete=models.PROTECT,
        related_name="commands",
        null=True,
        blank=True,
    )
    team_run = models.ForeignKey(
        TeamRun,
        on_delete=models.PROTECT,
        related_name="commands",
        null=True,
        blank=True,
    )
    command_type = models.CharField(max_length=24, choices=RuntimeCommandType)
    idempotency_key = models.CharField(max_length=255)
    request_hash = models.CharField(max_length=128)
    payload = models.JSONField(default=dict, blank=True)
    target_generation = models.PositiveBigIntegerField(null=True, blank=True)
    expected_state = models.CharField(max_length=32)
    status = models.CharField(
        max_length=16,
        choices=RuntimeCommandStatus,
        default=RuntimeCommandStatus.PENDING,
    )
    domain_revision = models.PositiveBigIntegerField(default=0)
    actor_type = models.CharField(max_length=16, choices=CommandActorType)
    actor_id = models.CharField(max_length=255, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=120, blank=True)
    error_details = models.JSONField(default=dict, blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="runtime_command_idem_uniq",
            ),
            models.CheckConstraint(
                condition=Q(command_type__in=RuntimeCommandType.values),
                name="runtime_command_type_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=RuntimeCommandStatus.values),
                name="runtime_command_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(actor_type__in=CommandActorType.values),
                name="runtime_command_actor_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(runtime_binding__isnull=True, target_generation__isnull=True)
                    | Q(runtime_binding__isnull=False, target_generation__isnull=False)
                ),
                name="runtime_command_target_pair",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status", "created_at"],
                name="runtime_command_status_idx",
            ),
            models.Index(fields=["runtime_binding", "status"], name="runtime_command_binding_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Command and team must belong to the same organization."
        if self.runtime_binding_id:
            binding = self.runtime_binding
            if binding.team_id != self.team_id or binding.organization_id != self.organization_id:
                errors["runtime_binding"] = (
                    "Command binding must belong to the command organization and team."
                )
            if binding.execution_mode != self.execution_mode:
                errors["execution_mode"] = "Command mode must match the binding."
        if self.team_run_id and self.team_run.team_id != self.team_id:
            errors["team_run"] = "Command run must belong to the command team."
        if errors:
            raise ValidationError(errors)


class RuntimeInboxMessage(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="runtime_inbox_messages",
    )
    runtime_binding = models.ForeignKey(
        TeamRuntimeBinding,
        on_delete=models.PROTECT,
        related_name="inbox_messages",
        null=True,
        blank=True,
    )
    target_generation = models.PositiveBigIntegerField(null=True, blank=True)
    source_system = models.CharField(max_length=80)
    source_message_id = models.CharField(max_length=255)
    message_type = models.CharField(max_length=120)
    schema_version = models.CharField(max_length=64)
    payload_ref = models.CharField(max_length=1024)
    payload_hash = models.CharField(max_length=128)
    status = models.CharField(max_length=16, choices=InboxStatus, default=InboxStatus.RECEIVED)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    available_at = models.DateTimeField(default=timezone.now)
    leased_until = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "source_system", "source_message_id"],
                name="runtime_inbox_source_uniq",
            ),
            models.CheckConstraint(
                condition=Q(status__in=InboxStatus.values),
                name="runtime_inbox_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(max_attempts__gte=1) & Q(attempt_count__lte=models.F("max_attempts")),
                name="runtime_inbox_attempt_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(runtime_binding__isnull=True, target_generation__isnull=True)
                    | Q(runtime_binding__isnull=False, target_generation__isnull=False)
                ),
                name="runtime_inbox_target_pair",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "available_at", "leased_until"],
                name="runtime_inbox_dispatch_idx",
            ),
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="runtime_inbox_org_mode_idx",
            ),
        ]


class RuntimeOutboxMessage(RuntimeModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="runtime_outbox_messages",
    )
    runtime_binding = models.ForeignKey(
        TeamRuntimeBinding,
        on_delete=models.PROTECT,
        related_name="outbox_messages",
        null=True,
        blank=True,
    )
    command = models.ForeignKey(
        RuntimeCommand,
        on_delete=models.PROTECT,
        related_name="outbox_messages",
        null=True,
        blank=True,
    )
    destination = models.CharField(
        max_length=16,
        choices=OutboxDestination,
        default=OutboxDestination.TEMPORAL,
    )
    temporal_namespace = models.CharField(max_length=255)
    workflow_id = models.CharField(max_length=512)
    message_type = models.CharField(max_length=120)
    schema_version = models.CharField(max_length=64)
    payload_ref = models.CharField(max_length=1024)
    payload_hash = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=255)
    status = models.CharField(max_length=16, choices=OutboxStatus, default=OutboxStatus.PENDING)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    available_at = models.DateTimeField(default=timezone.now)
    leased_until = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "destination", "idempotency_key"],
                name="runtime_outbox_idem_uniq",
            ),
            models.CheckConstraint(
                condition=Q(destination__in=OutboxDestination.values),
                name="runtime_outbox_dest_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=OutboxStatus.values),
                name="runtime_outbox_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(max_attempts__gte=1) & Q(attempt_count__lte=models.F("max_attempts")),
                name="runtime_outbox_attempt_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "available_at", "leased_until"],
                name="runtime_outbox_dispatch_idx",
            ),
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="runtime_outbox_org_mode_idx",
            ),
        ]


class IdempotencyRecord(RuntimeModeBoundModel):
    logical_operation_id = models.CharField(max_length=255)
    action_version = models.PositiveBigIntegerField()
    idempotency_key = models.CharField(max_length=255)
    operation_type = models.CharField(max_length=120)
    target_entity_type = models.CharField(max_length=80)
    target_entity_id = models.UUIDField(null=True, blank=True)
    request_hash = models.CharField(max_length=128)
    status = models.CharField(
        max_length=16,
        choices=IdempotencyStatus,
        default=IdempotencyStatus.IN_PROGRESS,
    )
    result_ref = models.CharField(max_length=1024, blank=True)
    error_code = models.CharField(max_length=120, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta(RuntimeModeBoundModel.Meta):
        constraints = [
            *RuntimeModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "logical_operation_id", "action_version"],
                name="runtime_idem_operation_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="runtime_idem_key_uniq",
            ),
            models.CheckConstraint(
                condition=Q(action_version__gte=1),
                name="runtime_idem_action_ver",
            ),
            models.CheckConstraint(
                condition=Q(status__in=IdempotencyStatus.values),
                name="runtime_idem_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("started_at")),
                name="runtime_idem_expiry",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "operation_type", "status"],
                name="runtime_idem_lookup_idx",
            ),
            models.Index(fields=["expires_at", "status"], name="runtime_idem_expiry_idx"),
        ]
