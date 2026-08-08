import hashlib
import json
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.utils.dateparse import parse_datetime
from pydantic import ValidationError as PydanticValidationError

from common.models import TimeStampedUUIDModel
from organizations.models import (
    Membership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from teams.models import ExecutionMode

from .contracts import (
    CatalogPortfolioProductV1,
    canonical_json_bytes,
    canonical_sha256,
    product_snapshot_hash_document,
    recompute_product_snapshot_content_hash,
    validate_catalog_product_snapshot,
)
from .gateway import CatalogPortfolioGatewayError
from .live_readiness_documents import (
    build_live_assessment_document,
    build_live_gate_document,
    build_live_portfolio_snapshot_document,
    build_live_readiness_scope_document,
)
from .readiness import (
    ReadinessContext,
    ReadinessRuleBundle,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from .simulation import (
    SimulationPortfolioManifestItemV1,
    SimulationProductOverrideV1,
    materialize_effective_product_snapshot,
)

sha256_validator = RegexValidator(
    regex=r"^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)

MAX_CATALOG_HASH_CANONICAL_BYTES = 4_194_304


def _json_semantically_equal(left, right) -> bool:
    """Compare JSON values without Python's bool/int equality ambiguity."""

    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    number_types = (int, float, Decimal)
    if isinstance(left, number_types) or isinstance(right, number_types):
        if not isinstance(left, number_types) or not isinstance(right, number_types):
            return False
        try:
            return Decimal(str(left)) == Decimal(str(right))
        except InvalidOperation:
            return False
    if isinstance(left, dict) or isinstance(right, dict):
        if not isinstance(left, dict) or not isinstance(right, dict):
            return False
        return left.keys() == right.keys() and all(
            _json_semantically_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list) or isinstance(right, list):
        return (
            isinstance(left, list)
            and isinstance(right, list)
            and len(left) == len(right)
            and all(
                _json_semantically_equal(left_item, right_item)
                for left_item, right_item in zip(left, right, strict=True)
            )
        )
    return type(left) is type(right) and left == right


def _live_run_has_frozen_evaluation_fence(run) -> bool:
    return (
        run.status == LiveReadinessRunStatus.RUNNING
        and run.evaluated_at is not None
        and run.evaluation_transaction_id is not None
    )


class CatalogLinkStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    DISABLED = "DISABLED", "Disabled"


class CatalogPublicationStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "Published"
    PAUSED = "PAUSED", "Paused"
    ARCHIVED = "ARCHIVED", "Archived"


class CatalogSyncStatus(models.TextChoices):
    IDLE = "IDLE", "Idle"
    SYNCING = "SYNCING", "Syncing"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED", "Reconciliation required"
    FAILED = "FAILED", "Failed"


class CatalogEventReceiptStatus(models.TextChoices):
    RECEIVED = "RECEIVED", "Received"
    APPLIED = "APPLIED", "Applied"
    DUPLICATE = "DUPLICATE", "Duplicate"
    STALE = "STALE", "Stale"
    GAP = "GAP", "Gap"
    CONFLICT = "CONFLICT", "Conflict"
    FAILED = "FAILED", "Failed"
    DEAD_LETTER = "DEAD_LETTER", "Dead letter"


class CatalogProductEventType(models.TextChoices):
    PRODUCT_PUBLISHED = "PRODUCT_PUBLISHED", "Product published"
    PRODUCT_UPDATED = "PRODUCT_UPDATED", "Product updated"
    PRODUCT_ARCHIVED = "PRODUCT_ARCHIVED", "Product archived"
    PRODUCT_CAPACITY_CHANGED = "PRODUCT_CAPACITY_CHANGED", "Product capacity changed"
    PRODUCT_CERTIFICATION_CHANGED = (
        "PRODUCT_CERTIFICATION_CHANGED",
        "Product certification changed",
    )


class ScenarioExecutionProfile(models.TextChoices):
    OFFLINE_REPLAY = "OFFLINE_REPLAY", "Offline replay"
    CONNECTED_AI = "CONNECTED_AI", "Connected AI"
    SANDBOX_CONTROLLED = "SANDBOX_CONTROLLED", "Sandbox controlled"


class SimulationScenarioStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    VALIDATING = "VALIDATING", "Validating"
    VALIDATED = "VALIDATED", "Validated"
    ACTIVE = "ACTIVE", "Active"
    RETIRED = "RETIRED", "Retired"
    VALIDATION_FAILED = "VALIDATION_FAILED", "Validation failed"
    INVALIDATED = "INVALIDATED", "Invalidated"


class ProductPromotionStatus(models.TextChoices):
    READY = "READY", "Ready"
    NOT_READY = "NOT_READY", "Not ready"
    REVIEW_REQUIRED = "REVIEW_REQUIRED", "Review required"


class ProductPromotionGateStage(models.TextChoices):
    INDEX = "INDEX", "Index"
    FULL_SNAPSHOT = "FULL_SNAPSHOT", "Full snapshot"


class ProductPromotionGateOutcome(models.TextChoices):
    PASS = "PASS", "Pass"
    FAIL = "FAIL", "Fail"
    UNKNOWN = "UNKNOWN", "Unknown"


class LiveReadinessRunStatus(models.TextChoices):
    RUNNING = "RUNNING", "Running"
    COMPLETED = "COMPLETED", "Completed"
    STALE = "STALE", "Stale"
    FAILED = "FAILED", "Failed"


class AuthorizationEffect(models.TextChoices):
    NONE = "NONE", "No authorization effect"


class ProductMarketHypothesisStatus(models.TextChoices):
    PROPOSED = "PROPOSED", "Proposed"
    ELIGIBLE = "ELIGIBLE", "Eligible"
    SELECTED = "SELECTED", "Selected"
    TESTING = "TESTING", "Testing"
    VALIDATED = "VALIDATED", "Validated"
    REJECTED = "REJECTED", "Rejected"
    REVIEW = "REVIEW", "Review"
    STALE = "STALE", "Stale"
    INVALIDATED = "INVALIDATED", "Invalidated"
    INCONCLUSIVE = "INCONCLUSIVE", "Inconclusive"


INDEX_HARD_FAILURE_REASON_CODES = frozenset(
    {
        "PRODUCT_NOT_PUBLISHED",
        "PRODUCT_ARCHIVED",
        "NO_APPROVED_CLAIMS",
        "CAPACITY_UNAVAILABLE",
        "MANDATE_PRODUCT_EXCLUDED",
        "NO_PAGE_READY_MEDIA",
    }
)

STRICT_V2_FULL_GATE_CODES = (
    "PUBLICATION",
    "MANDATE_SCOPE",
    "APPROVED_CLAIMS",
    "EVIDENCE_TRACEABILITY",
    "APPLICATIONS",
    "TECHNICAL_CONSTRAINTS",
    "COMMERCIAL_CONSTRAINTS",
    "CERTIFICATION_SCOPE",
    "CAPACITY",
    "PAGE_MEDIA",
    "CTA",
)
INDEX_HARD_FAILURE_GATE_CODES = frozenset(
    {
        "PUBLICATION",
        "APPROVED_CLAIMS",
        "CAPACITY",
        "PAGE_MEDIA",
    }
)
LIVE_INDEX_HARD_FAILURE_REASON_CODES = INDEX_HARD_FAILURE_REASON_CODES - {
    "MANDATE_PRODUCT_EXCLUDED"
}
LIVE_INDEX_HARD_FAILURE_GATE_ORDER = (
    "PUBLICATION",
    "APPROVED_CLAIMS",
    "CAPACITY",
    "PAGE_MEDIA",
)
LIVE_INDEX_GATE_REASON_CODES = {
    "PUBLICATION": frozenset({"PRODUCT_NOT_PUBLISHED", "PRODUCT_ARCHIVED"}),
    "APPROVED_CLAIMS": frozenset({"NO_APPROVED_CLAIMS"}),
    "CAPACITY": frozenset({"CAPACITY_UNAVAILABLE"}),
    "PAGE_MEDIA": frozenset({"NO_PAGE_READY_MEDIA"}),
}


def _immutable_field_errors(instance, field_names: tuple[str, ...]) -> dict[str, str]:
    if not instance.pk:
        return {}
    stored = type(instance)._base_manager.filter(pk=instance.pk).values(*field_names).first()
    if not stored:
        return {}
    return {
        field: "This versioned value is immutable; create a new record instead."
        for field in field_names
        if stored[field] != getattr(instance, field)
    }


def _merge_immutable_errors(
    errors: dict[str, str],
    instance,
    field_names: tuple[str, ...],
) -> None:
    for field, message in _immutable_field_errors(instance, field_names).items():
        errors.setdefault(field, message)


def _mode_scope_errors(instance, field_name: str, related) -> dict[str, str]:
    if related.organization_id != instance.organization_id:
        return {field_name: "Related record must belong to the same organization."}
    errors: dict[str, str] = {}
    if hasattr(related, "execution_mode") and related.execution_mode != instance.execution_mode:
        errors[field_name] = "Related record must use the same execution mode."
    if hasattr(related, "simulation") and related.simulation != instance.simulation:
        errors[field_name] = "Related record must use the same simulation context."
    if hasattr(related, "scenario_id") and related.scenario_id != instance.scenario_id:
        errors[field_name] = "Related record must use the same scenario."
    return errors


def _frozen_value_matches(field_name: str, actual, expected) -> bool:
    if field_name.endswith("_id"):
        if actual is None or expected is None:
            return actual is None and expected is None
        try:
            return uuid.UUID(str(actual)) == uuid.UUID(str(expected))
        except (AttributeError, TypeError, ValueError):
            return False
    return actual == expected


class PortfolioModeBoundModel(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    simulation = models.BooleanField(default=False)
    scenario = models.ForeignKey(
        "SimulationScenario",
        on_delete=models.PROTECT,
        related_name="%(class)s_records",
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
            errors["simulation"] = "LIVE records cannot use simulation data."
        if self.scenario_id:
            scenario = self.scenario
            if scenario.organization_id != self.organization_id:
                errors["scenario"] = "Scenario must belong to the same organization."
            elif scenario.execution_mode != self.execution_mode:
                errors["scenario"] = "Scenario must use the same execution mode."
        if self.pk:
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values("execution_mode", "simulation", "scenario_id")
                .first()
            )
            if stored and (
                stored["execution_mode"] != self.execution_mode
                or stored["simulation"] != self.simulation
                or stored["scenario_id"] != self.scenario_id
            ):
                errors["execution_mode"] = "Execution and simulation context is immutable."
        if errors:
            raise ValidationError(errors)


class CatalogOrganizationLink(TimeStampedUUIDModel):
    organization = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="catalog_organization_link",
    )
    catalog_organization_id = models.UUIDField(unique=True)
    contract_version = models.CharField(max_length=32, default="1.0")
    status = models.CharField(
        max_length=16,
        choices=CatalogLinkStatus,
        default=CatalogLinkStatus.ACTIVE,
    )
    last_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=CatalogLinkStatus.values),
                name="portfolio_catalog_link_status_valid",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_field_errors(
            self,
            ("organization_id", "catalog_organization_id"),
        )
        if errors:
            raise ValidationError(errors)


class CatalogPortfolioSyncState(TimeStampedUUIDModel):
    organization = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="catalog_portfolio_sync_state",
    )
    catalog_organization_link = models.OneToOneField(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="sync_state",
    )
    contract_version = models.CharField(max_length=32, default="1.0")
    portfolio_cursor = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        blank=True,
    )
    indexed_product_count = models.PositiveIntegerField(default=0)
    last_event_cursor = models.PositiveBigIntegerField(default=0)
    observed_high_water_cursor = models.PositiveBigIntegerField(default=0)
    poll_generation = models.PositiveBigIntegerField(default=0)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=32,
        choices=CatalogSyncStatus,
        default=CatalogSyncStatus.IDLE,
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_reconciled_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=CatalogSyncStatus.values),
                name="portfolio_sync_status_valid",
            )
        ]

    def clean(self) -> None:
        super().clean()
        if self.catalog_organization_link.organization_id != self.organization_id:
            raise ValidationError(
                {"catalog_organization_link": "Catalog link must belong to the organization."}
            )


class CatalogEventReceipt(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="catalog_event_receipts",
    )
    catalog_organization_link = models.ForeignKey(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="event_receipts",
    )
    event_id = models.UUIDField(unique=True)
    event_cursor = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=64, choices=CatalogProductEventType)
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    payload_hash = models.CharField(max_length=71, validators=[sha256_validator])
    status = models.CharField(max_length=16, choices=CatalogEventReceiptStatus)
    reason_codes = models.JSONField(default=list, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(event_cursor__gte=1) & Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1)
                ),
                name="portfolio_event_versions_positive",
            ),
            models.CheckConstraint(
                condition=Q(status__in=CatalogEventReceiptStatus.values),
                name="portfolio_event_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(event_type__in=CatalogProductEventType.values),
                name="portfolio_event_type_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "event_cursor"],
                name="pf_event_org_cursor_idx",
            ),
            models.Index(
                fields=["organization", "catalog_product_id", "sequence"],
                name="pf_event_org_product_seq_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if self.catalog_organization_link.organization_id != self.organization_id:
            raise ValidationError(
                {"catalog_organization_link": "Catalog link must belong to the organization."}
            )


class PortfolioReadModel(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="portfolio_read_models",
    )
    catalog_organization_link = models.ForeignKey(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="products",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    contract_version = models.CharField(max_length=32, default="1.0")
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=255, null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    claim_summary = models.JSONField(default=dict)
    commercial_summary = models.JSONField(default=dict)
    capacity_status = models.CharField(max_length=32)
    certification_summary = models.JSONField(default=list, blank=True)
    asset_summary = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    catalog_updated_at = models.DateTimeField()
    reconcile_required = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "catalog_product_id"],
                name="portfolio_read_org_product_uniq",
            ),
            models.CheckConstraint(
                condition=Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1),
                name="portfolio_read_versions_positive",
            ),
            models.CheckConstraint(
                condition=Q(publication_status__in=CatalogPublicationStatus.values),
                name="portfolio_read_publication_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "publication_status"],
                name="portfolio_read_org_status_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        if (
            self.catalog_organization_link_id
            and self.catalog_organization_link.organization_id != self.organization_id
        ):
            raise ValidationError(
                {"catalog_organization_link": "Catalog link must belong to the organization."}
            )


class LiveReadinessBoundModel(TimeStampedUUIDModel):
    """Tenant-bound, pre-Mandate product-truth materialization.

    This lineage is deliberately distinct from the operational PortfolioSnapshot /
    ProductPromotionAssessment graph.  It can establish product readiness evidence,
    but it can never authorize a TeamRun, Study, experiment, Provider, or delivery.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(
        max_length=16,
        choices=ExecutionMode,
        default=ExecutionMode.LIVE,
        editable=False,
    )
    simulation = models.BooleanField(default=False, editable=False)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    authorization_effect = models.CharField(
        max_length=16,
        choices=AuthorizationEffect,
        default=AuthorizationEffect.NONE,
        editable=False,
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    execution_mode=ExecutionMode.LIVE,
                    simulation=False,
                    authorization_effect=AuthorizationEffect.NONE,
                ),
                name="%(app_label)s_%(class)s_live_truth_only",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.execution_mode != ExecutionMode.LIVE:
            errors["execution_mode"] = "Readiness materialization is LIVE-only."
        if self.simulation:
            errors["simulation"] = "Readiness materialization cannot use simulation data."
        if self.authorization_effect != AuthorizationEffect.NONE:
            errors["authorization_effect"] = (
                "Pre-Mandate readiness can never authorize an external action."
            )
        if self.pk:
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values(
                    "organization_id",
                    "execution_mode",
                    "simulation",
                    "correlation_id",
                    "authorization_effect",
                )
                .first()
            )
            if stored and any(
                stored[field] != getattr(self, field)
                for field in (
                    "organization_id",
                    "execution_mode",
                    "simulation",
                    "correlation_id",
                    "authorization_effect",
                )
            ):
                errors["execution_mode"] = "Readiness scope and correlation are immutable."
        if errors:
            raise ValidationError(errors)


class LiveReadinessRun(LiveReadinessBoundModel):
    catalog_organization_link = models.ForeignKey(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="live_readiness_runs",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="requested_live_readiness_runs",
    )
    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    requested_product_ids = models.JSONField(default=list)
    allowed_regions = models.JSONField(default=list)
    scope_document = models.JSONField(default=dict)
    scope_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reservation_document = models.JSONField(default=dict, blank=True)
    reservation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        blank=True,
    )
    reservation_expires_at = models.DateTimeField(null=True, blank=True)
    rule_bundle_version = models.CharField(max_length=64, default="STRICT_V2")
    eligible_for_live_study = models.BooleanField(default=False, editable=False)
    provider_access_allowed = models.BooleanField(default=False, editable=False)
    customer_side_effects_allowed = models.BooleanField(default=False, editable=False)
    source_fetch_allowed = models.BooleanField(default=False, editable=False)
    delivery_limit = models.PositiveIntegerField(default=0, editable=False)
    budget_limit = models.DecimalField(
        max_digits=18,
        decimal_places=4,
        default=0,
        editable=False,
    )
    status = models.CharField(
        max_length=16,
        choices=LiveReadinessRunStatus,
        default=LiveReadinessRunStatus.RUNNING,
    )
    attempt_generation = models.PositiveBigIntegerField(default=1)
    catalog_cursor = models.CharField(max_length=71, validators=[sha256_validator], blank=True)
    completed_event_cursor = models.PositiveBigIntegerField(default=0)
    observed_high_water_cursor = models.PositiveBigIntegerField(default=0)
    evaluated_at = models.DateTimeField(null=True, blank=True)
    evaluation_transaction_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        editable=False,
    )
    result_counts = models.JSONField(default=dict, blank=True)
    last_error_code = models.CharField(max_length=120, blank=True)
    started_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)

    IMMUTABLE_REQUEST_FIELDS = (
        "organization_id",
        "catalog_organization_link_id",
        "requested_by_id",
        "idempotency_key",
        "request_hash",
        "requested_product_ids",
        "allowed_regions",
        "scope_document",
        "scope_hash",
        "rule_bundle_version",
    )

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="pf_live_ready_org_idem_uniq",
            ),
            models.CheckConstraint(
                condition=Q(attempt_generation__gte=1),
                name="pf_live_ready_attempt_positive",
            ),
            models.CheckConstraint(
                condition=Q(status__in=LiveReadinessRunStatus.values),
                name="pf_live_ready_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    eligible_for_live_study=False,
                    provider_access_allowed=False,
                    customer_side_effects_allowed=False,
                    source_fetch_allowed=False,
                    delivery_limit=0,
                    budget_limit=0,
                ),
                name="pf_live_ready_no_side_effect",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=LiveReadinessRunStatus.COMPLETED,
                        completed_at__isnull=False,
                        evaluated_at__isnull=False,
                    )
                    | Q(
                        status__in=[
                            LiveReadinessRunStatus.RUNNING,
                            LiveReadinessRunStatus.STALE,
                            LiveReadinessRunStatus.FAILED,
                        ],
                        completed_at__isnull=True,
                    )
                ),
                name="pf_live_ready_terminal_time",
            ),
            models.CheckConstraint(
                condition=(
                    Q(evaluated_at__isnull=True, evaluation_transaction_id__isnull=True)
                    | Q(evaluated_at__isnull=False, evaluation_transaction_id__isnull=False)
                ),
                name="pf_live_ready_eval_tx_coexist",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "created_at"],
                name="pf_live_ready_org_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if (
            self.catalog_organization_link_id
            and self.catalog_organization_link.organization_id != self.organization_id
        ):
            errors["catalog_organization_link"] = "Catalog link organization mismatch."
        stored = (
            type(self)
            ._base_manager.filter(pk=self.pk)
            .values(
                "status",
                "attempt_generation",
                "evaluated_at",
                "evaluation_transaction_id",
            )
            .first()
            if self.pk
            else None
        )
        stored_status = stored["status"] if stored else None
        # Authorization is a gate for starting/retrying work and for publishing a
        # completed result.  It must not prevent a same-generation RUNNING attempt
        # from failing closed after the supplier is suspended or the operator is
        # revoked mid-flight; otherwise the row would remain RUNNING forever.
        authorization_required = (
            stored is None
            or self.attempt_generation != stored["attempt_generation"]
            or (
                self.status == LiveReadinessRunStatus.COMPLETED
                and stored_status != LiveReadinessRunStatus.COMPLETED
            )
        )
        if authorization_required:
            if self.organization_id and (
                self.organization.status != OrganizationStatus.ACTIVE
                or self.organization.type != OrganizationType.SUPPLIER
            ):
                errors["organization"] = "Readiness requires an active supplier organization."
            if (
                self.requested_by_id
                and not Membership.objects.filter(
                    organization_id=self.organization_id,
                    user_id=self.requested_by_id,
                    is_active=True,
                    role__in=[OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR],
                ).exists()
            ):
                errors["requested_by"] = "Requester must be an active Admin or Operator."
        if (
            stored_status == LiveReadinessRunStatus.COMPLETED
            and self.status != LiveReadinessRunStatus.COMPLETED
        ):
            errors["status"] = "A completed readiness run is terminal."
        if stored and self.attempt_generation == stored["attempt_generation"]:
            if stored["evaluated_at"] is not None and (
                self.evaluated_at != stored["evaluated_at"]
                or self.evaluation_transaction_id != stored["evaluation_transaction_id"]
            ):
                errors["evaluated_at"] = (
                    "The database-frozen readiness evaluation fence is immutable."
                )
            elif (
                stored["evaluated_at"] is None
                and (self.evaluated_at is not None or self.evaluation_transaction_id is not None)
                and (
                    stored_status != LiveReadinessRunStatus.RUNNING
                    or self.status != LiveReadinessRunStatus.RUNNING
                )
            ):
                errors["evaluated_at"] = (
                    "Evaluation time can only be frozen while the same attempt is RUNNING."
                )
        if (self.evaluated_at is None) != (self.evaluation_transaction_id is None):
            errors["evaluation_transaction_id"] = (
                "Evaluation time and transaction fence must coexist."
            )
        if not isinstance(self.requested_product_ids, list) or not (
            1 <= len(self.requested_product_ids) <= 50
        ):
            errors["requested_product_ids"] = "Select between 1 and 50 Catalog products."
        else:
            normalized_ids: list[str] = []
            try:
                normalized_ids = [str(uuid.UUID(str(item))) for item in self.requested_product_ids]
            except (AttributeError, TypeError, ValueError):
                errors["requested_product_ids"] = "Product IDs must be UUID values."
            if normalized_ids and (
                normalized_ids != sorted(normalized_ids)
                or len(normalized_ids) != len(set(normalized_ids))
            ):
                errors["requested_product_ids"] = (
                    "Product IDs must be unique and stored in canonical order."
                )
        if (
            not isinstance(self.allowed_regions, list)
            or not self.allowed_regions
            or any(
                not isinstance(value, str) or not value.strip() for value in self.allowed_regions
            )
            or self.allowed_regions != sorted(set(self.allowed_regions))
        ):
            errors["allowed_regions"] = (
                "Allowed regions must be unique non-empty strings in canonical order."
            )
        if self.rule_bundle_version != "STRICT_V2":
            errors["rule_bundle_version"] = "LIVE readiness requires STRICT_V2."
        expected_scope = build_live_readiness_scope_document(
            requested_product_ids=self.requested_product_ids,
            allowed_regions=self.allowed_regions,
        )
        if self.scope_document != expected_scope or self.scope_hash != canonical_sha256(
            expected_scope
        ):
            errors["scope_document"] = "Readiness scope document is not canonical."
        if any(
            (
                self.eligible_for_live_study,
                self.provider_access_allowed,
                self.customer_side_effects_allowed,
                self.source_fetch_allowed,
                self.delivery_limit != 0,
                self.budget_limit != 0,
            )
        ):
            errors["authorization_effect"] = (
                "Pre-Mandate readiness cannot admit a Study, Provider, source fetch, budget, "
                "or delivery."
            )
        if bool(self.reservation_document) != bool(self.reservation_hash):
            errors["reservation_document"] = "Reservation document and hash must coexist."
        elif self.reservation_document and self.reservation_hash != canonical_sha256(
            self.reservation_document
        ):
            errors["reservation_hash"] = "Reservation hash mismatch."
        if self.status == LiveReadinessRunStatus.COMPLETED:
            if (
                not self.catalog_cursor
                or self.evaluated_at is None
                or self.evaluation_transaction_id is None
                or self.completed_at is None
            ):
                errors["status"] = "Completed readiness requires frozen Catalog lineage."
            if self.pk:
                snapshot = LivePortfolioSnapshot.objects.filter(readiness_run_id=self.id).first()
                assessments = list(
                    LiveProductPromotionAssessment.objects.filter(
                        readiness_run_id=self.id
                    ).values_list("catalog_product_id", flat=True)
                )
                if snapshot is None:
                    errors["status"] = "Completed readiness requires one portfolio snapshot."
                elif (
                    snapshot.indexed_product_count != len(self.requested_product_ids)
                    or snapshot.items.count() != len(self.requested_product_ids)
                    or len(assessments) != len(self.requested_product_ids)
                    or {str(product_id) for product_id in assessments}
                    != set(self.requested_product_ids)
                ):
                    errors["status"] = (
                        "Completed readiness requires one frozen item and assessment per product."
                    )
        elif self.completed_at is not None:
            errors["completed_at"] = "Only a completed run may have completed_at."
        _merge_immutable_errors(errors, self, self.IMMUTABLE_REQUEST_FIELDS)
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class LivePortfolioSnapshot(LiveReadinessBoundModel):
    readiness_run = models.OneToOneField(
        LiveReadinessRun,
        on_delete=models.PROTECT,
        related_name="portfolio_snapshot",
    )
    catalog_organization_link = models.ForeignKey(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="live_portfolio_snapshots",
    )
    catalog_cursor = models.CharField(max_length=71, validators=[sha256_validator])
    completed_event_cursor = models.PositiveBigIntegerField()
    observed_high_water_cursor = models.PositiveBigIntegerField()
    product_index = models.JSONField(default=list)
    indexed_product_count = models.PositiveIntegerField()
    evaluated_at = models.DateTimeField()
    canonical_document = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_versions = models.JSONField(default=dict)

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(indexed_product_count__gte=1, indexed_product_count__lte=50),
                name="pf_live_snap_count_range",
            ),
            models.CheckConstraint(
                condition=Q(completed_event_cursor=models.F("observed_high_water_cursor")),
                name="pf_live_snap_cursor_drained",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "created_at"],
                name="pf_live_snap_org_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "readiness_run": self.readiness_run,
            "catalog_organization_link": self.catalog_organization_link,
        }.items():
            if related.organization_id != self.organization_id:
                errors[field] = "Related record organization mismatch."
        if self.readiness_run.correlation_id != self.correlation_id:
            errors["correlation_id"] = "Snapshot must preserve readiness-run lineage."
        if self._state.adding and not _live_run_has_frozen_evaluation_fence(self.readiness_run):
            errors["readiness_run"] = "Snapshot requires the RUNNING run's frozen evaluation fence."
        if self.readiness_run.catalog_organization_link_id != self.catalog_organization_link_id:
            errors["catalog_organization_link"] = "Snapshot must use the run Catalog link."
        if not isinstance(self.product_index, list) or len(self.product_index) != (
            self.indexed_product_count
        ):
            errors["product_index"] = "Frozen index count mismatch."
        if self.completed_event_cursor != self.observed_high_water_cursor:
            errors["completed_event_cursor"] = "Catalog events must be fully drained."
        expected_document = build_live_portfolio_snapshot_document(
            readiness_run_id=str(self.readiness_run_id),
            organization_id=str(self.organization_id),
            catalog_organization_link_id=str(self.catalog_organization_link_id),
            catalog_cursor=self.catalog_cursor,
            completed_event_cursor=self.completed_event_cursor,
            observed_high_water_cursor=self.observed_high_water_cursor,
            scope_hash=self.readiness_run.scope_hash,
            reservation_hash=self.readiness_run.reservation_hash,
            evaluated_at=self.evaluated_at.isoformat(),
            product_index=self.product_index,
        )
        if self.canonical_document != expected_document:
            errors["canonical_document"] = "Portfolio canonical document mismatch."
        if self.content_hash != canonical_sha256(expected_document):
            errors["content_hash"] = "Portfolio canonical content hash mismatch."
        _merge_immutable_errors(
            errors,
            self,
            tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field.name not in {"updated_at"}
            ),
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("LivePortfolioSnapshot is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class LivePortfolioSnapshotItem(LiveReadinessBoundModel):
    portfolio_snapshot = models.ForeignKey(
        LivePortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="items",
    )
    source_read_model = models.ForeignKey(
        PortfolioReadModel,
        on_delete=models.PROTECT,
        related_name="live_snapshot_items",
    )
    ordinal = models.PositiveIntegerField()
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=255, null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    claim_summary = models.JSONField(default=dict)
    commercial_summary = models.JSONField(default=dict)
    capacity_status = models.CharField(max_length=32)
    certification_summary = models.JSONField(default=list, blank=True)
    asset_summary = models.JSONField(default=dict)
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "ordinal"],
                name="pf_live_item_snap_ord_uniq",
            ),
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "catalog_product_id"],
                name="pf_live_item_snap_prod_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(ordinal__gte=1) & Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1)
                ),
                name="pf_live_item_versions_pos",
            ),
        ]
        ordering = ("portfolio_snapshot", "ordinal")

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.portfolio_snapshot.organization_id != self.organization_id:
            errors["portfolio_snapshot"] = "Snapshot organization mismatch."
        if self.portfolio_snapshot.correlation_id != self.correlation_id:
            errors["correlation_id"] = "Item must preserve readiness-run lineage."
        if self._state.adding and not _live_run_has_frozen_evaluation_fence(
            self.portfolio_snapshot.readiness_run
        ):
            errors["portfolio_snapshot"] = (
                "Snapshot item requires the RUNNING run's frozen evaluation fence."
            )
        if self.source_read_model.organization_id != self.organization_id:
            errors["source_read_model"] = "Source projection organization mismatch."
        source_pairs = {
            "catalog_product_id": self.source_read_model.catalog_product_id,
            "catalog_snapshot_id": self.source_read_model.catalog_snapshot_id,
            "catalog_snapshot_version": self.source_read_model.catalog_snapshot_version,
            "sequence": self.source_read_model.sequence,
            "index_content_hash": self.source_read_model.content_hash,
        }
        for field, expected in source_pairs.items():
            if not _frozen_value_matches(field, getattr(self, field), expected):
                errors[field] = "Snapshot item must match its locked Catalog projection."
        _merge_immutable_errors(
            errors,
            self,
            tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field.name not in {"updated_at"}
            ),
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("LivePortfolioSnapshotItem is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class LiveProductSnapshot(LiveReadinessBoundModel):
    portfolio_snapshot = models.ForeignKey(
        LivePortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="product_snapshots",
    )
    portfolio_snapshot_item = models.OneToOneField(
        LivePortfolioSnapshotItem,
        on_delete=models.PROTECT,
        related_name="product_snapshot",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    contract_version = models.CharField(max_length=32, default="1.0")
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=255, null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    facts = models.JSONField(default=list, blank=True)
    approved_claims = models.JSONField(default=list, blank=True)
    applications = models.JSONField(default=list, blank=True)
    technical_constraints = models.JSONField(default=list, blank=True)
    commercial_constraints = models.JSONField(default=dict, blank=True)
    capacity_snapshot = models.JSONField(default=dict, blank=True)
    certification_snapshot = models.JSONField(default=dict, blank=True)
    asset_summary = models.JSONField(default=dict, blank=True)
    cta_capabilities = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    catalog_source_document = models.JSONField(default=dict)
    catalog_hash_canonical_json = models.TextField()
    catalog_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    catalog_created_at = models.DateTimeField()

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "catalog_snapshot_id"],
                name="pf_live_product_snap_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1),
                name="pf_live_product_versions_pos",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.portfolio_snapshot.organization_id != self.organization_id:
            errors["portfolio_snapshot"] = "Snapshot organization mismatch."
        item = self.portfolio_snapshot_item
        if item.organization_id != self.organization_id:
            errors["portfolio_snapshot_item"] = "Snapshot item organization mismatch."
        if item.portfolio_snapshot_id != self.portfolio_snapshot_id:
            errors["portfolio_snapshot_item"] = "Product and item must use one snapshot."
        if self.portfolio_snapshot.correlation_id != self.correlation_id:
            errors["correlation_id"] = "Product must preserve readiness-run lineage."
        if self._state.adding and not _live_run_has_frozen_evaluation_fence(
            self.portfolio_snapshot.readiness_run
        ):
            errors["portfolio_snapshot"] = (
                "Product snapshot requires the RUNNING run's frozen evaluation fence."
            )
        item_pairs = {
            "catalog_product_id": item.catalog_product_id,
            "catalog_snapshot_id": item.catalog_snapshot_id,
            "catalog_snapshot_version": item.catalog_snapshot_version,
            "sequence": item.sequence,
            "catalog_content_hash": item.index_content_hash,
        }
        for field, expected in item_pairs.items():
            if not _frozen_value_matches(field, getattr(self, field), expected):
                errors[field] = "Product snapshot must match the frozen index item."
        try:
            document = validate_catalog_product_snapshot(self.catalog_source_document)
        except (PydanticValidationError, TypeError, ValueError) as exc:
            errors["catalog_source_document"] = f"Invalid Catalog snapshot document: {exc}"
        else:
            identity = {
                "catalog_product_id": document.catalog_product_id,
                "catalog_snapshot_id": document.snapshot_id,
                "catalog_snapshot_version": document.snapshot_version,
                "sequence": document.sequence,
                "contract_version": document.contract_version,
                "publication_status": document.publication_status,
                "product_name": document.product_name,
                "model_number": document.model_number,
                "category": document.category,
            }
            for field, expected in identity.items():
                if not _frozen_value_matches(field, getattr(self, field), expected):
                    errors[field] = "Stored product identity must match the Catalog document."
            expected_org = self.portfolio_snapshot.catalog_organization_link.catalog_organization_id
            if str(expected_org) != document.catalog_organization_id:
                errors["catalog_source_document"] = "Catalog document organization mismatch."
            canonical_hash_text = self.catalog_hash_canonical_json
            try:
                canonical_hash_bytes = (
                    canonical_hash_text.encode("utf-8")
                    if isinstance(canonical_hash_text, str)
                    else b""
                )
            except UnicodeEncodeError:
                canonical_hash_bytes = b""
                errors.setdefault(
                    "catalog_hash_canonical_json",
                    "Frozen Catalog hash document must be valid UTF-8.",
                )
            frozen_hash_document = None
            canonical_round_trip = None
            if not canonical_hash_bytes:
                errors.setdefault(
                    "catalog_hash_canonical_json", "Frozen Catalog hash document must be non-empty."
                )
            elif len(canonical_hash_bytes) > MAX_CATALOG_HASH_CANONICAL_BYTES:
                errors.setdefault(
                    "catalog_hash_canonical_json",
                    "Frozen Catalog hash document exceeds the byte limit.",
                )
            else:
                try:
                    frozen_hash_document = json.loads(canonical_hash_text)
                    canonical_round_trip = canonical_json_bytes(frozen_hash_document).decode(
                        "utf-8"
                    )
                except (RecursionError, TypeError, UnicodeEncodeError, ValueError) as exc:
                    errors.setdefault(
                        "catalog_hash_canonical_json",
                        f"Invalid frozen Catalog hash document: {exc}",
                    )
                if canonical_round_trip != canonical_hash_text:
                    errors.setdefault(
                        "catalog_hash_canonical_json",
                        "Frozen Catalog hash document must use canonical JSON encoding.",
                    )
            expected_hash_document = product_snapshot_hash_document(document)
            if not _json_semantically_equal(frozen_hash_document, expected_hash_document):
                errors.setdefault(
                    "catalog_hash_canonical_json",
                    "Frozen Catalog hash document is not semantically equal to the "
                    "stored source document.",
                )
            computed_hash = (
                "sha256:" + hashlib.sha256(canonical_hash_bytes).hexdigest()
                if canonical_hash_bytes
                else ""
            )
            if (
                computed_hash != document.content_hash
                or computed_hash != self.catalog_content_hash
                or computed_hash != self.content_hash
            ):
                errors["content_hash"] = "Catalog snapshot canonical hash mismatch."
            catalog_created_at = parse_datetime(document.created_at)
            if catalog_created_at is None or self.catalog_created_at != catalog_created_at:
                errors["catalog_created_at"] = "Catalog creation time mismatch."
            payload = document.model_dump(mode="json")
            for field in ProductSnapshot.EFFECTIVE_PAYLOAD_FIELDS:
                if not _json_semantically_equal(getattr(self, field), payload[field]):
                    errors[field] = "Stored payload must exactly match the Catalog document."
        _merge_immutable_errors(
            errors,
            self,
            tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field.name not in {"updated_at"}
            ),
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("LiveProductSnapshot is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class LiveProductPromotionGateResult(LiveReadinessBoundModel):
    readiness_run = models.ForeignKey(
        LiveReadinessRun,
        on_delete=models.PROTECT,
        related_name="gate_results",
    )
    portfolio_snapshot = models.ForeignKey(
        LivePortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="gate_results",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    product_snapshot = models.ForeignKey(
        LiveProductSnapshot,
        on_delete=models.PROTECT,
        related_name="promotion_gate_results",
        null=True,
        blank=True,
    )
    assessment_version = models.PositiveBigIntegerField(default=1)
    ordinal = models.PositiveIntegerField()
    stage = models.CharField(max_length=24, choices=ProductPromotionGateStage)
    gate_code = models.CharField(max_length=80)
    outcome = models.CharField(max_length=16, choices=ProductPromotionGateOutcome)
    reason_codes = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    rule_bundle_version = models.CharField(max_length=64)
    evaluated_at = models.DateTimeField()
    canonical_document = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "assessment_version",
                    "ordinal",
                ],
                name="pf_live_gate_input_ord_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "assessment_version",
                    "stage",
                    "gate_code",
                ],
                name="pf_live_gate_stage_code_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(catalog_snapshot_version__gte=1)
                    & Q(assessment_version__gte=1)
                    & Q(ordinal__gte=1)
                ),
                name="pf_live_gate_versions_pos",
            ),
            models.CheckConstraint(
                condition=(
                    Q(stage=ProductPromotionGateStage.INDEX)
                    | Q(
                        stage=ProductPromotionGateStage.FULL_SNAPSHOT,
                        product_snapshot__isnull=False,
                    )
                ),
                name="pf_live_full_gate_snap_req",
            ),
            models.CheckConstraint(
                condition=Q(stage__in=ProductPromotionGateStage.values),
                name="pf_live_gate_stage_valid",
            ),
            models.CheckConstraint(
                condition=Q(outcome__in=ProductPromotionGateOutcome.values),
                name="pf_live_gate_outcome_valid",
            ),
            models.CheckConstraint(
                condition=Q(rule_bundle_version="STRICT_V2"),
                name="pf_live_gate_rule_strict_v2",
            ),
        ]
        ordering = ("portfolio_snapshot", "catalog_product_id", "assessment_version", "ordinal")

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.readiness_run.organization_id != self.organization_id:
            errors["readiness_run"] = "Run organization mismatch."
        if self._state.adding and not _live_run_has_frozen_evaluation_fence(self.readiness_run):
            errors["readiness_run"] = "Gate requires the RUNNING run's frozen evaluation fence."
        if self.portfolio_snapshot.organization_id != self.organization_id:
            errors["portfolio_snapshot"] = "Snapshot organization mismatch."
        if self.portfolio_snapshot.readiness_run_id != self.readiness_run_id:
            errors["portfolio_snapshot"] = "Gate must use the readiness-run snapshot."
        item = self.portfolio_snapshot.items.filter(
            catalog_product_id=self.catalog_product_id,
            catalog_snapshot_id=self.catalog_snapshot_id,
            catalog_snapshot_version=self.catalog_snapshot_version,
            index_content_hash=self.index_content_hash,
        ).first()
        if item is None:
            errors["catalog_product_id"] = "Gate must match one frozen snapshot item."
        if self.product_snapshot_id:
            product = self.product_snapshot
            if (
                product.organization_id != self.organization_id
                or product.portfolio_snapshot_id != self.portfolio_snapshot_id
            ):
                errors["product_snapshot"] = "Gate product snapshot lineage mismatch."
            expected_identity = {
                "catalog_product_id": product.catalog_product_id,
                "catalog_snapshot_id": product.catalog_snapshot_id,
                "catalog_snapshot_version": product.catalog_snapshot_version,
                "index_content_hash": product.catalog_content_hash,
            }
            if any(
                not _frozen_value_matches(field, getattr(self, field), expected)
                for field, expected in expected_identity.items()
            ):
                errors["product_snapshot"] = "Gate identity must match its product snapshot."
        elif self.stage == ProductPromotionGateStage.FULL_SNAPSHOT:
            errors["product_snapshot"] = "Full-snapshot gates require a product snapshot."
        elif self.stage == ProductPromotionGateStage.INDEX:
            if (
                self.gate_code not in INDEX_HARD_FAILURE_GATE_CODES
                or self.outcome != ProductPromotionGateOutcome.FAIL
                or not self.reason_codes
                or not set(self.reason_codes).issubset(
                    LIVE_INDEX_GATE_REASON_CODES.get(self.gate_code, frozenset())
                )
            ):
                errors["gate_code"] = "Index-only gates must be approved decisive failures."
        if self.rule_bundle_version != "STRICT_V2":
            errors["rule_bundle_version"] = "LIVE readiness requires STRICT_V2."
        if (
            not isinstance(self.reason_codes, list)
            or any(not isinstance(code, str) or not code for code in self.reason_codes)
            or len(self.reason_codes) != len(set(self.reason_codes))
        ):
            errors["reason_codes"] = "Gate reason codes must be unique strings."
        if self.outcome == ProductPromotionGateOutcome.PASS and self.reason_codes:
            errors["reason_codes"] = "A passing gate cannot carry failure reasons."
        if self.outcome != ProductPromotionGateOutcome.PASS and not self.reason_codes:
            errors["reason_codes"] = "A non-passing gate requires reason codes."
        expected_document = build_live_gate_document(
            run_id=str(self.readiness_run_id),
            portfolio_snapshot_hash=self.portfolio_snapshot.content_hash,
            scope_hash=self.readiness_run.scope_hash,
            catalog_product_id=str(self.catalog_product_id),
            catalog_snapshot_id=str(self.catalog_snapshot_id),
            catalog_snapshot_version=self.catalog_snapshot_version,
            index_content_hash=self.index_content_hash,
            product_snapshot_hash=(
                self.product_snapshot.content_hash if self.product_snapshot_id else None
            ),
            assessment_version=self.assessment_version,
            ordinal=self.ordinal,
            stage=self.stage,
            gate_code=self.gate_code,
            outcome=self.outcome,
            reason_codes=self.reason_codes,
            evaluated_at=self.evaluated_at.isoformat(),
        )
        if self.canonical_document != expected_document:
            errors["canonical_document"] = "Gate canonical document mismatch."
        if self.content_hash != canonical_sha256(expected_document):
            errors["content_hash"] = "Gate canonical content hash mismatch."
        _merge_immutable_errors(
            errors,
            self,
            tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field.name not in {"updated_at"}
            ),
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("LiveProductPromotionGateResult is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class LiveProductPromotionAssessment(LiveReadinessBoundModel):
    readiness_run = models.ForeignKey(
        LiveReadinessRun,
        on_delete=models.PROTECT,
        related_name="assessments",
    )
    portfolio_snapshot = models.ForeignKey(
        LivePortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="assessments",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    product_snapshot = models.ForeignKey(
        LiveProductSnapshot,
        on_delete=models.PROTECT,
        related_name="promotion_assessments",
        null=True,
        blank=True,
    )
    assessment_version = models.PositiveBigIntegerField(default=1)
    gate_result_ids = models.JSONField(default=list)
    status = models.CharField(max_length=24, choices=ProductPromotionStatus)
    reason_codes = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    rule_bundle_version = models.CharField(max_length=64)
    evaluated_at = models.DateTimeField()
    eligible_for_live_study = models.BooleanField(default=False, editable=False)
    canonical_document = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveReadinessBoundModel.Meta):
        constraints = [
            *LiveReadinessBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "assessment_version",
                ],
                name="pf_live_assess_input_ver_uniq",
            ),
            models.CheckConstraint(
                condition=Q(catalog_snapshot_version__gte=1) & Q(assessment_version__gte=1),
                name="pf_live_assess_versions_pos",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=ProductPromotionStatus.NOT_READY)
                    | Q(
                        status__in=[
                            ProductPromotionStatus.READY,
                            ProductPromotionStatus.REVIEW_REQUIRED,
                        ],
                        product_snapshot__isnull=False,
                    )
                ),
                name="pf_live_assess_snap_req",
            ),
            models.CheckConstraint(
                condition=Q(eligible_for_live_study=False),
                name="pf_live_assess_no_study",
            ),
            models.CheckConstraint(
                condition=Q(status__in=ProductPromotionStatus.values),
                name="pf_live_assess_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(rule_bundle_version="STRICT_V2"),
                name="pf_live_assess_rule_strict_v2",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.readiness_run.organization_id != self.organization_id:
            errors["readiness_run"] = "Run organization mismatch."
        if self._state.adding and not _live_run_has_frozen_evaluation_fence(self.readiness_run):
            errors["readiness_run"] = (
                "Assessment requires the RUNNING run's frozen evaluation fence."
            )
        if self.portfolio_snapshot.readiness_run_id != self.readiness_run_id:
            errors["portfolio_snapshot"] = "Assessment must use the readiness-run snapshot."
        item = self.portfolio_snapshot.items.filter(
            catalog_product_id=self.catalog_product_id,
            catalog_snapshot_id=self.catalog_snapshot_id,
            catalog_snapshot_version=self.catalog_snapshot_version,
            index_content_hash=self.index_content_hash,
        ).first()
        if item is None:
            errors["catalog_product_id"] = "Assessment must match one frozen snapshot item."
        if self.product_snapshot_id:
            product = self.product_snapshot
            if (
                product.organization_id != self.organization_id
                or product.portfolio_snapshot_id != self.portfolio_snapshot_id
            ):
                errors["product_snapshot"] = "Assessment product snapshot lineage mismatch."
            expected_identity = {
                "catalog_product_id": product.catalog_product_id,
                "catalog_snapshot_id": product.catalog_snapshot_id,
                "catalog_snapshot_version": product.catalog_snapshot_version,
                "index_content_hash": product.catalog_content_hash,
            }
            if any(
                not _frozen_value_matches(field, getattr(self, field), expected)
                for field, expected in expected_identity.items()
            ):
                errors["product_snapshot"] = "Assessment identity must match its product snapshot."
        elif self.status != ProductPromotionStatus.NOT_READY:
            errors["product_snapshot"] = "READY/REVIEW_REQUIRED require a full snapshot."
        elif not self.reason_codes or not set(self.reason_codes).issubset(
            LIVE_INDEX_HARD_FAILURE_REASON_CODES
        ):
            errors["reason_codes"] = (
                "Snapshot-free NOT_READY requires approved index hard-failure reasons."
            )
        if self.rule_bundle_version != "STRICT_V2":
            errors["rule_bundle_version"] = "LIVE readiness requires STRICT_V2."
        if self.eligible_for_live_study:
            errors["eligible_for_live_study"] = (
                "Pre-Mandate assessment can never admit a LIVE Study."
            )
        if not isinstance(self.reason_codes, list) or any(
            not isinstance(code, str) or not code for code in self.reason_codes
        ):
            errors["reason_codes"] = "Assessment reason codes must be strings."
        elif len(self.reason_codes) != len(set(self.reason_codes)):
            errors["reason_codes"] = "Assessment reason codes must be unique."
        gate_ids: list[uuid.UUID] = []
        if not isinstance(self.gate_result_ids, list) or not self.gate_result_ids:
            errors["gate_result_ids"] = "Assessment requires gate result IDs."
        else:
            try:
                gate_ids = [uuid.UUID(str(value)) for value in self.gate_result_ids]
            except (AttributeError, TypeError, ValueError):
                errors["gate_result_ids"] = "Gate result IDs must be UUID values."
        if gate_ids and len(gate_ids) != len(set(gate_ids)):
            errors["gate_result_ids"] = "Gate result IDs must be unique."
        ordered: list[LiveProductPromotionGateResult] = []
        if gate_ids and "gate_result_ids" not in errors:
            gates = list(LiveProductPromotionGateResult.objects.filter(id__in=gate_ids))
            by_id = {gate.id: gate for gate in gates}
            if len(by_id) != len(gate_ids):
                errors["gate_result_ids"] = "Every gate result ID must exist."
            else:
                ordered = [by_id[gate_id] for gate_id in gate_ids]
                if [gate.ordinal for gate in ordered] != list(range(1, len(ordered) + 1)):
                    errors["gate_result_ids"] = "Gate IDs must preserve deterministic order."
                gate_codes = tuple(gate.gate_code for gate in ordered)
                if self.product_snapshot_id:
                    if gate_codes != STRICT_V2_FULL_GATE_CODES or any(
                        gate.stage != ProductPromotionGateStage.FULL_SNAPSHOT
                        or gate.product_snapshot_id != self.product_snapshot_id
                        for gate in ordered
                    ):
                        errors["gate_result_ids"] = (
                            "Full STRICT_V2 assessment requires the complete ordered 11-gate set."
                        )
                else:
                    expected_index_order = tuple(
                        code
                        for code in LIVE_INDEX_HARD_FAILURE_GATE_ORDER
                        if code in set(gate_codes)
                    )
                    if gate_codes != expected_index_order or any(
                        gate.stage != ProductPromotionGateStage.INDEX
                        or gate.product_snapshot_id is not None
                        or gate.outcome != ProductPromotionGateOutcome.FAIL
                        or gate.gate_code not in INDEX_HARD_FAILURE_GATE_CODES
                        or not gate.reason_codes
                        or not set(gate.reason_codes).issubset(
                            LIVE_INDEX_GATE_REASON_CODES.get(
                                gate.gate_code,
                                frozenset(),
                            )
                        )
                        for gate in ordered
                    ):
                        errors["gate_result_ids"] = (
                            "Index-only assessment requires ordered mapped failure gates."
                        )
                for gate in ordered:
                    expected = (
                        gate.organization_id == self.organization_id
                        and gate.readiness_run_id == self.readiness_run_id
                        and gate.portfolio_snapshot_id == self.portfolio_snapshot_id
                        and gate.catalog_product_id == self.catalog_product_id
                        and gate.catalog_snapshot_id == self.catalog_snapshot_id
                        and gate.catalog_snapshot_version == self.catalog_snapshot_version
                        and gate.index_content_hash == self.index_content_hash
                        and gate.assessment_version == self.assessment_version
                        and gate.rule_bundle_version == self.rule_bundle_version
                        and gate.evaluated_at == self.evaluated_at
                    )
                    if not expected:
                        errors["gate_result_ids"] = "Gate lineage does not match assessment."
                        break
                outcomes = [gate.outcome for gate in ordered]
                reasons = list(
                    dict.fromkeys(code for gate in ordered for code in gate.reason_codes)
                )
                if self.reason_codes != reasons:
                    errors["reason_codes"] = "Assessment reasons must match its gates."
                if self.status == ProductPromotionStatus.READY and any(
                    outcome != ProductPromotionGateOutcome.PASS for outcome in outcomes
                ):
                    errors["status"] = "READY requires all gates to pass."
                if self.status == ProductPromotionStatus.REVIEW_REQUIRED and (
                    ProductPromotionGateOutcome.FAIL in outcomes
                    or ProductPromotionGateOutcome.UNKNOWN not in outcomes
                ):
                    errors["status"] = "REVIEW_REQUIRED requires unknown gates and no failure."
                if self.status == ProductPromotionStatus.NOT_READY and (
                    ProductPromotionGateOutcome.FAIL not in outcomes
                ):
                    errors["status"] = "NOT_READY requires a failed gate."
                context = ReadinessContext(
                    allowed_regions=frozenset(self.readiness_run.allowed_regions),
                    rule_bundle=ReadinessRuleBundle.STRICT_V2,
                    evaluated_at=self.evaluated_at,
                )
                try:
                    if self.product_snapshot_id:
                        expected_decision = evaluate_full_readiness(
                            validate_catalog_product_snapshot(
                                self.product_snapshot.catalog_source_document
                            ),
                            context=context,
                        )
                        expected_gates = expected_decision.gates
                    else:
                        frozen_index_documents = [
                            document
                            for document in self.portfolio_snapshot.product_index
                            if isinstance(document, dict)
                            and document.get("product_id") == str(self.catalog_product_id)
                            and document.get("snapshot_id") == str(self.catalog_snapshot_id)
                        ]
                        if len(frozen_index_documents) != 1:
                            raise ValueError("Frozen portfolio index identity is not unique")
                        expected_decision = evaluate_index_readiness(
                            CatalogPortfolioProductV1.model_validate(frozen_index_documents[0]),
                            context=context,
                        )
                        if expected_decision.requires_full_snapshot:
                            raise ValueError("Index decision requires a full ProductSnapshot")
                        expected_gates = tuple(
                            gate
                            for gate in expected_decision.gates
                            if gate.outcome.value == ProductPromotionGateOutcome.FAIL
                        )
                except (PydanticValidationError, TypeError, ValueError) as exc:
                    errors["gate_result_ids"] = (
                        f"Cannot recompute STRICT_V2 assessment from frozen inputs: {exc}"
                    )
                else:
                    expected_gate_values = tuple(
                        (
                            gate.gate_code,
                            gate.outcome.value,
                            tuple(gate.reason_codes),
                        )
                        for gate in expected_gates
                    )
                    actual_gate_values = tuple(
                        (
                            gate.gate_code,
                            gate.outcome,
                            tuple(gate.reason_codes),
                        )
                        for gate in ordered
                    )
                    expected_reasons = list(
                        dict.fromkeys(code for gate in expected_gates for code in gate.reason_codes)
                    )
                    if actual_gate_values != expected_gate_values:
                        errors["gate_result_ids"] = (
                            "Persisted gates differ from deterministic STRICT_V2 evaluation."
                        )
                    if (
                        expected_decision.status is None
                        or self.status != expected_decision.status.value
                    ):
                        errors["status"] = (
                            "Assessment status differs from deterministic STRICT_V2 evaluation."
                        )
                    if self.reason_codes != expected_reasons:
                        errors["reason_codes"] = (
                            "Assessment reasons differ from deterministic STRICT_V2 evaluation."
                        )
        if ordered:
            expected_document = build_live_assessment_document(
                run_id=str(self.readiness_run_id),
                portfolio_snapshot_hash=self.portfolio_snapshot.content_hash,
                scope_hash=self.readiness_run.scope_hash,
                catalog_product_id=str(self.catalog_product_id),
                catalog_snapshot_id=str(self.catalog_snapshot_id),
                catalog_snapshot_version=self.catalog_snapshot_version,
                index_content_hash=self.index_content_hash,
                product_snapshot_hash=(
                    self.product_snapshot.content_hash if self.product_snapshot_id else None
                ),
                assessment_version=self.assessment_version,
                gate_hashes=[gate.content_hash for gate in ordered],
                status=self.status,
                reason_codes=self.reason_codes,
                evaluated_at=self.evaluated_at.isoformat(),
            )
            if self.canonical_document != expected_document:
                errors["canonical_document"] = "Assessment canonical document mismatch."
            if self.content_hash != canonical_sha256(expected_document):
                errors["content_hash"] = "Assessment canonical content hash mismatch."
        _merge_immutable_errors(
            errors,
            self,
            tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field.name not in {"updated_at"}
            ),
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("LiveProductPromotionAssessment is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class SimulationScenario(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="simulation_scenarios",
    )
    name = models.CharField(max_length=255)
    version = models.PositiveBigIntegerField(default=1)
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    execution_profile = models.CharField(max_length=32, choices=ScenarioExecutionProfile)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    seed = models.PositiveBigIntegerField(default=0)
    portfolio_manifest_ref = models.CharField(max_length=512)
    portfolio_manifest_hash = models.CharField(max_length=71, validators=[sha256_validator])
    expected_product_count = models.PositiveIntegerField(default=1)
    provider_fixture_versions = models.JSONField(default=dict)
    event_timeline_ref = models.CharField(max_length=512, blank=True)
    clock_origin = models.DateTimeField()
    duration_scale = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        default=1,
        validators=[MinValueValidator(0.000001)],
    )
    expected_branch_codes = models.JSONField(default=list)
    expected_decisions = models.JSONField(default=list)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    status = models.CharField(
        max_length=24,
        choices=SimulationScenarioStatus,
        default=SimulationScenarioStatus.DRAFT,
    )
    validated_at = models.DateTimeField(null=True, blank=True)

    IMMUTABLE_CONTENT_FIELDS = (
        "organization_id",
        "name",
        "version",
        "execution_mode",
        "execution_profile",
        "seed",
        "portfolio_manifest_ref",
        "portfolio_manifest_hash",
        "expected_product_count",
        "provider_fixture_versions",
        "event_timeline_ref",
        "clock_origin",
        "duration_scale",
        "expected_branch_codes",
        "expected_decisions",
        "content_hash",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name", "version"],
                name="portfolio_scenario_org_name_ver_uniq",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1) & Q(expected_product_count__gte=1),
                name="portfolio_scenario_versions_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        execution_mode=ExecutionMode.DRY_RUN,
                        execution_profile__in=[
                            ScenarioExecutionProfile.OFFLINE_REPLAY,
                            ScenarioExecutionProfile.CONNECTED_AI,
                        ],
                    )
                    | Q(
                        execution_mode=ExecutionMode.SANDBOX,
                        execution_profile=ScenarioExecutionProfile.SANDBOX_CONTROLLED,
                    )
                ),
                name="portfolio_scenario_profile_mode",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status__in=[
                            SimulationScenarioStatus.DRAFT,
                            SimulationScenarioStatus.VALIDATING,
                            SimulationScenarioStatus.VALIDATION_FAILED,
                        ],
                        validated_at__isnull=True,
                    )
                    | Q(
                        status__in=[
                            SimulationScenarioStatus.VALIDATED,
                            SimulationScenarioStatus.ACTIVE,
                            SimulationScenarioStatus.RETIRED,
                            SimulationScenarioStatus.INVALIDATED,
                        ],
                        validated_at__isnull=False,
                    )
                ),
                name="portfolio_scenario_validation_time",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.execution_mode == ExecutionMode.DRY_RUN:
            if self.execution_profile not in {
                ScenarioExecutionProfile.OFFLINE_REPLAY,
                ScenarioExecutionProfile.CONNECTED_AI,
            }:
                errors["execution_profile"] = "DRY_RUN requires a dry-run scenario profile."
        elif self.execution_mode == ExecutionMode.SANDBOX:
            if self.execution_profile != ScenarioExecutionProfile.SANDBOX_CONTROLLED:
                errors["execution_profile"] = "SANDBOX requires SANDBOX_CONTROLLED."
        else:
            errors["execution_mode"] = "Simulation scenarios cannot use LIVE mode."
        if self.status in {
            SimulationScenarioStatus.VALIDATED,
            SimulationScenarioStatus.ACTIVE,
            SimulationScenarioStatus.RETIRED,
            SimulationScenarioStatus.INVALIDATED,
        }:
            manifest_items = (
                list(
                    ScenarioManifestItem.objects.filter(scenario_id=self.id)
                    .order_by("ordinal")
                    .values_list(
                        "ordinal",
                        "simulation_override_ref",
                    )
                )
                if self.pk
                else []
            )
            if len(manifest_items) != self.expected_product_count:
                errors["expected_product_count"] = (
                    "Validated scenario product count must match its frozen manifest."
                )
            elif [item[0] for item in manifest_items] != list(
                range(1, self.expected_product_count + 1)
            ):
                errors["expected_product_count"] = (
                    "Validated scenario manifest ordinals must be contiguous from one."
                )
            else:
                missing_override_ids = [
                    str(override_id)
                    for _, override_id in manifest_items
                    if override_id
                    and not SimulationOverride.objects.filter(
                        id=override_id,
                        scenario_id=self.id,
                    ).exists()
                ]
                if missing_override_ids:
                    errors["portfolio_manifest_ref"] = (
                        "Validated scenario contains dangling simulation override refs."
                    )
        if self.pk:
            stored = type(self)._base_manager.filter(pk=self.pk).values("status").first()
            if stored and stored["status"] in {
                SimulationScenarioStatus.VALIDATED,
                SimulationScenarioStatus.ACTIVE,
                SimulationScenarioStatus.RETIRED,
                SimulationScenarioStatus.INVALIDATED,
            }:
                errors.update(_immutable_field_errors(self, self.IMMUTABLE_CONTENT_FIELDS))
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ScenarioManifestItem(PortfolioModeBoundModel):
    ordinal = models.PositiveIntegerField()
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    simulation_override_ref = models.UUIDField(null=True, blank=True)

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["scenario", "ordinal"],
                name="portfolio_manifest_scenario_ordinal_uniq",
            ),
            models.UniqueConstraint(
                fields=["scenario", "catalog_product_id"],
                name="portfolio_manifest_scenario_product_uniq",
            ),
            models.UniqueConstraint(
                fields=["scenario", "catalog_snapshot_id"],
                name="portfolio_manifest_scenario_snapshot_uniq",
            ),
            models.CheckConstraint(
                condition=Q(ordinal__gte=1) & Q(catalog_snapshot_version__gte=1),
                name="portfolio_manifest_versions_positive",
            ),
        ]
        ordering = ("scenario", "ordinal")

    def clean(self) -> None:
        super().clean()
        if not self.simulation or not self.scenario_id:
            raise ValidationError({"scenario": "Manifest items require a simulation scenario."})
        if self.scenario.status in {
            SimulationScenarioStatus.VALIDATED,
            SimulationScenarioStatus.ACTIVE,
            SimulationScenarioStatus.RETIRED,
            SimulationScenarioStatus.INVALIDATED,
        }:
            if self._state.adding:
                raise ValidationError(
                    {"scenario": "A validated scenario cannot accept new manifest items."}
                )
            errors = _immutable_field_errors(
                self,
                (
                    "ordinal",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "index_content_hash",
                    "simulation_override_ref",
                ),
            )
            if errors:
                raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class SimulationOverride(PortfolioModeBoundModel):
    manifest_item = models.OneToOneField(
        ScenarioManifestItem,
        on_delete=models.PROTECT,
        related_name="simulation_override",
    )
    contract_version = models.CharField(max_length=32, default="1.0")
    version = models.PositiveBigIntegerField(default=1)
    catalog_product_id = models.UUIDField()
    base_catalog_snapshot_id = models.UUIDField()
    base_catalog_snapshot_version = models.PositiveBigIntegerField()
    base_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    approved_claims = models.JSONField(null=True, blank=True)
    applications = models.JSONField(null=True, blank=True)
    technical_constraints = models.JSONField(null=True, blank=True)
    commercial_constraints = models.JSONField(null=True, blank=True)
    capacity_snapshot = models.JSONField(null=True, blank=True)
    certification_snapshot = models.JSONField(null=True, blank=True)
    cta_capabilities = models.JSONField(null=True, blank=True)
    evidence = models.JSONField(default=list, blank=True)
    reason_codes = models.JSONField(default=list)
    source_refs = models.JSONField(default=list)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(version__gte=1) & Q(base_catalog_snapshot_version__gte=1),
                name="portfolio_override_versions_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _mode_scope_errors(self, "manifest_item", self.manifest_item)
        if not _frozen_value_matches(
            "catalog_product_id",
            self.catalog_product_id,
            self.manifest_item.catalog_product_id,
        ):
            errors["catalog_product_id"] = "Override product must match the manifest item."
        if not _frozen_value_matches(
            "catalog_snapshot_id",
            self.base_catalog_snapshot_id,
            self.manifest_item.catalog_snapshot_id,
        ):
            errors["base_catalog_snapshot_id"] = "Override snapshot must match the manifest item."
        if self.base_catalog_snapshot_version != self.manifest_item.catalog_snapshot_version:
            errors["base_catalog_snapshot_version"] = (
                "Override snapshot version must match the manifest item."
            )
        if self.base_content_hash != self.manifest_item.index_content_hash:
            errors["base_content_hash"] = "Override hash must match the manifest item."
        if self.manifest_item.simulation_override_ref != self.id:
            errors["manifest_item"] = "Manifest override ref must match the override ID."
        if not self.reason_codes or not self.source_refs:
            errors["reason_codes"] = "Simulation overrides require reasons and sources."
        if self.scenario.status in {
            SimulationScenarioStatus.VALIDATED,
            SimulationScenarioStatus.ACTIVE,
            SimulationScenarioStatus.RETIRED,
            SimulationScenarioStatus.INVALIDATED,
        }:
            if self._state.adding:
                errors["scenario"] = "A validated scenario cannot accept new overrides."
            errors.update(
                _immutable_field_errors(
                    self,
                    tuple(
                        field.attname
                        for field in self._meta.concrete_fields
                        if field.name not in {"updated_at"}
                    ),
                )
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class PortfolioSnapshot(PortfolioModeBoundModel):
    team_run = models.ForeignKey(
        "team_runtime.TeamRun",
        on_delete=models.PROTECT,
        related_name="portfolio_snapshots",
    )
    catalog_organization_link = models.ForeignKey(
        CatalogOrganizationLink,
        on_delete=models.PROTECT,
        related_name="portfolio_snapshots",
    )
    catalog_cursor = models.CharField(max_length=255)
    product_index = models.JSONField(default=list)
    indexed_product_count = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_versions = models.JSONField(default=dict)

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["team_run"],
                name="portfolio_snapshot_team_run_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "created_at"],
                name="pf_snap_org_mode_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _mode_scope_errors(self, "team_run", self.team_run)
        if self.team_run.scenario_id != self.scenario_id:
            errors["scenario"] = "Portfolio snapshot scenario must match the team run."
        if self.team_run.correlation_id != self.correlation_id:
            errors["correlation_id"] = "Portfolio snapshot must keep team-run lineage."
        if self.catalog_organization_link.organization_id != self.organization_id:
            errors["catalog_organization_link"] = "Catalog link organization mismatch."
        if not isinstance(self.product_index, list):
            errors["product_index"] = "Portfolio product index must be a list."
        elif len(self.product_index) != self.indexed_product_count:
            errors["indexed_product_count"] = (
                "Indexed product count must match the frozen product index."
            )
        if self.scenario_id and self.indexed_product_count != self.scenario.expected_product_count:
            errors["indexed_product_count"] = (
                "Scenario portfolio count must match the validated manifest count."
            )
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "team_run_id",
                    "catalog_organization_link_id",
                    "catalog_cursor",
                    "product_index",
                    "indexed_product_count",
                    "content_hash",
                    "source_versions",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("PortfolioSnapshot is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class PortfolioSnapshotItem(PortfolioModeBoundModel):
    portfolio_snapshot = models.ForeignKey(
        PortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="items",
    )
    source_read_model = models.ForeignKey(
        PortfolioReadModel,
        on_delete=models.PROTECT,
        related_name="snapshot_items",
    )
    ordinal = models.PositiveIntegerField()
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=255, null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    claim_summary = models.JSONField(default=dict)
    commercial_summary = models.JSONField(default=dict)
    capacity_status = models.CharField(max_length=32)
    certification_summary = models.JSONField(default=list, blank=True)
    asset_summary = models.JSONField(default=dict)
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "ordinal"],
                name="portfolio_item_snapshot_ordinal_uniq",
            ),
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "catalog_product_id"],
                name="portfolio_item_snapshot_product_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(ordinal__gte=1) & Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1)
                ),
                name="portfolio_item_versions_positive",
            ),
        ]
        ordering = ("portfolio_snapshot", "ordinal")

    def clean(self) -> None:
        super().clean()
        errors = _mode_scope_errors(self, "portfolio_snapshot", self.portfolio_snapshot)
        if self.source_read_model.organization_id != self.organization_id:
            errors["source_read_model"] = "Source index organization mismatch."
        source_pairs = {
            "catalog_product_id": self.source_read_model.catalog_product_id,
            "catalog_snapshot_id": self.source_read_model.catalog_snapshot_id,
            "catalog_snapshot_version": self.source_read_model.catalog_snapshot_version,
            "sequence": self.source_read_model.sequence,
            "index_content_hash": self.source_read_model.content_hash,
        }
        for field, expected in source_pairs.items():
            if not _frozen_value_matches(field, getattr(self, field), expected):
                errors[field] = "Snapshot item must match its source index record."
        if self.simulation and self.scenario_id:
            manifest_item = ScenarioManifestItem.objects.filter(
                scenario_id=self.scenario_id,
                catalog_product_id=self.catalog_product_id,
            ).first()
            if not manifest_item:
                errors["catalog_product_id"] = (
                    "Simulation snapshot item must exist in the frozen scenario manifest."
                )
            else:
                manifest_pairs = {
                    "catalog_snapshot_id": manifest_item.catalog_snapshot_id,
                    "catalog_snapshot_version": manifest_item.catalog_snapshot_version,
                    "index_content_hash": manifest_item.index_content_hash,
                }
                for field, expected in manifest_pairs.items():
                    if not _frozen_value_matches(field, getattr(self, field), expected):
                        errors[field] = "Snapshot item must match the scenario manifest."
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name not in {"updated_at"}
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("PortfolioSnapshotItem is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductSnapshot(PortfolioModeBoundModel):
    EFFECTIVE_PAYLOAD_FIELDS = (
        "facts",
        "approved_claims",
        "applications",
        "technical_constraints",
        "commercial_constraints",
        "capacity_snapshot",
        "certification_snapshot",
        "asset_summary",
        "cta_capabilities",
        "evidence_refs",
    )

    portfolio_snapshot = models.ForeignKey(
        PortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="product_snapshots",
    )
    portfolio_snapshot_item = models.ForeignKey(
        PortfolioSnapshotItem,
        on_delete=models.PROTECT,
        related_name="product_snapshots",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    sequence = models.PositiveBigIntegerField()
    contract_version = models.CharField(max_length=32, default="1.0")
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=255, null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    facts = models.JSONField(default=list, blank=True)
    approved_claims = models.JSONField(default=list, blank=True)
    applications = models.JSONField(default=list, blank=True)
    technical_constraints = models.JSONField(default=list, blank=True)
    commercial_constraints = models.JSONField(default=dict, blank=True)
    capacity_snapshot = models.JSONField(default=dict, blank=True)
    certification_snapshot = models.JSONField(default=dict, blank=True)
    asset_summary = models.JSONField(default=dict, blank=True)
    cta_capabilities = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    catalog_source_document = models.JSONField(default=dict)
    catalog_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    simulation_override = models.ForeignKey(
        SimulationOverride,
        on_delete=models.PROTECT,
        related_name="product_snapshots",
        null=True,
        blank=True,
    )
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    catalog_created_at = models.DateTimeField()

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["portfolio_snapshot", "catalog_snapshot_id"],
                name="portfolio_product_snapshot_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(catalog_snapshot_version__gte=1) & Q(sequence__gte=1),
                name="portfolio_product_versions_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _mode_scope_errors(self, "portfolio_snapshot", self.portfolio_snapshot)
        errors.update(
            _mode_scope_errors(self, "portfolio_snapshot_item", self.portfolio_snapshot_item)
        )
        if self.portfolio_snapshot_item.portfolio_snapshot_id != self.portfolio_snapshot_id:
            errors["portfolio_snapshot_item"] = "Product and item must use one portfolio snapshot."
        item_pairs = {
            "catalog_product_id": self.portfolio_snapshot_item.catalog_product_id,
            "catalog_snapshot_id": self.portfolio_snapshot_item.catalog_snapshot_id,
            "catalog_snapshot_version": self.portfolio_snapshot_item.catalog_snapshot_version,
            "sequence": self.portfolio_snapshot_item.sequence,
            "catalog_content_hash": self.portfolio_snapshot_item.index_content_hash,
        }
        for field, expected in item_pairs.items():
            if not _frozen_value_matches(field, getattr(self, field), expected):
                errors[field] = "Product snapshot must match the frozen portfolio item."
        catalog_document = None
        try:
            catalog_document = validate_catalog_product_snapshot(self.catalog_source_document)
        except (PydanticValidationError, TypeError, ValueError) as exc:
            errors["catalog_source_document"] = f"Invalid Catalog snapshot document: {exc}"
        else:
            document_identity = {
                "contract_version": catalog_document.contract_version,
                "catalog_product_id": catalog_document.catalog_product_id,
                "catalog_snapshot_id": catalog_document.snapshot_id,
                "catalog_snapshot_version": catalog_document.snapshot_version,
                "sequence": catalog_document.sequence,
                "publication_status": catalog_document.publication_status,
                "product_name": catalog_document.product_name,
                "model_number": catalog_document.model_number,
                "category": catalog_document.category,
            }
            for field, expected in document_identity.items():
                actual = getattr(self, field)
                if field in {"catalog_product_id", "catalog_snapshot_id"}:
                    matches = str(actual) == str(uuid.UUID(str(expected)))
                else:
                    matches = actual == expected
                if not matches:
                    errors[field] = "Stored product identity must match the Catalog document."
            catalog_organization_id = (
                self.portfolio_snapshot.catalog_organization_link.catalog_organization_id
            )
            if str(catalog_organization_id) != str(
                uuid.UUID(catalog_document.catalog_organization_id)
            ):
                errors["catalog_source_document"] = (
                    "Catalog document organization must match the portfolio organization link."
                )
            recomputed_hash = recompute_product_snapshot_content_hash(catalog_document)
            if recomputed_hash != self.catalog_content_hash:
                errors["catalog_content_hash"] = (
                    "Catalog hash must match the canonical immutable source document."
                )
            if catalog_document.content_hash != self.catalog_content_hash:
                errors["catalog_content_hash"] = (
                    "Catalog declared hash must match the stored Catalog hash."
                )
            catalog_created_at = parse_datetime(catalog_document.created_at)
            if catalog_created_at is None or self.catalog_created_at != catalog_created_at:
                errors["catalog_created_at"] = (
                    "Stored Catalog creation time must match the Catalog document."
                )
        if self.simulation_override_id:
            errors.update(_mode_scope_errors(self, "simulation_override", self.simulation_override))
            override = self.simulation_override
            if not _frozen_value_matches(
                "catalog_product_id",
                override.catalog_product_id,
                self.catalog_product_id,
            ):
                errors["simulation_override"] = "Override product mismatch."
            if not _frozen_value_matches(
                "catalog_snapshot_id",
                override.base_catalog_snapshot_id,
                self.catalog_snapshot_id,
            ):
                errors["simulation_override"] = "Override snapshot mismatch."
            if override.base_catalog_snapshot_version != self.catalog_snapshot_version:
                errors["simulation_override"] = "Override snapshot version mismatch."
            if override.base_content_hash != self.catalog_content_hash:
                errors["simulation_override"] = "Override base hash mismatch."
        elif self.content_hash != self.catalog_content_hash:
            errors["content_hash"] = "A snapshot without an override must retain Catalog hash."
        manifest_item = None
        if self.simulation and self.scenario_id:
            manifest_item = ScenarioManifestItem.objects.filter(
                scenario_id=self.scenario_id,
                catalog_product_id=self.catalog_product_id,
            ).first()
            if not manifest_item:
                errors["catalog_product_id"] = (
                    "Simulation product must exist in the frozen scenario manifest."
                )
            elif manifest_item.simulation_override_ref != self.simulation_override_id:
                errors["simulation_override"] = (
                    "Product override must match the frozen manifest override ref."
                )
        if catalog_document is not None and (not self.simulation or manifest_item is not None):
            contract_source = manifest_item or self.portfolio_snapshot_item
            try:
                manifest_contract = SimulationPortfolioManifestItemV1(
                    ordinal=contract_source.ordinal,
                    catalog_product_id=str(contract_source.catalog_product_id),
                    catalog_snapshot_id=str(contract_source.catalog_snapshot_id),
                    catalog_snapshot_version=contract_source.catalog_snapshot_version,
                    index_content_hash=contract_source.index_content_hash,
                    simulation_override_ref=(
                        str(manifest_item.simulation_override_ref)
                        if manifest_item is not None
                        and manifest_item.simulation_override_ref is not None
                        else None
                    ),
                )
                override_contract = None
                if self.simulation_override_id:
                    override = self.simulation_override
                    override_contract = SimulationProductOverrideV1(
                        contract_version=override.contract_version,
                        override_id=str(override.id),
                        scenario_id=str(override.scenario_id),
                        version=override.version,
                        catalog_product_id=str(override.catalog_product_id),
                        base_catalog_snapshot_id=str(override.base_catalog_snapshot_id),
                        base_catalog_snapshot_version=override.base_catalog_snapshot_version,
                        base_content_hash=override.base_content_hash,
                        approved_claims=override.approved_claims,
                        applications=override.applications,
                        technical_constraints=override.technical_constraints,
                        commercial_constraints=override.commercial_constraints,
                        capacity_snapshot=override.capacity_snapshot,
                        certification_snapshot=override.certification_snapshot,
                        cta_capabilities=override.cta_capabilities,
                        evidence=override.evidence,
                        reason_codes=override.reason_codes,
                        source_refs=override.source_refs,
                        content_hash=override.content_hash,
                    )
                effective = materialize_effective_product_snapshot(
                    catalog_document,
                    manifest_item=manifest_contract,
                    override=override_contract,
                )
            except (
                CatalogPortfolioGatewayError,
                PydanticValidationError,
                TypeError,
                ValueError,
            ) as exc:
                field = "simulation_override" if self.simulation_override_id else "content_hash"
                errors[field] = f"Effective ProductSnapshot cannot be materialized: {exc}"
            else:
                effective_document = effective.snapshot.model_dump(mode="json")
                for field in self.EFFECTIVE_PAYLOAD_FIELDS:
                    if getattr(self, field) != effective_document[field]:
                        errors[field] = (
                            "Stored value must exactly match the formally materialized "
                            "ProductSnapshot."
                        )
                if self.content_hash != effective.snapshot.content_hash:
                    errors["content_hash"] = (
                        "Snapshot hash must match the formally materialized effective payload."
                    )
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name not in {"updated_at"}
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("ProductSnapshot is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductPromotionGateResult(PortfolioModeBoundModel):
    """Immutable, independently materialized input to one assessment version.

    Gate rows are written before the immutable assessment, avoiding a circular
    Assessment -> gate IDs -> Assessment foreign-key creation sequence.  Their full
    frozen input identity plus assessment version uniquely scopes them to the one
    assessment record that may reference them.
    """

    team_run = models.ForeignKey(
        "team_runtime.TeamRun",
        on_delete=models.PROTECT,
        related_name="product_promotion_gate_results",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="product_promotion_gate_results",
    )
    mandate_version = models.PositiveBigIntegerField()
    portfolio_snapshot = models.ForeignKey(
        PortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="product_promotion_gate_results",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    product_snapshot = models.ForeignKey(
        ProductSnapshot,
        on_delete=models.PROTECT,
        related_name="promotion_gate_results",
        null=True,
        blank=True,
    )
    assessment_version = models.PositiveBigIntegerField(default=1)
    ordinal = models.PositiveIntegerField()
    stage = models.CharField(max_length=24, choices=ProductPromotionGateStage)
    gate_code = models.CharField(max_length=80)
    outcome = models.CharField(max_length=16, choices=ProductPromotionGateOutcome)
    reason_codes = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    source_artifact_ids = models.JSONField(default=list, blank=True)
    rule_bundle_version = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "assessment_version",
                    "ordinal",
                ],
                name="portfolio_gate_input_version_ord_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "assessment_version",
                    "stage",
                    "gate_code",
                ],
                name="portfolio_gate_input_stage_code_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(catalog_snapshot_version__gte=1)
                    & Q(assessment_version__gte=1)
                    & Q(ordinal__gte=1)
                ),
                name="portfolio_gate_versions_positive",
            ),
            models.CheckConstraint(
                condition=Q(stage__in=ProductPromotionGateStage.values),
                name="portfolio_gate_stage_valid",
            ),
            models.CheckConstraint(
                condition=Q(outcome__in=ProductPromotionGateOutcome.values),
                name="portfolio_gate_outcome_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(stage=ProductPromotionGateStage.INDEX)
                    | Q(
                        stage=ProductPromotionGateStage.FULL_SNAPSHOT,
                        product_snapshot__isnull=False,
                    )
                ),
                name="portfolio_full_gate_snapshot_required",
            ),
        ]
        ordering = ("portfolio_snapshot", "catalog_product_id", "assessment_version", "ordinal")

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "team_run": self.team_run,
            "portfolio_snapshot": self.portfolio_snapshot,
        }.items():
            errors.update(_mode_scope_errors(self, field, related))
        if self.mandate.organization_id != self.organization_id:
            errors["mandate"] = "Mandate organization mismatch."
        if self.mandate.execution_mode != self.execution_mode:
            errors["mandate"] = "Mandate execution mode mismatch."
        if self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.team_run.mandate_id != self.mandate_id:
            errors["team_run"] = "Team run must use the pinned mandate."
        if self.portfolio_snapshot.team_run_id != self.team_run_id:
            errors["portfolio_snapshot"] = "Gate snapshot must belong to the team run."
        frozen_item = self.portfolio_snapshot.items.filter(
            catalog_product_id=self.catalog_product_id,
            catalog_snapshot_id=self.catalog_snapshot_id,
            catalog_snapshot_version=self.catalog_snapshot_version,
            index_content_hash=self.index_content_hash,
        ).first()
        if not frozen_item:
            errors["catalog_product_id"] = "Gate must match one frozen portfolio snapshot item."
        if self.product_snapshot_id:
            errors.update(_mode_scope_errors(self, "product_snapshot", self.product_snapshot))
            if self.product_snapshot.portfolio_snapshot_id != self.portfolio_snapshot_id:
                errors["product_snapshot"] = "Gate product must use the same portfolio snapshot."
            expected = {
                "catalog_product_id": self.product_snapshot.catalog_product_id,
                "catalog_snapshot_id": self.product_snapshot.catalog_snapshot_id,
                "catalog_snapshot_version": self.product_snapshot.catalog_snapshot_version,
                "index_content_hash": self.product_snapshot.catalog_content_hash,
            }
            for field, value in expected.items():
                if not _frozen_value_matches(field, getattr(self, field), value):
                    errors[field] = "Gate input must match its full product snapshot."
        elif self.stage == ProductPromotionGateStage.FULL_SNAPSHOT:
            errors["product_snapshot"] = "Full-snapshot gates require a product snapshot."
        if not isinstance(self.reason_codes, list) or any(
            not isinstance(code, str) or not code for code in self.reason_codes
        ):
            errors["reason_codes"] = "Gate reason codes must be non-empty strings."
        elif len(self.reason_codes) != len(set(self.reason_codes)):
            errors["reason_codes"] = "Gate reason codes must be unique."
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name not in {"updated_at"}
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("ProductPromotionGateResult is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductPromotionAssessment(PortfolioModeBoundModel):
    team_run = models.ForeignKey(
        "team_runtime.TeamRun",
        on_delete=models.PROTECT,
        related_name="product_promotion_assessments",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="product_promotion_assessments",
    )
    mandate_version = models.PositiveBigIntegerField()
    portfolio_snapshot = models.ForeignKey(
        PortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="product_promotion_assessments",
    )
    catalog_product_id = models.UUIDField()
    catalog_snapshot_id = models.UUIDField()
    catalog_snapshot_version = models.PositiveBigIntegerField()
    index_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    product_snapshot = models.ForeignKey(
        ProductSnapshot,
        on_delete=models.PROTECT,
        related_name="promotion_assessments",
        null=True,
        blank=True,
    )
    assessment_version = models.PositiveBigIntegerField(default=1)
    gate_result_ids = models.JSONField(default=list)
    status = models.CharField(max_length=24, choices=ProductPromotionStatus)
    reason_codes = models.JSONField(default=list, blank=True)
    evidence_refs = models.JSONField(default=list, blank=True)
    source_artifact_ids = models.JSONField(default=list, blank=True)
    rule_bundle_version = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "assessment_version",
                ],
                name="portfolio_assessment_input_version_uniq",
            ),
            models.CheckConstraint(
                condition=Q(catalog_snapshot_version__gte=1) & Q(assessment_version__gte=1),
                name="portfolio_assessment_versions_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=ProductPromotionStatus.NOT_READY)
                    | Q(
                        status__in=[
                            ProductPromotionStatus.READY,
                            ProductPromotionStatus.REVIEW_REQUIRED,
                        ],
                        product_snapshot__isnull=False,
                    )
                ),
                name="portfolio_assessment_snapshot_required",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "team_run": self.team_run,
            "portfolio_snapshot": self.portfolio_snapshot,
        }.items():
            errors.update(_mode_scope_errors(self, field, related))
        if self.mandate.organization_id != self.organization_id:
            errors["mandate"] = "Mandate organization mismatch."
        if self.mandate.execution_mode != self.execution_mode:
            errors["mandate"] = "Mandate execution mode mismatch."
        if self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.team_run.mandate_id != self.mandate_id:
            errors["team_run"] = "Team run must use the pinned mandate."
        if self.portfolio_snapshot.team_run_id != self.team_run_id:
            errors["portfolio_snapshot"] = "Assessment snapshot must belong to the team run."
        frozen_item = self.portfolio_snapshot.items.filter(
            catalog_product_id=self.catalog_product_id,
            catalog_snapshot_id=self.catalog_snapshot_id,
            catalog_snapshot_version=self.catalog_snapshot_version,
            index_content_hash=self.index_content_hash,
        ).first()
        if not frozen_item:
            errors["catalog_product_id"] = (
                "Assessment must match one frozen portfolio snapshot item."
            )
        if self.product_snapshot_id:
            errors.update(_mode_scope_errors(self, "product_snapshot", self.product_snapshot))
            if self.product_snapshot.portfolio_snapshot_id != self.portfolio_snapshot_id:
                errors["product_snapshot"] = (
                    "Assessment product must belong to the same portfolio snapshot."
                )
            expected = {
                "catalog_product_id": self.product_snapshot.catalog_product_id,
                "catalog_snapshot_id": self.product_snapshot.catalog_snapshot_id,
                "catalog_snapshot_version": self.product_snapshot.catalog_snapshot_version,
                "index_content_hash": self.product_snapshot.catalog_content_hash,
            }
            for field, value in expected.items():
                if not _frozen_value_matches(field, getattr(self, field), value):
                    errors[field] = "Assessment reference must match its product snapshot."
        elif self.status != ProductPromotionStatus.NOT_READY:
            errors["product_snapshot"] = "READY/REVIEW_REQUIRED require a full snapshot."
        elif not self.reason_codes or not set(self.reason_codes).issubset(
            INDEX_HARD_FAILURE_REASON_CODES
        ):
            errors["reason_codes"] = (
                "Snapshot-free NOT_READY requires only approved index hard-failure reasons."
            )
        gate_outcomes: list[str] = []
        gate_reason_codes: list[str] = []
        gate_ids: list[uuid.UUID] = []
        if not isinstance(self.reason_codes, list) or any(
            not isinstance(code, str) or not code for code in self.reason_codes
        ):
            errors["reason_codes"] = "Assessment reason codes must be non-empty strings."
        elif len(self.reason_codes) != len(set(self.reason_codes)):
            errors["reason_codes"] = "Assessment reason codes must be unique."
        if not isinstance(self.gate_result_ids, list) or not self.gate_result_ids:
            errors["gate_result_ids"] = "Assessment requires at least one gate result ID."
        else:
            try:
                gate_ids = [uuid.UUID(str(gate_id)) for gate_id in self.gate_result_ids]
            except (AttributeError, TypeError, ValueError):
                errors["gate_result_ids"] = "Gate result IDs must be UUID values."
            else:
                if len(gate_ids) != len(set(gate_ids)):
                    errors["gate_result_ids"] = "Gate result IDs must be unique."
        if gate_ids and "gate_result_ids" not in errors:
            gates = list(ProductPromotionGateResult.objects.filter(id__in=gate_ids))
            if len(gates) != len(gate_ids):
                errors["gate_result_ids"] = "Every gate result ID must exist."
            else:
                gates_by_id = {gate.id: gate for gate in gates}
                ordered_gates = [gates_by_id[gate_id] for gate_id in gate_ids]
                if [gate.ordinal for gate in ordered_gates] != list(
                    range(1, len(ordered_gates) + 1)
                ):
                    errors["gate_result_ids"] = (
                        "Gate result IDs must preserve contiguous deterministic order."
                    )
                expected_gate_scope = {
                    "organization_id": self.organization_id,
                    "execution_mode": self.execution_mode,
                    "simulation": self.simulation,
                    "scenario_id": self.scenario_id,
                    "team_run_id": self.team_run_id,
                    "mandate_id": self.mandate_id,
                    "mandate_version": self.mandate_version,
                    "portfolio_snapshot_id": self.portfolio_snapshot_id,
                    "catalog_product_id": self.catalog_product_id,
                    "catalog_snapshot_id": self.catalog_snapshot_id,
                    "catalog_snapshot_version": self.catalog_snapshot_version,
                    "index_content_hash": self.index_content_hash,
                    "assessment_version": self.assessment_version,
                    "rule_bundle_version": self.rule_bundle_version,
                }
                for gate in ordered_gates:
                    if any(
                        not _frozen_value_matches(field, getattr(gate, field), expected)
                        for field, expected in expected_gate_scope.items()
                    ):
                        errors["gate_result_ids"] = (
                            "Every gate must share the assessment organization, mode, scenario, "
                            "lineage, input version, and rule bundle."
                        )
                        break
                    if self.product_snapshot_id and gate.product_snapshot_id not in {
                        None,
                        self.product_snapshot_id,
                    }:
                        errors["gate_result_ids"] = (
                            "Gate product snapshot must match the assessment snapshot."
                        )
                        break
                    if not self.product_snapshot_id and gate.product_snapshot_id is not None:
                        errors["gate_result_ids"] = (
                            "Index-only assessment cannot reference full-snapshot gates."
                        )
                        break
                    gate_outcomes.append(gate.outcome)
                    gate_reason_codes.extend(gate.reason_codes)
        if gate_outcomes:
            if self.status == ProductPromotionStatus.READY and any(
                outcome != "PASS" for outcome in gate_outcomes
            ):
                errors["status"] = "READY requires every gate to pass."
            elif self.status == ProductPromotionStatus.REVIEW_REQUIRED and (
                "FAIL" in gate_outcomes or "UNKNOWN" not in gate_outcomes
            ):
                errors["status"] = "REVIEW_REQUIRED requires unknown gates and no failed gate."
            elif self.status == ProductPromotionStatus.NOT_READY and "FAIL" not in gate_outcomes:
                errors["status"] = "NOT_READY requires at least one failed gate."
            if set(self.reason_codes) != set(gate_reason_codes):
                errors["reason_codes"] = (
                    "Assessment reason codes must match its structured gate results."
                )
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name not in {"updated_at"}
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("ProductPromotionAssessment is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ProductMarketHypothesis(PortfolioModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="product_market_hypotheses",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="product_market_hypotheses",
    )
    mandate_version = models.PositiveBigIntegerField()
    portfolio_snapshot = models.ForeignKey(
        PortfolioSnapshot,
        on_delete=models.PROTECT,
        related_name="product_market_hypotheses",
    )
    product_snapshot = models.ForeignKey(
        ProductSnapshot,
        on_delete=models.PROTECT,
        related_name="product_market_hypotheses",
    )
    product_promotion_assessment = models.ForeignKey(
        ProductPromotionAssessment,
        on_delete=models.PROTECT,
        related_name="product_market_hypotheses",
    )
    application_scenario = models.CharField(max_length=255)
    downstream_industry = models.CharField(max_length=255)
    target_account_type = models.CharField(max_length=255)
    geographic_region = models.CharField(max_length=255)
    preferred_channel = models.CharField(max_length=64)
    value_proposition = models.TextField()
    conversion_action = models.CharField(max_length=255)
    supporting_evidence = models.JSONField(default=list)
    assumptions = models.JSONField(default=list, blank=True)
    unknowns = models.JSONField(default=list, blank=True)
    risks = models.JSONField(default=list, blank=True)
    product_market_gates = models.JSONField(default=list)
    product_market_score = models.DecimalField(max_digits=7, decimal_places=3)
    score_version = models.CharField(max_length=64)
    selection_rationale = models.JSONField(default=dict)
    confidence = models.DecimalField(max_digits=5, decimal_places=4)
    status = models.CharField(
        max_length=16,
        choices=ProductMarketHypothesisStatus,
        default=ProductMarketHypothesisStatus.PROPOSED,
    )
    version = models.PositiveBigIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="successors",
        null=True,
        blank=True,
    )
    stale_reason_codes = models.JSONField(default=list, blank=True)
    source_artifact_ids = models.JSONField(default=list, blank=True)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [
            *PortfolioModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["team", "execution_mode", "scenario"],
                condition=Q(
                    simulation=True,
                    status__in=[
                        ProductMarketHypothesisStatus.SELECTED,
                        ProductMarketHypothesisStatus.TESTING,
                    ],
                ),
                name="portfolio_one_sim_selected_hyp",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode"],
                condition=Q(
                    simulation=False,
                    status__in=[
                        ProductMarketHypothesisStatus.SELECTED,
                        ProductMarketHypothesisStatus.TESTING,
                    ],
                ),
                name="portfolio_one_live_selected_hyp",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "scenario", "content_hash"],
                condition=Q(simulation=True),
                name="pf_hyp_sim_content_hash_uniq",
            ),
            models.UniqueConstraint(
                fields=["team", "execution_mode", "content_hash"],
                condition=Q(simulation=False),
                name="pf_hyp_live_content_hash_uniq",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="portfolio_hypothesis_version_positive",
            ),
            models.CheckConstraint(
                condition=Q(product_market_score__gte=0) & Q(product_market_score__lte=100),
                name="portfolio_hypothesis_score_range",
            ),
            models.CheckConstraint(
                condition=Q(confidence__gte=0) & Q(confidence__lte=1),
                name="portfolio_hypothesis_confidence_range",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="pf_hyp_org_mode_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "portfolio_snapshot": self.portfolio_snapshot,
            "product_snapshot": self.product_snapshot,
            "product_promotion_assessment": self.product_promotion_assessment,
        }.items():
            errors.update(_mode_scope_errors(self, field, related))
        if self.team.organization_id != self.organization_id:
            errors["team"] = "Team organization mismatch."
        if self.mandate.organization_id != self.organization_id:
            errors["mandate"] = "Mandate organization mismatch."
        if self.mandate.company_growth_team_id != self.team_id:
            errors["mandate"] = "Mandate must belong to the hypothesis team."
        if self.mandate.execution_mode != self.execution_mode:
            errors["mandate"] = "Mandate execution mode mismatch."
        if self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.product_snapshot.portfolio_snapshot_id != self.portfolio_snapshot_id:
            errors["product_snapshot"] = "Product must belong to the portfolio snapshot."
        assessment = self.product_promotion_assessment
        if assessment.status != ProductPromotionStatus.READY:
            errors["product_promotion_assessment"] = "Only READY products can form hypotheses."
        if assessment.product_snapshot_id != self.product_snapshot_id:
            errors["product_promotion_assessment"] = "Assessment product mismatch."
        if assessment.mandate_id != self.mandate_id:
            errors["product_promotion_assessment"] = "Assessment mandate mismatch."
        if assessment.portfolio_snapshot_id != self.portfolio_snapshot_id:
            errors["product_promotion_assessment"] = "Assessment portfolio mismatch."
        if self.supersedes_id:
            previous = self.supersedes
            errors.update(_mode_scope_errors(self, "supersedes", previous))
            if (
                previous.team_id != self.team_id
                or previous.product_snapshot_id != self.product_snapshot_id
            ):
                errors["supersedes"] = "A version can only supersede the same team/product lineage."
            if previous.version >= self.version:
                errors["version"] = "A successor must have a greater version."
        errors.update(
            _immutable_field_errors(
                self,
                tuple(
                    field.attname
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "status",
                        "selection_rationale",
                        "stale_reason_codes",
                        "updated_at",
                    }
                ),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        # Proposal content and lineage are immutable.  State/rationale remain mutable
        # because the deterministic lifecycle service is the sole transition owner.
        self.clean()
        return super().save(*args, **kwargs)


class OpportunityBacklogItem(PortfolioModeBoundModel):
    team = models.ForeignKey(
        "teams.CompanyGrowthTeam",
        on_delete=models.PROTECT,
        related_name="opportunity_backlog_items",
    )
    hypothesis = models.OneToOneField(
        ProductMarketHypothesis,
        on_delete=models.PROTECT,
        related_name="backlog_item",
    )
    priority = models.IntegerField(default=0)
    priority_reason_codes = models.JSONField(default=list)
    blocked_reason_codes = models.JSONField(default=list, blank=True)
    next_review_at = models.DateTimeField(null=True, blank=True)
    last_team_run = models.ForeignKey(
        "team_runtime.TeamRun",
        on_delete=models.PROTECT,
        related_name="opportunity_backlog_items",
        null=True,
        blank=True,
    )

    class Meta(PortfolioModeBoundModel.Meta):
        constraints = [*PortfolioModeBoundModel.Meta.constraints]
        indexes = [
            models.Index(
                fields=["team", "priority", "next_review_at"],
                name="portfolio_backlog_schedule_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _mode_scope_errors(self, "hypothesis", self.hypothesis)
        if self.team.organization_id != self.organization_id:
            errors["team"] = "Team organization mismatch."
        if self.hypothesis.team_id != self.team_id:
            errors["hypothesis"] = "Backlog hypothesis must belong to the team."
        if self.last_team_run_id:
            errors.update(_mode_scope_errors(self, "last_team_run", self.last_team_run))
            if self.last_team_run.team_id != self.team_id:
                errors["last_team_run"] = "Last team run must belong to the team."
        if errors:
            raise ValidationError(errors)
