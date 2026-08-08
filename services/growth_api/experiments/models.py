from __future__ import annotations

import uuid
from datetime import UTC

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q

from common.models import TimeStampedUUIDModel
from portfolio.contracts import canonical_sha256
from portfolio.models import ProductMarketHypothesisStatus
from teams.models import ExecutionMode

sha256_validator = RegexValidator(
    regex=r"^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)


class MarketExperimentStatus(models.TextChoices):
    PLANNED = "PLANNED", "Planned"
    READY = "READY", "Ready"
    RUNNING = "RUNNING", "Running"
    EVALUATING = "EVALUATING", "Evaluating"
    PAUSED = "PAUSED", "Paused"
    PROMOTED = "PROMOTED", "Promoted"
    ITERATING = "ITERATING", "Iterating"
    STOPPED = "STOPPED", "Stopped"
    INCONCLUSIVE = "INCONCLUSIVE", "Inconclusive"
    REVIEW = "REVIEW", "Review"
    FAILED = "FAILED", "Failed"
    CANCELLED = "CANCELLED", "Cancelled"


class GrowthProgramStatus(models.TextChoices):
    RAMPING = "RAMPING", "Ramping"
    ACTIVE = "ACTIVE", "Active"
    THROTTLED = "THROTTLED", "Throttled"
    PAUSED = "PAUSED", "Paused"
    REVIEW = "REVIEW", "Review"
    INVALIDATED = "INVALIDATED", "Invalidated"
    RETIRED = "RETIRED", "Retired"


class AutopilotCampaignStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    PAUSED = "PAUSED", "Paused"
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"
    CANCELLED = "CANCELLED", "Cancelled"


class GraduationDecisionType(models.TextChoices):
    PROMOTE = "PROMOTE", "Promote"
    ITERATE = "ITERATE", "Iterate"
    STOP = "STOP", "Stop"
    INCONCLUSIVE = "INCONCLUSIVE", "Inconclusive"
    REVIEW = "REVIEW", "Review"


class GraduationDecisionActor(models.TextChoices):
    RULE = "RULE", "Rule"
    HUMAN = "HUMAN", "Human"


class SimulationClockCheckpointKind(models.TextChoices):
    DELIVERY = "DELIVERY", "Delivery"
    ENGAGEMENT_EVENT = "ENGAGEMENT_EVENT", "Engagement event"
    FOLLOWUP_TIMER = "FOLLOWUP_TIMER", "Follow-up timer"
    EVALUATION_DEADLINE = "EVALUATION_DEADLINE", "Evaluation deadline"


EXPERIMENT_PAUSABLE_STATUSES = (
    MarketExperimentStatus.READY,
    MarketExperimentStatus.RUNNING,
    MarketExperimentStatus.EVALUATING,
)
EXPERIMENT_OPEN_STATUSES = (
    MarketExperimentStatus.PLANNED,
    MarketExperimentStatus.READY,
    MarketExperimentStatus.RUNNING,
    MarketExperimentStatus.EVALUATING,
    MarketExperimentStatus.PAUSED,
    MarketExperimentStatus.REVIEW,
)
EXPERIMENT_TERMINAL_STATUSES = (
    MarketExperimentStatus.PROMOTED,
    MarketExperimentStatus.ITERATING,
    MarketExperimentStatus.STOPPED,
    MarketExperimentStatus.INCONCLUSIVE,
    MarketExperimentStatus.FAILED,
    MarketExperimentStatus.CANCELLED,
)
PROGRAM_RESUMABLE_STATUSES = (
    GrowthProgramStatus.RAMPING,
    GrowthProgramStatus.ACTIVE,
    GrowthProgramStatus.THROTTLED,
)
PROGRAM_TERMINAL_STATUSES = (
    GrowthProgramStatus.INVALIDATED,
    GrowthProgramStatus.RETIRED,
)
CAMPAIGN_TERMINAL_STATUSES = (
    AutopilotCampaignStatus.COMPLETED,
    AutopilotCampaignStatus.FAILED,
    AutopilotCampaignStatus.CANCELLED,
)


def _immutable_field_errors(
    instance: models.Model,
    field_names: tuple[str, ...],
) -> dict[str, str]:
    if not instance.pk:
        return {}
    stored = type(instance)._base_manager.filter(pk=instance.pk).values(*field_names).first()
    if not stored:
        return {}
    return {
        field: "This pinned lineage/configuration value is immutable."
        for field in field_names
        if stored[field] != getattr(instance, field)
    }


def _mode_scope_errors(
    instance: ExperimentModeBoundModel,
    field_name: str,
    related: models.Model,
) -> dict[str, str]:
    errors: dict[str, str] = {}
    if getattr(related, "organization_id", None) != instance.organization_id:
        errors[field_name] = "Related record must belong to the same organization."
        return errors
    if hasattr(related, "execution_mode") and related.execution_mode != instance.execution_mode:
        errors[field_name] = "Related record must use the same execution mode."
    if hasattr(related, "simulation") and related.simulation != instance.simulation:
        errors[field_name] = "Related record must use the same simulation context."
    if hasattr(related, "scenario_id") and related.scenario_id != instance.scenario_id:
        errors[field_name] = "Related record must use the same scenario."
    return errors


def _mapping_error(value, field_name: str, *, allow_empty: bool) -> dict[str, str]:
    if not isinstance(value, dict):
        return {field_name: "Value must be a JSON object."}
    if not allow_empty and not value:
        return {field_name: "Value must not be empty."}
    return {}


def _list_error(value, field_name: str, *, allow_empty: bool) -> dict[str, str]:
    if not isinstance(value, list):
        return {field_name: "Value must be a JSON array."}
    if not allow_empty and not value:
        return {field_name: "Value must not be empty."}
    return {}


class ExperimentModeBoundModel(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    simulation = models.BooleanField(default=False)
    scenario = models.ForeignKey(
        "portfolio.SimulationScenario",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
        null=True,
        blank=True,
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode__in=ExecutionMode.values),
                name="%(app_label)s_%(class)s_mode_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(simulation=False, scenario__isnull=True)
                    | Q(
                        simulation=True,
                        scenario__isnull=False,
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
            errors["scenario"] = "Simulation records require a scenario, and vice versa."
        if self.execution_mode == ExecutionMode.LIVE and self.simulation:
            errors["simulation"] = "LIVE records cannot use simulation context."
        if self.scenario_id:
            scenario = self.scenario
            if scenario.organization_id != self.organization_id:
                errors["scenario"] = "Scenario must belong to the same organization."
            elif scenario.execution_mode != self.execution_mode:
                errors["scenario"] = "Scenario must use the same execution mode."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "organization_id",
                    "execution_mode",
                    "simulation",
                    "scenario_id",
                    "correlation_id",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class MarketExperiment(ExperimentModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="market_experiments",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="market_experiments",
    )
    mandate_version = models.PositiveBigIntegerField()
    hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="market_experiments",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="market_experiments",
    )
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="market_experiments",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    operation_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=71, validators=[sha256_validator])
    version = models.PositiveBigIntegerField(default=1)
    experiment_budget = models.DecimalField(max_digits=18, decimal_places=2)
    target_sample_size = models.PositiveIntegerField()
    daily_delivery_limit = models.PositiveIntegerField()
    success_criteria = models.JSONField(default=dict)
    stop_conditions = models.JSONField(default=dict)
    started_at = models.DateTimeField(null=True, blank=True)
    evaluation_due_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    statistics = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16,
        choices=MarketExperimentStatus,
        default=MarketExperimentStatus.PLANNED,
    )
    paused_from_status = models.CharField(
        max_length=16,
        choices=MarketExperimentStatus,
        null=True,
        blank=True,
    )

    IMMUTABLE_FIELDS = (
        "team_id",
        "mandate_id",
        "mandate_version",
        "hypothesis_id",
        "product_snapshot_id",
        "runtime_binding_id",
        "activation_epoch",
        "binding_generation",
        "operation_key",
        "request_fingerprint",
        "version",
        "experiment_budget",
        "target_sample_size",
        "daily_delivery_limit",
        "success_criteria",
        "stop_conditions",
        "evaluation_due_at",
    )

    class Meta(ExperimentModeBoundModel.Meta):
        constraints = [
            *ExperimentModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(status__in=MarketExperimentStatus.values),
                name="exp_market_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(experiment_budget__gt=0)
                    & Q(target_sample_size__gte=1)
                    & Q(daily_delivery_limit__gte=1)
                ),
                name="exp_market_limits_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(version__gte=1)
                    & Q(mandate_version__gte=1)
                    & Q(activation_epoch__gte=1)
                    & Q(binding_generation__gte=1)
                ),
                name="exp_market_versions_positive",
            ),
            models.CheckConstraint(
                condition=~Q(operation_key=""),
                name="exp_market_operation_nonempty",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=MarketExperimentStatus.PAUSED,
                        paused_from_status__in=EXPERIMENT_PAUSABLE_STATUSES,
                    )
                    | (
                        ~Q(status=MarketExperimentStatus.PAUSED)
                        & Q(paused_from_status__isnull=True)
                    )
                ),
                name="exp_market_pause_origin",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=EXPERIMENT_TERMINAL_STATUSES, completed_at__isnull=False)
                    | (~Q(status__in=EXPERIMENT_TERMINAL_STATUSES) & Q(completed_at__isnull=True))
                ),
                name="exp_market_completion_time",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "scenario"],
                condition=Q(simulation=True, status__in=EXPERIMENT_OPEN_STATUSES),
                name="exp_one_sim_active",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode"],
                condition=Q(simulation=False, status__in=EXPERIMENT_OPEN_STATUSES),
                name="exp_one_live_active",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "scenario", "operation_key"],
                condition=Q(simulation=True),
                name="exp_market_sim_op_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "operation_key"],
                condition=Q(simulation=False),
                name="exp_market_live_op_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["hypothesis", "version"],
                name="exp_market_hyp_version_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="exp_market_org_mode_idx",
            ),
            models.Index(
                fields=["evaluation_due_at", "status"],
                name="exp_market_due_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Experiment team must belong to the organization."
        if self.mandate_id:
            mandate = self.mandate
            if (
                mandate.organization_id != self.organization_id
                or mandate.company_growth_team_id != self.team_id
            ):
                errors["mandate"] = "Experiment mandate organization/team mismatch."
            elif mandate.execution_mode != self.execution_mode:
                errors["mandate"] = "Experiment mandate execution mode mismatch."
            if mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version mismatch."
            if self.experiment_budget > mandate.experiment_budget_cap:
                errors["experiment_budget"] = "Experiment budget exceeds the mandate cap."
            if self.experiment_budget > mandate.total_budget:
                errors["experiment_budget"] = "Experiment budget exceeds total mandate budget."
            if self.daily_delivery_limit > mandate.daily_delivery_limit:
                errors["daily_delivery_limit"] = "Daily limit exceeds the mandate limit."
        if self.hypothesis_id:
            hypothesis = self.hypothesis
            errors.update(_mode_scope_errors(self, "hypothesis", hypothesis))
            if hypothesis.team_id != self.team_id:
                errors["hypothesis"] = "Experiment hypothesis team mismatch."
            if (
                hypothesis.mandate_id != self.mandate_id
                or hypothesis.mandate_version != self.mandate_version
            ):
                errors["hypothesis"] = "Experiment hypothesis mandate lineage mismatch."
            if hypothesis.product_snapshot_id != self.product_snapshot_id:
                errors["product_snapshot"] = "Product must match the hypothesis snapshot."
            if self._state.adding and hypothesis.status not in {
                ProductMarketHypothesisStatus.TESTING,
                ProductMarketHypothesisStatus.SELECTED,
            }:
                errors["hypothesis"] = "A new experiment requires a TESTING or SELECTED hypothesis."
        if self.product_snapshot_id:
            errors.update(_mode_scope_errors(self, "product_snapshot", self.product_snapshot))
        if self.runtime_binding_id:
            binding = self.runtime_binding
            errors.update(_mode_scope_errors(self, "runtime_binding", binding))
            if binding.team_id != self.team_id:
                errors["runtime_binding"] = "Runtime binding team mismatch."
            if (
                binding.mandate_id != self.mandate_id
                or binding.mandate_version != self.mandate_version
            ):
                errors["runtime_binding"] = "Runtime binding mandate lineage mismatch."
            if binding.activation_epoch != self.activation_epoch:
                errors["activation_epoch"] = "Pinned activation epoch mismatch."
            if binding.generation != self.binding_generation:
                errors["binding_generation"] = "Pinned binding generation mismatch."
            if binding.correlation_id != self.correlation_id:
                errors["correlation_id"] = "Experiment must retain runtime correlation lineage."
        if self.operation_key != self.operation_key.strip() or not self.operation_key:
            errors["operation_key"] = "Operation key must be non-empty canonical text."
        if self.started_at and self.evaluation_due_at <= self.started_at:
            errors["evaluation_due_at"] = "Evaluation must be due after experiment start."
        if (
            self.status
            in {
                MarketExperimentStatus.RUNNING,
                MarketExperimentStatus.EVALUATING,
                MarketExperimentStatus.REVIEW,
                MarketExperimentStatus.PROMOTED,
                MarketExperimentStatus.ITERATING,
                MarketExperimentStatus.STOPPED,
                MarketExperimentStatus.INCONCLUSIVE,
            }
            and self.started_at is None
        ):
            errors["started_at"] = "This experiment status requires a start time."
        if self.status == MarketExperimentStatus.PAUSED:
            if self.paused_from_status not in EXPERIMENT_PAUSABLE_STATUSES:
                errors["paused_from_status"] = "PAUSED must retain a resumable source status."
            if self.paused_from_status != MarketExperimentStatus.READY and self.started_at is None:
                errors["started_at"] = "A started paused experiment must retain start time."
        elif self.paused_from_status is not None:
            errors["paused_from_status"] = "Only PAUSED can retain paused_from_status."
        terminal = self.status in EXPERIMENT_TERMINAL_STATUSES
        if terminal != bool(self.completed_at):
            errors["completed_at"] = "Only terminal experiments require a completion time."
        errors.update(_mapping_error(self.success_criteria, "success_criteria", allow_empty=False))
        errors.update(_mapping_error(self.stop_conditions, "stop_conditions", allow_empty=False))
        errors.update(_mapping_error(self.statistics, "statistics", allow_empty=True))
        errors.update(_immutable_field_errors(self, self.IMMUTABLE_FIELDS))
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class SimulationClockCheckpoint(ExperimentModeBoundModel):
    """Immutable proof that an OFFLINE_REPLAY business instant was reached."""

    experiment = models.ForeignKey(
        MarketExperiment,
        on_delete=models.PROTECT,
        related_name="simulation_clock_checkpoints",
    )
    checkpoint_kind = models.CharField(
        max_length=32,
        choices=SimulationClockCheckpointKind,
    )
    checkpoint_at = models.DateTimeField()
    business_offset_seconds = models.PositiveBigIntegerField()
    source_ref = models.CharField(max_length=512)
    source_state = models.CharField(max_length=64)
    source_receipt_ref = models.CharField(max_length=1024)
    source_hash = models.CharField(max_length=71, validators=[sha256_validator])
    timeline_ref = models.CharField(max_length=1024)
    timeline_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    scenario_version = models.PositiveBigIntegerField()
    scenario_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_fixture_versions = models.JSONField(default=dict)
    checkpoint_version = models.PositiveBigIntegerField(default=1)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(ExperimentModeBoundModel.Meta):
        constraints = [
            *ExperimentModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(checkpoint_kind__in=SimulationClockCheckpointKind.values),
                name="exp_sim_clock_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(checkpoint_version__gte=1) & Q(scenario_version__gte=1),
                name="exp_sim_clock_versions_positive",
            ),
            models.UniqueConstraint(
                fields=["experiment", "source_ref", "source_hash"],
                name="exp_sim_clock_source_hash_uniq",
            ),
            models.UniqueConstraint(
                fields=["experiment", "source_ref", "checkpoint_version"],
                name="exp_sim_clock_source_ver_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["experiment", "checkpoint_at"],
                name="exp_sim_clock_exp_time_idx",
            )
        ]

    def canonical_document(self) -> dict:
        return {
            "schema_version": "simulation-clock-checkpoint-receipt.v1",
            "organization_id": str(self.organization_id),
            "execution_mode": self.execution_mode,
            "correlation_id": str(self.correlation_id),
            "simulation": self.simulation,
            "scenario_id": str(self.scenario_id),
            "experiment_id": str(self.experiment_id),
            "checkpoint_kind": self.checkpoint_kind,
            "checkpoint_at": self.checkpoint_at.astimezone(UTC).isoformat(),
            "business_offset_seconds": self.business_offset_seconds,
            "source_ref": self.source_ref,
            "source_state": self.source_state,
            "source_receipt_ref": self.source_receipt_ref,
            "source_hash": self.source_hash,
            "timeline_ref": self.timeline_ref,
            "timeline_content_hash": self.timeline_content_hash,
            "scenario_version": self.scenario_version,
            "scenario_content_hash": self.scenario_content_hash,
            "provider_fixture_versions": self.provider_fixture_versions,
            "checkpoint_version": self.checkpoint_version,
        }

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.execution_mode != ExecutionMode.DRY_RUN or not self.simulation:
            errors["execution_mode"] = "Clock checkpoints require simulated DRY_RUN scope."
        if self.experiment_id:
            errors.update(_mode_scope_errors(self, "experiment", self.experiment))
            if self.experiment.correlation_id != self.correlation_id:
                errors["correlation_id"] = "Checkpoint must retain experiment correlation."
        if self.scenario_id:
            scenario = self.scenario
            if self.scenario_version != scenario.version:
                errors["scenario_version"] = "Checkpoint Scenario version mismatch."
            if self.scenario_content_hash != scenario.content_hash:
                errors["scenario_content_hash"] = "Checkpoint Scenario hash mismatch."
            if self.provider_fixture_versions != scenario.provider_fixture_versions:
                errors["provider_fixture_versions"] = "Checkpoint fixture versions drifted."
            delta = self.checkpoint_at - scenario.clock_origin
            if delta.total_seconds() < 0 or delta.microseconds:
                errors["checkpoint_at"] = (
                    "Checkpoint must be a non-negative whole-second Scenario instant."
                )
            elif self.business_offset_seconds != int(delta.total_seconds()):
                errors["business_offset_seconds"] = "Checkpoint offset does not match its time."
        for field_name in ("source_ref", "source_state", "source_receipt_ref", "timeline_ref"):
            value = getattr(self, field_name)
            if not value or value != value.strip():
                errors[field_name] = "Checkpoint references must be canonical non-empty text."
        if self.content_hash and self.content_hash != canonical_sha256(self.canonical_document()):
            errors["content_hash"] = "Checkpoint content hash mismatch."
        errors.update(
            _mapping_error(
                self.provider_fixture_versions, "provider_fixture_versions", allow_empty=False
            )
        )
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name != "updated_at"
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.content_hash:
            self.content_hash = canonical_sha256(self.canonical_document())
        if not self._state.adding:
            raise ValidationError("SimulationClockCheckpoint is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("SimulationClockCheckpoint is immutable.")


class GraduationDecision(ExperimentModeBoundModel):
    experiment = models.ForeignKey(
        MarketExperiment,
        on_delete=models.PROTECT,
        related_name="graduation_decisions",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="graduation_decisions",
    )
    mandate_version = models.PositiveBigIntegerField()
    hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="graduation_decisions",
    )
    decision = models.CharField(max_length=16, choices=GraduationDecisionType)
    reason_codes = models.JSONField(default=list)
    evidence_summary = models.JSONField(default=dict)
    business_outcomes = models.JSONField(default=list, blank=True)
    risk_metrics = models.JSONField(default=dict)
    unit_economics = models.JSONField(default=dict)
    input_versions = models.JSONField(default=dict)
    evidence_refs = models.JSONField(default=list)
    result_refs = models.JSONField(default=list)
    recommendation_artifact = models.ForeignKey(
        "team_runtime.AgentArtifact",
        on_delete=models.PROTECT,
        related_name="graduation_recommendations",
        null=True,
        blank=True,
    )
    decided_by = models.CharField(max_length=16, choices=GraduationDecisionActor)
    policy_version = models.CharField(max_length=64)
    policy_input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    policy_output_hash = models.CharField(max_length=71, validators=[sha256_validator])
    operation_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=71, validators=[sha256_validator])
    decision_version = models.PositiveBigIntegerField(default=1)
    supersedes = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="superseding_decision",
        null=True,
        blank=True,
    )
    decision_at = models.DateTimeField()

    class Meta(ExperimentModeBoundModel.Meta):
        constraints = [
            *ExperimentModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(decision__in=GraduationDecisionType.values),
                name="exp_grad_decision_valid",
            ),
            models.CheckConstraint(
                condition=Q(decided_by__in=GraduationDecisionActor.values),
                name="exp_grad_actor_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        decided_by=GraduationDecisionActor.RULE,
                        decision_version=1,
                        supersedes__isnull=True,
                    )
                    | Q(
                        decided_by=GraduationDecisionActor.HUMAN,
                        decision_version__gte=2,
                        supersedes__isnull=False,
                    )
                ),
                name="exp_grad_actor_version_valid",
            ),
            models.CheckConstraint(
                condition=~Q(
                    decided_by=GraduationDecisionActor.HUMAN,
                    decision=GraduationDecisionType.REVIEW,
                ),
                name="exp_grad_human_not_review",
            ),
            models.CheckConstraint(
                condition=~Q(operation_key=""),
                name="exp_grad_operation_nonempty",
            ),
            models.CheckConstraint(
                condition=Q(mandate_version__gte=1) & Q(decision_version__gte=1),
                name="exp_grad_versions_positive",
            ),
            models.UniqueConstraint(
                fields=["experiment", "decision_version"],
                name="exp_grad_exp_version_uniq",
            ),
            models.UniqueConstraint(
                fields=["experiment", "operation_key"],
                name="exp_grad_exp_operation_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "decision"],
                name="exp_grad_org_mode_dec_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.experiment_id:
            errors.update(_mode_scope_errors(self, "experiment", self.experiment))
            if self.experiment.correlation_id != self.correlation_id:
                errors["correlation_id"] = "Decision must retain experiment correlation."
            if (
                self.decided_by == GraduationDecisionActor.RULE
                and self.experiment.status != MarketExperimentStatus.EVALUATING
            ):
                errors["experiment"] = "RULE decisions require an EVALUATING experiment."
            if (
                self.decided_by == GraduationDecisionActor.HUMAN
                and self.experiment.status != MarketExperimentStatus.REVIEW
            ):
                errors["experiment"] = "HUMAN decisions require a REVIEW experiment."
        if self.mandate_id:
            mandate = self.mandate
            if mandate.organization_id != self.organization_id:
                errors["mandate"] = "Decision mandate organization mismatch."
            elif mandate.execution_mode != self.execution_mode:
                errors["mandate"] = "Decision mandate execution mode mismatch."
            if mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.hypothesis_id:
            errors.update(_mode_scope_errors(self, "hypothesis", self.hypothesis))
        if self.experiment_id:
            experiment = self.experiment
            if (
                experiment.mandate_id != self.mandate_id
                or experiment.mandate_version != self.mandate_version
            ):
                errors["mandate"] = "Decision mandate lineage must match the experiment."
            if experiment.hypothesis_id != self.hypothesis_id:
                errors["hypothesis"] = "Decision hypothesis must match the experiment."
        if self.hypothesis_id:
            hypothesis = self.hypothesis
            if (
                hypothesis.mandate_id != self.mandate_id
                or hypothesis.mandate_version != self.mandate_version
            ):
                errors["hypothesis"] = "Decision hypothesis mandate lineage mismatch."
        if self.recommendation_artifact_id:
            artifact = self.recommendation_artifact
            errors.update(_mode_scope_errors(self, "recommendation_artifact", artifact))
            if artifact.correlation_id != self.correlation_id:
                errors["recommendation_artifact"] = (
                    "Recommendation must share the experiment correlation."
                )
            if artifact.team_run.team_id != self.experiment.team_id:
                errors["recommendation_artifact"] = (
                    "Recommendation must belong to the experiment team."
                )
            if artifact.team_run.runtime_binding_id != self.experiment.runtime_binding_id:
                errors["recommendation_artifact"] = (
                    "Recommendation must retain the experiment runtime binding."
                )
            if (
                artifact.team_run.mandate_id != self.experiment.mandate_id
                or artifact.team_run.mandate_version != self.experiment.mandate_version
            ):
                errors["recommendation_artifact"] = (
                    "Recommendation mandate lineage must match the experiment."
                )
        if self.supersedes_id:
            previous = self.supersedes
            errors.update(_mode_scope_errors(self, "supersedes", previous))
            if previous.experiment_id != self.experiment_id:
                errors["supersedes"] = "A decision can only supersede its experiment lineage."
            if (
                previous.mandate_id != self.mandate_id
                or previous.mandate_version != self.mandate_version
                or previous.hypothesis_id != self.hypothesis_id
            ):
                errors["supersedes"] = "A successor must retain mandate and hypothesis lineage."
            if previous.decision != GraduationDecisionType.REVIEW:
                errors["supersedes"] = "Only a REVIEW decision can be superseded."
            if previous.decided_by != GraduationDecisionActor.RULE:
                errors["supersedes"] = "Only a RULE review decision can be superseded."
            if previous.decision_version + 1 != self.decision_version:
                errors["decision_version"] = "A successor must use the next decision version."
        if self.decided_by == GraduationDecisionActor.RULE:
            if self.decision_version != 1 or self.supersedes_id is not None:
                errors["decided_by"] = "RULE owns only the first immutable decision."
        elif self.decided_by == GraduationDecisionActor.HUMAN:
            if self.decision == GraduationDecisionType.REVIEW:
                errors["decision"] = "A HUMAN decision must resolve REVIEW."
            if self.decision_version < 2 or self.supersedes_id is None:
                errors["decided_by"] = "HUMAN decisions must supersede REVIEW."
        if not self.operation_key or self.operation_key != self.operation_key.strip():
            errors["operation_key"] = "Operation key must be non-empty canonical text."
        if not self.policy_version:
            errors["policy_version"] = "Policy version is required."
        errors.update(_list_error(self.reason_codes, "reason_codes", allow_empty=False))
        errors.update(_mapping_error(self.evidence_summary, "evidence_summary", allow_empty=False))
        errors.update(_list_error(self.business_outcomes, "business_outcomes", allow_empty=True))
        errors.update(_mapping_error(self.risk_metrics, "risk_metrics", allow_empty=False))
        errors.update(_mapping_error(self.unit_economics, "unit_economics", allow_empty=False))
        errors.update(_mapping_error(self.input_versions, "input_versions", allow_empty=False))
        errors.update(_list_error(self.evidence_refs, "evidence_refs", allow_empty=False))
        errors.update(_list_error(self.result_refs, "result_refs", allow_empty=False))
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name != "updated_at"
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("GraduationDecision is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("GraduationDecision is immutable.")


class GrowthProgram(ExperimentModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="growth_programs",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="growth_programs",
    )
    mandate_version = models.PositiveBigIntegerField()
    source_experiment = models.OneToOneField(
        MarketExperiment,
        on_delete=models.PROTECT,
        related_name="growth_program",
    )
    hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="growth_programs",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="growth_programs",
    )
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="growth_programs",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    version = models.PositiveBigIntegerField(default=1)
    validated_playbook = models.JSONField(default=dict)
    program_budget_cap = models.DecimalField(max_digits=18, decimal_places=2)
    daily_delivery_limit = models.PositiveIntegerField()
    max_active_campaigns = models.PositiveSmallIntegerField(default=1)
    revalidation_rules = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16,
        choices=GrowthProgramStatus,
        default=GrowthProgramStatus.RAMPING,
    )
    paused_from_status = models.CharField(
        max_length=16,
        choices=GrowthProgramStatus,
        null=True,
        blank=True,
    )
    review_from_status = models.CharField(
        max_length=16,
        choices=GrowthProgramStatus,
        null=True,
        blank=True,
    )
    started_at = models.DateTimeField()
    last_validated_at = models.DateTimeField()
    retired_at = models.DateTimeField(null=True, blank=True)
    statistics = models.JSONField(default=dict, blank=True)

    IMMUTABLE_FIELDS = (
        "team_id",
        "mandate_id",
        "mandate_version",
        "source_experiment_id",
        "hypothesis_id",
        "product_snapshot_id",
        "runtime_binding_id",
        "activation_epoch",
        "binding_generation",
        "version",
        "validated_playbook",
        "program_budget_cap",
        "daily_delivery_limit",
        "max_active_campaigns",
        "revalidation_rules",
        "started_at",
    )

    class Meta(ExperimentModeBoundModel.Meta):
        constraints = [
            *ExperimentModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(status__in=GrowthProgramStatus.values),
                name="exp_program_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(program_budget_cap__gt=0)
                    & Q(daily_delivery_limit__gte=1)
                    & Q(max_active_campaigns__gte=1)
                ),
                name="exp_program_limits_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(version__gte=1)
                    & Q(mandate_version__gte=1)
                    & Q(activation_epoch__gte=1)
                    & Q(binding_generation__gte=1)
                ),
                name="exp_program_versions_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=GrowthProgramStatus.PAUSED,
                        paused_from_status__in=PROGRAM_RESUMABLE_STATUSES,
                        review_from_status__isnull=True,
                    )
                    | (~Q(status=GrowthProgramStatus.PAUSED) & Q(paused_from_status__isnull=True))
                ),
                name="exp_program_pause_origin",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=GrowthProgramStatus.REVIEW,
                        review_from_status__in=PROGRAM_RESUMABLE_STATUSES,
                        paused_from_status__isnull=True,
                    )
                    | (~Q(status=GrowthProgramStatus.REVIEW) & Q(review_from_status__isnull=True))
                ),
                name="exp_program_review_origin",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=PROGRAM_TERMINAL_STATUSES, retired_at__isnull=False)
                    | (~Q(status__in=PROGRAM_TERMINAL_STATUSES) & Q(retired_at__isnull=True))
                ),
                name="exp_program_retired_time",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="exp_program_org_mode_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Program team must belong to the organization."
        if self.mandate_id:
            mandate = self.mandate
            if (
                mandate.organization_id != self.organization_id
                or mandate.company_growth_team_id != self.team_id
            ):
                errors["mandate"] = "Program mandate organization/team mismatch."
            elif mandate.execution_mode != self.execution_mode:
                errors["mandate"] = "Program mandate execution mode mismatch."
            if mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version mismatch."
            if self.program_budget_cap > mandate.program_budget_cap:
                errors["program_budget_cap"] = "Program budget exceeds the mandate cap."
            if self.program_budget_cap > mandate.total_budget:
                errors["program_budget_cap"] = "Program budget exceeds total mandate budget."
            if self.daily_delivery_limit > mandate.daily_delivery_limit:
                errors["daily_delivery_limit"] = "Daily limit exceeds the mandate limit."
        if self.source_experiment_id:
            source = self.source_experiment
            errors.update(_mode_scope_errors(self, "source_experiment", source))
            if source.team_id != self.team_id:
                errors["source_experiment"] = "Source experiment team mismatch."
            if (
                source.mandate_id != self.mandate_id
                or source.mandate_version != self.mandate_version
                or source.hypothesis_id != self.hypothesis_id
                or source.product_snapshot_id != self.product_snapshot_id
            ):
                errors["source_experiment"] = "Program source lineage mismatch."
            if self._state.adding and source.status != MarketExperimentStatus.PROMOTED:
                errors["source_experiment"] = "A new program requires a PROMOTED experiment."
        if self.hypothesis_id:
            errors.update(_mode_scope_errors(self, "hypothesis", self.hypothesis))
            if self.hypothesis.team_id != self.team_id:
                errors["hypothesis"] = "Program hypothesis team mismatch."
            if self.hypothesis.product_snapshot_id != self.product_snapshot_id:
                errors["product_snapshot"] = "Program product must match the hypothesis."
            if (
                self._state.adding
                and self.hypothesis.status != ProductMarketHypothesisStatus.VALIDATED
            ):
                errors["hypothesis"] = "A new program requires a VALIDATED hypothesis."
        if self.product_snapshot_id:
            errors.update(_mode_scope_errors(self, "product_snapshot", self.product_snapshot))
        if self.runtime_binding_id:
            binding = self.runtime_binding
            errors.update(_mode_scope_errors(self, "runtime_binding", binding))
            if binding.team_id != self.team_id:
                errors["runtime_binding"] = "Runtime binding team mismatch."
            if (
                binding.mandate_id != self.mandate_id
                or binding.mandate_version != self.mandate_version
            ):
                errors["runtime_binding"] = "Runtime binding mandate lineage mismatch."
            if binding.activation_epoch != self.activation_epoch:
                errors["activation_epoch"] = "Pinned activation epoch mismatch."
            if binding.generation != self.binding_generation:
                errors["binding_generation"] = "Pinned binding generation mismatch."
            if binding.correlation_id != self.correlation_id:
                errors["correlation_id"] = "Program must retain runtime correlation lineage."
        if self.last_validated_at < self.started_at:
            errors["last_validated_at"] = "Validation time cannot precede program start."
        if self.status == GrowthProgramStatus.PAUSED:
            if self.paused_from_status not in PROGRAM_RESUMABLE_STATUSES:
                errors["paused_from_status"] = "PAUSED must retain a resumable source status."
            if self.review_from_status is not None:
                errors["review_from_status"] = "PAUSED cannot retain review_from_status."
        elif self.paused_from_status is not None:
            errors["paused_from_status"] = "Only PAUSED can retain paused_from_status."
        if self.status == GrowthProgramStatus.REVIEW:
            if self.review_from_status not in PROGRAM_RESUMABLE_STATUSES:
                errors["review_from_status"] = "REVIEW must retain a resumable source status."
            if self.paused_from_status is not None:
                errors["paused_from_status"] = "REVIEW cannot retain paused_from_status."
        elif self.review_from_status is not None:
            errors["review_from_status"] = "Only REVIEW can retain review_from_status."
        terminal = self.status in PROGRAM_TERMINAL_STATUSES
        if terminal != bool(self.retired_at):
            errors["retired_at"] = "Only terminal programs require a retired time."
        errors.update(
            _mapping_error(self.validated_playbook, "validated_playbook", allow_empty=False)
        )
        errors.update(
            _mapping_error(self.revalidation_rules, "revalidation_rules", allow_empty=False)
        )
        errors.update(_mapping_error(self.statistics, "statistics", allow_empty=True))
        errors.update(_immutable_field_errors(self, self.IMMUTABLE_FIELDS))
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class AutopilotCampaign(ExperimentModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="autopilot_campaigns",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="autopilot_campaigns",
    )
    mandate_version = models.PositiveBigIntegerField()
    hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="autopilot_campaigns",
    )
    experiment = models.ForeignKey(
        MarketExperiment,
        on_delete=models.PROTECT,
        related_name="campaigns",
        null=True,
        blank=True,
    )
    growth_program = models.ForeignKey(
        GrowthProgram,
        on_delete=models.PROTECT,
        related_name="campaigns",
        null=True,
        blank=True,
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="autopilot_campaigns",
    )
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="autopilot_campaigns",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    operation_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=71, validators=[sha256_validator])
    version = models.PositiveBigIntegerField(default=1)
    batch_ordinal = models.PositiveIntegerField(default=1)
    execution_plan = models.JSONField(default=dict)
    target_count = models.PositiveIntegerField()
    budget_cap = models.DecimalField(max_digits=18, decimal_places=2)
    status = models.CharField(
        max_length=16,
        choices=AutopilotCampaignStatus,
        default=AutopilotCampaignStatus.QUEUED,
    )
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    statistics = models.JSONField(default=dict, blank=True)

    IMMUTABLE_FIELDS = (
        "team_id",
        "mandate_id",
        "mandate_version",
        "hypothesis_id",
        "experiment_id",
        "growth_program_id",
        "product_snapshot_id",
        "runtime_binding_id",
        "activation_epoch",
        "binding_generation",
        "operation_key",
        "request_fingerprint",
        "version",
        "batch_ordinal",
        "execution_plan",
        "target_count",
        "budget_cap",
    )

    class Meta(ExperimentModeBoundModel.Meta):
        constraints = [
            *ExperimentModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(status__in=AutopilotCampaignStatus.values),
                name="exp_campaign_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(budget_cap__gt=0)
                    & Q(target_count__gte=1)
                    & Q(version__gte=1)
                    & Q(batch_ordinal__gte=1)
                    & Q(mandate_version__gte=1)
                    & Q(activation_epoch__gte=1)
                    & Q(binding_generation__gte=1)
                ),
                name="exp_campaign_limits_positive",
            ),
            models.CheckConstraint(
                condition=~Q(operation_key=""),
                name="exp_campaign_operation_nonempty",
            ),
            models.CheckConstraint(
                condition=(
                    Q(experiment__isnull=False, growth_program__isnull=True)
                    | Q(experiment__isnull=True, growth_program__isnull=False)
                ),
                name="exp_campaign_parent_xor",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=CAMPAIGN_TERMINAL_STATUSES, completed_at__isnull=False)
                    | (~Q(status__in=CAMPAIGN_TERMINAL_STATUSES) & Q(completed_at__isnull=True))
                ),
                name="exp_campaign_completion_time",
            ),
            models.UniqueConstraint(
                fields=["experiment", "batch_ordinal"],
                condition=Q(experiment__isnull=False),
                name="exp_campaign_exp_batch_uniq",
            ),
            models.UniqueConstraint(
                fields=["growth_program", "batch_ordinal"],
                condition=Q(growth_program__isnull=False),
                name="exp_campaign_prog_batch_uniq",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "scenario", "operation_key"],
                condition=Q(simulation=True),
                name="exp_campaign_sim_op_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "operation_key"],
                condition=Q(simulation=False),
                name="exp_campaign_live_op_key_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="exp_campaign_org_mode_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.team_id and self.team.organization_id != self.organization_id:
            errors["team"] = "Campaign team must belong to the organization."
        if self.mandate_id:
            mandate = self.mandate
            if (
                mandate.organization_id != self.organization_id
                or mandate.company_growth_team_id != self.team_id
            ):
                errors["mandate"] = "Campaign mandate organization/team mismatch."
            elif mandate.execution_mode != self.execution_mode:
                errors["mandate"] = "Campaign mandate execution mode mismatch."
            if mandate.version != self.mandate_version:
                errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.hypothesis_id:
            errors.update(_mode_scope_errors(self, "hypothesis", self.hypothesis))
            if self.hypothesis.team_id != self.team_id:
                errors["hypothesis"] = "Campaign hypothesis team mismatch."
            if self.hypothesis.product_snapshot_id != self.product_snapshot_id:
                errors["product_snapshot"] = "Campaign product must match its hypothesis."
        if self.product_snapshot_id:
            errors.update(_mode_scope_errors(self, "product_snapshot", self.product_snapshot))
        parent_count = int(bool(self.experiment_id)) + int(bool(self.growth_program_id))
        if parent_count != 1:
            errors["experiment"] = "Campaign must belong to exactly one experiment or program."
            errors["growth_program"] = "Campaign must belong to exactly one experiment or program."
        parent = self.experiment if self.experiment_id else self.growth_program
        if parent is not None:
            parent_field = "experiment" if self.experiment_id else "growth_program"
            errors.update(_mode_scope_errors(self, parent_field, parent))
            if (
                parent.team_id != self.team_id
                or parent.mandate_id != self.mandate_id
                or parent.mandate_version != self.mandate_version
                or parent.hypothesis_id != self.hypothesis_id
                or parent.product_snapshot_id != self.product_snapshot_id
            ):
                errors[parent_field] = "Campaign parent lineage mismatch."
            parent_budget = (
                parent.experiment_budget if self.experiment_id else parent.program_budget_cap
            )
            if self.budget_cap > parent_budget:
                errors["budget_cap"] = "Campaign budget exceeds its parent budget cap."
            if self.experiment_id and self.target_count > parent.target_sample_size:
                errors["target_count"] = "Campaign target exceeds experiment sample size."
            if self._state.adding:
                if self.experiment_id and parent.status != MarketExperimentStatus.RUNNING:
                    errors["experiment"] = "A new experiment campaign requires RUNNING."
                if self.growth_program_id and parent.status not in PROGRAM_RESUMABLE_STATUSES:
                    errors["growth_program"] = "Program is not accepting new campaigns."
        if self.runtime_binding_id:
            binding = self.runtime_binding
            errors.update(_mode_scope_errors(self, "runtime_binding", binding))
            if binding.team_id != self.team_id:
                errors["runtime_binding"] = "Runtime binding team mismatch."
            if (
                binding.mandate_id != self.mandate_id
                or binding.mandate_version != self.mandate_version
            ):
                errors["runtime_binding"] = "Runtime binding mandate lineage mismatch."
            if binding.activation_epoch != self.activation_epoch:
                errors["activation_epoch"] = "Pinned activation epoch mismatch."
            if binding.generation != self.binding_generation:
                errors["binding_generation"] = "Pinned binding generation mismatch."
            if binding.correlation_id != self.correlation_id:
                errors["correlation_id"] = "Campaign must retain runtime correlation lineage."
        if self.operation_key != self.operation_key.strip() or not self.operation_key:
            errors["operation_key"] = "Operation key must be non-empty canonical text."
        if (
            self.status
            in {
                AutopilotCampaignStatus.RUNNING,
                AutopilotCampaignStatus.PAUSED,
                AutopilotCampaignStatus.COMPLETED,
            }
            and self.started_at is None
        ):
            errors["started_at"] = "This campaign status requires a start time."
        terminal = self.status in CAMPAIGN_TERMINAL_STATUSES
        if terminal != bool(self.completed_at):
            errors["completed_at"] = "Only terminal campaigns require a completion time."
        errors.update(_mapping_error(self.execution_plan, "execution_plan", allow_empty=False))
        errors.update(_mapping_error(self.statistics, "statistics", allow_empty=True))
        errors.update(_immutable_field_errors(self, self.IMMUTABLE_FIELDS))
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)
