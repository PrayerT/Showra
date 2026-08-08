from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q

from common.models import TimeStampedUUIDModel
from providers.contracts import canonical_sha256
from teams.models import ExecutionMode

sha256_validator = RegexValidator(
    regex=r"^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)


class JourneyStatus(models.TextChoices):
    DISCOVERED = "DISCOVERED", "Discovered"
    ENRICHING = "ENRICHING", "Enriching"
    SCREENING = "SCREENING", "Screening"
    ELIGIBLE = "ELIGIBLE", "Eligible"
    CHANNEL_READY = "CHANNEL_READY", "Channel ready"
    PAGE_READY = "PAGE_READY", "Page ready"
    DELIVERY_READY = "DELIVERY_READY", "Delivery ready"
    SENT = "SENT", "Sent"
    ENGAGED = "ENGAGED", "Engaged"
    HANDOFF = "HANDOFF", "Handoff"
    CONVERTED = "CONVERTED", "Converted"
    REVIEW = "REVIEW", "Review"
    EXCLUDED = "EXCLUDED", "Excluded"
    SUPPRESSED = "SUPPRESSED", "Suppressed"
    DELIVERY_FAILED = "DELIVERY_FAILED", "Delivery failed"
    CLOSED_NO_RESPONSE = "CLOSED_NO_RESPONSE", "Closed without response"
    CLOSED_NOT_CONVERTED = "CLOSED_NOT_CONVERTED", "Closed not converted"
    DO_NOT_CONTACT = "DO_NOT_CONTACT", "Do not contact"


class GateOutcome(models.TextChoices):
    PASS = "PASS", "Pass"
    FAIL = "FAIL", "Fail"
    UNKNOWN = "UNKNOWN", "Unknown"


class EvidenceScope(models.TextChoices):
    ENTITY_IDENTITY = "ENTITY_IDENTITY", "Entity identity"
    PRODUCT_LINE = "PRODUCT_LINE", "Product line"
    DIRECT_CHAIN = "DIRECT_CHAIN", "Direct procurement chain"
    MAKE_BUY = "MAKE_BUY", "Make or buy"
    APPLICATION = "APPLICATION", "Application"
    DEMAND = "DEMAND", "Demand"
    CHANNEL = "CHANNEL", "Channel"


class EpistemicType(models.TextChoices):
    VERIFIED_FACT = "VERIFIED_FACT", "Verified fact"
    SUPPORTED_INFERENCE = "SUPPORTED_INFERENCE", "Supported inference"
    HYPOTHESIS = "HYPOTHESIS", "Hypothesis"
    UNKNOWN = "UNKNOWN", "Unknown"


class DeliveryReadiness(models.TextChoices):
    NOT_READY = "NOT_READY", "Not ready"
    READY = "READY", "Ready"
    REVIEW_REQUIRED = "REVIEW_REQUIRED", "Review required"


class ChannelEndpointStatus(models.TextChoices):
    DISCOVERED = "DISCOVERED", "Discovered"
    VALIDATING = "VALIDATING", "Validating"
    VALID = "VALID", "Valid"
    INVALID = "INVALID", "Invalid"
    EXPIRED = "EXPIRED", "Expired"
    REVOKED = "REVOKED", "Revoked"


class PageStatus(models.TextChoices):
    GENERATED = "GENERATED", "Generated"
    VALIDATING = "VALIDATING", "Validating"
    READY = "READY", "Ready"
    BLOCKED = "BLOCKED", "Blocked"
    DISABLED = "DISABLED", "Disabled"
    EXPIRED = "EXPIRED", "Expired"
    FAILED = "FAILED", "Failed"


class MessageStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    AUDITING = "AUDITING", "Auditing"
    READY = "READY", "Ready"
    BLOCKED = "BLOCKED", "Blocked"
    SUPERSEDED = "SUPERSEDED", "Superseded"


class PolicyDecision(models.TextChoices):
    ALLOW = "ALLOW", "Allow"
    BLOCK = "BLOCK", "Block"
    REVIEW = "REVIEW", "Review"
    DEFER = "DEFER", "Defer"


class PolicyRecordStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    INVALIDATED = "INVALIDATED", "Invalidated"
    EXPIRED = "EXPIRED", "Expired"


class DeliveryAttemptStatus(models.TextChoices):
    PREPARED = "PREPARED", "Prepared"
    SUBMITTED = "SUBMITTED", "Submitted"
    SENT = "SENT", "Sent"
    DELIVERED = "DELIVERED", "Delivered"
    FAILED = "FAILED", "Failed"
    UNKNOWN = "UNKNOWN", "Unknown"


class SmtpDeliveryLedgerState(models.TextChoices):
    PREPARED = "PREPARED", "Prepared"
    SENDING = "SENDING", "Sending"
    ACCEPTED = "ACCEPTED", "Accepted"
    FAILED = "FAILED", "Failed"
    UNKNOWN = "UNKNOWN", "Unknown"


class EngagementEventType(models.TextChoices):
    DELIVERY_SENT = "DELIVERY_SENT", "Delivery sent"
    DELIVERY_DELIVERED = "DELIVERY_DELIVERED", "Delivery delivered"
    DELIVERY_BOUNCED = "DELIVERY_BOUNCED", "Delivery bounced"
    PAGE_OPENED = "PAGE_OPENED", "Page opened"
    PRODUCT_VIEWED = "PRODUCT_VIEWED", "Product viewed"
    SPEC_VIEWED = "SPEC_VIEWED", "Specification viewed"
    EVIDENCE_VIEWED = "EVIDENCE_VIEWED", "Evidence viewed"
    CTA_CLICKED = "CTA_CLICKED", "CTA clicked"
    REPLY_RECEIVED = "REPLY_RECEIVED", "Reply received"
    SAMPLE_REQUESTED = "SAMPLE_REQUESTED", "Sample requested"
    INQUIRY_SUBMITTED = "INQUIRY_SUBMITTED", "Inquiry submitted"
    REJECTED = "REJECTED", "Rejected"
    UNSUBSCRIBED = "UNSUBSCRIBED", "Unsubscribed"
    COMPLAINT_RECEIVED = "COMPLAINT_RECEIVED", "Complaint received"
    PAGE_EXPIRED = "PAGE_EXPIRED", "Page expired"


class SuppressionPermanence(models.TextChoices):
    PERMANENT = "PERMANENT", "Permanent"
    UNTIL = "UNTIL", "Until"


class SuppressionStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    REVOKED = "REVOKED", "Revoked"


class StopReason(models.TextChoices):
    REPLY = "REPLY", "Reply"
    INQUIRY = "INQUIRY", "Inquiry"
    SAMPLE_REQUEST = "SAMPLE_REQUEST", "Sample request"
    REJECTION = "REJECTION", "Rejection"
    UNSUBSCRIBE = "UNSUBSCRIBE", "Unsubscribe"
    COMPLAINT = "COMPLAINT", "Complaint"


class FollowupStatus(models.TextChoices):
    SCHEDULED = "SCHEDULED", "Scheduled"
    DUE = "DUE", "Due"
    EXECUTED = "EXECUTED", "Executed"
    CANCELLED = "CANCELLED", "Cancelled"
    EXPIRED = "EXPIRED", "Expired"


class HandoffType(models.TextChoices):
    ACCOUNT_REVIEW = "ACCOUNT_REVIEW", "Account review"
    DATA_REVIEW = "DATA_REVIEW", "Data review"
    TECHNICAL_REVIEW = "TECHNICAL_REVIEW", "Technical review"
    POLICY_REVIEW = "POLICY_REVIEW", "Policy review"
    REPLY = "REPLY", "Reply"
    INQUIRY = "INQUIRY", "Inquiry"
    SAMPLE_REQUEST = "SAMPLE_REQUEST", "Sample request"
    SALES_OPPORTUNITY = "SALES_OPPORTUNITY", "Sales opportunity"
    GRADUATION_REVIEW = "GRADUATION_REVIEW", "Graduation review"


class HandoffStatus(models.TextChoices):
    OPEN = "OPEN", "Open"
    ACCEPTED = "ACCEPTED", "Accepted"
    RESOLVED = "RESOLVED", "Resolved"
    CANCELLED = "CANCELLED", "Cancelled"


class AiRecommendationAction(models.TextChoices):
    CONTINUE = "CONTINUE", "Continue"
    ITERATE = "ITERATE", "Iterate"
    STOP = "STOP", "Stop"
    PAUSE = "PAUSE", "Pause"


class AiRecommendationStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACCEPTED = "ACCEPTED", "Accepted"
    REJECTED = "REJECTED", "Rejected"
    SUPERSEDED = "SUPERSEDED", "Superseded"


class ReservationStatus(models.TextChoices):
    RESERVED = "RESERVED", "Reserved"
    COMMITTED = "COMMITTED", "Committed"
    RELEASED = "RELEASED", "Released"


class ContactKind(models.TextChoices):
    INITIAL = "INITIAL", "Initial outreach"
    FOLLOWUP = "FOLLOWUP", "Follow-up"


def _immutable_field_errors(instance, fields: tuple[str, ...]) -> dict[str, str]:
    if not instance.pk:
        return {}
    stored = type(instance)._base_manager.filter(pk=instance.pk).values(*fields).first()
    if not stored:
        return {}
    return {
        field: "This lineage value is immutable; create a new version instead."
        for field in fields
        if stored[field] != getattr(instance, field)
    }


def _related_scope_errors(instance, field: str, related) -> dict[str, str]:
    errors: dict[str, str] = {}
    if related.organization_id != instance.organization_id:
        errors[field] = "Related record must belong to the same organization."
    elif getattr(related, "execution_mode", instance.execution_mode) != instance.execution_mode:
        errors[field] = "Related record must use the same execution mode."
    elif getattr(related, "simulation", instance.simulation) != instance.simulation:
        errors[field] = "Related record must use the same simulation context."
    elif getattr(related, "scenario_id", instance.scenario_id) != instance.scenario_id:
        errors[field] = "Related record must use the same scenario."
    return errors


class JourneyModeBoundModel(TimeStampedUUIDModel):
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
            errors["simulation"] = "LIVE records cannot contain simulation context."
        if self.scenario_id:
            if self.scenario.organization_id != self.organization_id:
                errors["scenario"] = "Scenario organization mismatch."
            elif self.scenario.execution_mode != self.execution_mode:
                errors["scenario"] = "Scenario execution mode mismatch."
        errors.update(
            _immutable_field_errors(
                self,
                ("organization_id", "execution_mode", "simulation", "scenario_id"),
            )
        )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


class ProspectJourney(JourneyModeBoundModel):
    campaign = models.ForeignKey(
        "experiments.AutopilotCampaign",
        on_delete=models.PROTECT,
        related_name="journeys",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="prospect_journeys",
    )
    mandate_version = models.PositiveBigIntegerField()
    hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="prospect_journeys",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="prospect_journeys",
    )
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="prospect_journeys",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    normalized_account_key = models.CharField(max_length=512)
    legal_entity_key = models.CharField(max_length=512, blank=True)
    account_profile = models.JSONField(default=dict)
    account_type = models.CharField(max_length=255)
    evidence_refs = models.JSONField(default=list, blank=True)
    account_gate_status = models.CharField(
        max_length=16,
        choices=GateOutcome,
        default=GateOutcome.UNKNOWN,
    )
    account_match_score = models.DecimalField(max_digits=7, decimal_places=3, default=0)
    priority_band = models.CharField(max_length=1, blank=True)
    risks = models.JSONField(default=list, blank=True)
    unknowns = models.JSONField(default=list, blank=True)
    delivery_readiness = models.CharField(
        max_length=24,
        choices=DeliveryReadiness,
        default=DeliveryReadiness.NOT_READY,
    )
    outcome = models.CharField(max_length=64, blank=True)
    status = models.CharField(
        max_length=32,
        choices=JourneyStatus,
        default=JourneyStatus.DISCOVERED,
    )
    version = models.PositiveBigIntegerField(default=1)
    personalized_page_version = models.ForeignKey(
        "PersonalizedPageVersion",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )
    latest_policy_decision = models.ForeignKey(
        "PolicyDecisionRecord",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )
    latest_delivery_attempt = models.ForeignKey(
        "DeliveryAttempt",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )
    latest_engagement_event = models.ForeignKey(
        "EngagementEvent",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )
    followup_schedule = models.ForeignKey(
        "FollowupSchedule",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )
    handoff = models.ForeignKey(
        "Handoff",
        on_delete=models.PROTECT,
        related_name="current_for_journeys",
        null=True,
        blank=True,
    )

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["campaign", "normalized_account_key"],
                name="journey_campaign_account_uniq",
            ),
            models.CheckConstraint(
                condition=Q(account_match_score__gte=0) & Q(account_match_score__lte=100),
                name="journey_account_score_range",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="journey_version_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "execution_mode", "status"],
                name="journey_org_mode_status_idx",
            ),
            models.Index(
                fields=["organization", "normalized_account_key"],
                name="journey_org_account_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "campaign": self.campaign,
            "hypothesis": self.hypothesis,
            "product_snapshot": self.product_snapshot,
            "runtime_binding": self.runtime_binding,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.mandate.organization_id != self.organization_id:
            errors["mandate"] = "Mandate organization mismatch."
        elif self.mandate.execution_mode != self.execution_mode:
            errors["mandate"] = "Mandate execution mode mismatch."
        elif self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        if self.campaign.mandate_id != self.mandate_id:
            errors["campaign"] = "Campaign mandate mismatch."
        if self.campaign.hypothesis_id != self.hypothesis_id:
            errors["hypothesis"] = "Journey hypothesis must match its campaign."
        if self.campaign.product_snapshot_id != self.product_snapshot_id:
            errors["product_snapshot"] = "Journey product must match its campaign."
        if self.campaign.runtime_binding_id != self.runtime_binding_id:
            errors["runtime_binding"] = "Journey binding must match its campaign."
        if self.runtime_binding.activation_epoch != self.activation_epoch:
            errors["activation_epoch"] = "Activation epoch mismatch."
        if self.runtime_binding.generation != self.binding_generation:
            errors["binding_generation"] = "Binding generation mismatch."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "campaign_id",
                    "mandate_id",
                    "mandate_version",
                    "hypothesis_id",
                    "product_snapshot_id",
                    "runtime_binding_id",
                    "activation_epoch",
                    "binding_generation",
                    "normalized_account_key",
                    "legal_entity_key",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class EvidenceObject(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="evidence_objects",
    )
    evidence_ref = models.CharField(max_length=512)
    scope = models.CharField(max_length=32, choices=EvidenceScope)
    source_type = models.CharField(max_length=64)
    source_tier = models.CharField(max_length=32)
    provider_name = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=64)
    source_url = models.CharField(max_length=2048)
    canonical_url = models.CharField(max_length=2048)
    external_source_id = models.CharField(max_length=512, blank=True)
    fetched_at = models.DateTimeField()
    published_at = models.DateTimeField(null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    locator = models.CharField(max_length=512, blank=True)
    excerpt = models.TextField(blank=True)
    legal_basis = models.CharField(max_length=128)
    license_ref = models.CharField(max_length=512, blank=True)
    retention_policy = models.CharField(max_length=128)
    language = models.CharField(max_length=16, blank=True)
    country = models.CharField(max_length=8, blank=True)
    subject_entity_ref = models.CharField(max_length=512)
    predicate = models.CharField(max_length=255)
    object_value = models.JSONField(default=dict)
    epistemic_type = models.CharField(max_length=32, choices=EpistemicType)
    confidence = models.DecimalField(max_digits=5, decimal_places=4)
    valid_until = models.DateTimeField(null=True, blank=True)
    contradiction_refs = models.JSONField(default=list, blank=True)
    extraction_model_version = models.CharField(max_length=128, blank=True)
    extraction_prompt_version = models.CharField(max_length=128, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "evidence_ref"],
                name="journey_evidence_ref_uniq",
            ),
            models.UniqueConstraint(
                fields=["journey", "canonical_url", "content_hash", "predicate"],
                name="journey_evidence_content_uniq",
            ),
            models.CheckConstraint(
                condition=Q(confidence__gte=0) & Q(confidence__lte=1),
                name="journey_evidence_confidence_range",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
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


class GateResult(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="gate_results",
    )
    gate_code = models.CharField(max_length=64)
    critical = models.BooleanField(default=True)
    outcome = models.CharField(max_length=16, choices=GateOutcome)
    required_predicates = models.JSONField(default=list)
    evidence_refs = models.JSONField(default=list, blank=True)
    contrary_evidence_refs = models.JSONField(default=list, blank=True)
    reason_codes = models.JSONField(default=list)
    rule_version = models.CharField(max_length=64)
    input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    evaluated_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "gate_code", "rule_version", "input_hash"],
                name="journey_gate_evaluation_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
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


class ScoreComponent(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="score_components",
    )
    dimension = models.CharField(max_length=64)
    score = models.DecimalField(max_digits=7, decimal_places=3)
    max_score = models.DecimalField(max_digits=7, decimal_places=3)
    reason_codes = models.JSONField(default=list)
    evidence_refs = models.JSONField(default=list, blank=True)
    score_version = models.CharField(max_length=64)
    input_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "dimension", "score_version"],
                name="journey_score_dimension_uniq",
            ),
            models.CheckConstraint(
                condition=Q(score__gte=0)
                & Q(max_score__gte=0)
                & Q(score__lte=models.F("max_score")),
                name="journey_score_component_range",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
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


class ChannelEndpoint(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="channel_endpoints",
    )
    provider_binding_version = models.CharField(max_length=128)
    provider_scenario_ref = models.CharField(max_length=512)
    provider_endpoint_ref = models.CharField(max_length=512)
    endpoint_type = models.CharField(max_length=64)
    normalized_endpoint = models.CharField(max_length=512)
    source_ref = models.CharField(max_length=1024)
    authorization_basis = models.CharField(max_length=128)
    validation_version = models.CharField(max_length=64)
    status = models.CharField(
        max_length=16,
        choices=ChannelEndpointStatus,
        default=ChannelEndpointStatus.DISCOVERED,
    )
    reason_codes = models.JSONField(default=list, blank=True)
    validated_at = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "provider_binding_version", "normalized_endpoint"],
                name="journey_channel_endpoint_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "provider_binding_version",
                    "provider_scenario_ref",
                    "provider_endpoint_ref",
                    "endpoint_type",
                    "normalized_endpoint",
                    "source_ref",
                    "authorization_basis",
                    "content_hash",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class PersonalizedPageVersion(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="page_versions",
    )
    campaign = models.ForeignKey(
        "experiments.AutopilotCampaign",
        on_delete=models.PROTECT,
        related_name="page_versions",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="personalized_page_versions",
    )
    version = models.PositiveBigIntegerField(default=1)
    provider_binding_version = models.CharField(max_length=128)
    provider_page_version_ref = models.CharField(max_length=512)
    template_version = models.CharField(max_length=128)
    approved_claim_refs = models.JSONField(default=list)
    content_ref = models.CharField(max_length=1024)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    public_access = models.BooleanField(default=False)
    token_digest = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=16, choices=PageStatus, default=PageStatus.GENERATED)
    ready_at = models.DateTimeField(null=True, blank=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "version"],
                name="journey_page_version_uniq",
            ),
            models.CheckConstraint(
                condition=~Q(execution_mode=ExecutionMode.DRY_RUN) | Q(public_access=False),
                name="journey_dry_page_private",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="journey_page_version_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "journey": self.journey,
            "campaign": self.campaign,
            "product_snapshot": self.product_snapshot,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.campaign_id != self.journey.campaign_id:
            errors["campaign"] = "Page campaign must match its Journey."
        if self.product_snapshot_id != self.journey.product_snapshot_id:
            errors["product_snapshot"] = "Page product must match its Journey."
        if self.execution_mode == ExecutionMode.DRY_RUN and self.public_access:
            errors["public_access"] = "DRY_RUN pages must remain private."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "campaign_id",
                    "product_snapshot_id",
                    "version",
                    "provider_binding_version",
                    "provider_page_version_ref",
                    "template_version",
                    "approved_claim_refs",
                    "content_ref",
                    "content_hash",
                    "public_access",
                    "token_digest",
                    "expires_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class MessageVersion(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="message_versions",
    )
    page_version = models.ForeignKey(
        PersonalizedPageVersion,
        on_delete=models.PROTECT,
        related_name="message_versions",
    )
    version = models.PositiveBigIntegerField(default=1)
    message_type = models.CharField(max_length=64)
    content_ref = models.CharField(max_length=1024)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    approved_claim_refs = models.JSONField(default=list)
    claim_audit_version = models.CharField(max_length=64)
    audit_reason_codes = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=16, choices=MessageStatus, default=MessageStatus.DRAFT)
    audited_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "version"],
                name="journey_message_version_uniq",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="journey_message_version_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "journey": self.journey,
            "page_version": self.page_version,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.page_version.journey_id != self.journey_id:
            errors["page_version"] = "Message page must belong to its Journey."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "page_version_id",
                    "version",
                    "message_type",
                    "content_ref",
                    "content_hash",
                    "approved_claim_refs",
                    "claim_audit_version",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class SmtpAuditedMessagePayload(JourneyModeBoundModel):
    """Frozen, replayable body that produced one READY MessageVersion hash."""

    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="smtp_audited_message_payloads",
    )
    message_version = models.OneToOneField(
        MessageVersion,
        on_delete=models.PROTECT,
        related_name="smtp_audited_payload",
    )
    channel_endpoint = models.ForeignKey(
        ChannelEndpoint,
        on_delete=models.PROTECT,
        related_name="smtp_audited_message_payloads",
    )
    schema_version = models.CharField(max_length=64)
    message_document = models.JSONField()
    message_document_hash = models.CharField(max_length=71, validators=[sha256_validator])
    page_url = models.CharField(max_length=2048)
    unsubscribe_url = models.CharField(max_length=2048)
    sender_identity_ref = models.CharField(max_length=160)
    content_audit_receipt_ref = models.CharField(max_length=160, unique=True)
    content_audit_receipt_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    payload_hash = models.CharField(max_length=71, validators=[sha256_validator])
    frozen_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.SANDBOX, simulation=True),
                name="journey_smtp_payload_sandbox_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "journey": self.journey,
            "message_version": self.message_version,
            "channel_endpoint": self.channel_endpoint,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.message_version.journey_id != self.journey_id:
            errors["message_version"] = "SMTP message must belong to its Journey."
        if self.channel_endpoint.journey_id != self.journey_id:
            errors["channel_endpoint"] = "SMTP endpoint must belong to its Journey."
        if self.message_document_hash != self.message_version.content_hash:
            errors["message_document_hash"] = "SMTP document must match MessageVersion hash."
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


class SmtpDeliveryLedgerEntry(JourneyModeBoundModel):
    """Durable SMTP prepare/send CAS and immutable provider receipt ledger."""

    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="smtp_delivery_ledger_entries",
    )
    message_payload = models.ForeignKey(
        SmtpAuditedMessagePayload,
        on_delete=models.PROTECT,
        related_name="delivery_ledger_entries",
    )
    channel_endpoint = models.ForeignKey(
        ChannelEndpoint,
        on_delete=models.PROTECT,
        related_name="smtp_delivery_ledger_entries",
    )
    provider_id = models.CharField(max_length=160)
    provider_version = models.CharField(max_length=160)
    prepared_delivery_id = models.CharField(max_length=160)
    idempotency_key = models.CharField(max_length=160)
    request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    envelope_document = models.JSONField()
    envelope_hash = models.CharField(max_length=71, validators=[sha256_validator])
    state = models.CharField(
        max_length=16,
        choices=SmtpDeliveryLedgerState,
        default=SmtpDeliveryLedgerState.PREPARED,
    )
    delivery_id = models.CharField(max_length=160, blank=True)
    provider_receipt_ref = models.CharField(max_length=160, blank=True)
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(max_length=71, blank=True, validators=[sha256_validator])
    send_claimed_at = models.DateTimeField(null=True, blank=True)
    terminal_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.SANDBOX, simulation=True),
                name="journey_smtp_ledger_sandbox_only",
            ),
            models.UniqueConstraint(
                fields=["organization", "prepared_delivery_id"],
                name="journey_smtp_prepared_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "execution_mode",
                    "scenario",
                    "idempotency_key",
                ],
                name="journey_smtp_idempotency_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "delivery_id"],
                condition=~Q(delivery_id=""),
                name="journey_smtp_delivery_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "journey": self.journey,
            "message_payload": self.message_payload,
            "channel_endpoint": self.channel_endpoint,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.message_payload.journey_id != self.journey_id:
            errors["message_payload"] = "SMTP payload must belong to its Journey."
        if self.channel_endpoint_id != self.message_payload.channel_endpoint_id:
            errors["channel_endpoint"] = "SMTP ledger endpoint must match its payload."
        if self.state == SmtpDeliveryLedgerState.PREPARED:
            if self.send_claimed_at is not None or self.result_document or self.delivery_id:
                errors["state"] = "PREPARED SMTP ledger cannot carry a send/result receipt."
        elif self.state == SmtpDeliveryLedgerState.SENDING:
            if self.send_claimed_at is None or self.result_document or self.delivery_id:
                errors["state"] = "SENDING SMTP ledger requires only a send claim timestamp."
        elif self.state == SmtpDeliveryLedgerState.UNKNOWN:
            if self.send_claimed_at is None or self.result_document or self.delivery_id:
                errors["state"] = "UNKNOWN SMTP ledger cannot carry a terminal receipt."
        elif self.state in {
            SmtpDeliveryLedgerState.ACCEPTED,
            SmtpDeliveryLedgerState.FAILED,
        } and (
            self.send_claimed_at is None
            or self.terminal_at is None
            or not self.delivery_id
            or not self.provider_receipt_ref
            or not self.result_document
            or not self.result_hash
        ):
            errors["state"] = "Terminal SMTP ledger requires one immutable receipt."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "organization_id",
                    "execution_mode",
                    "simulation",
                    "scenario_id",
                    "journey_id",
                    "message_payload_id",
                    "channel_endpoint_id",
                    "provider_id",
                    "provider_version",
                    "prepared_delivery_id",
                    "idempotency_key",
                    "request_hash",
                    "envelope_document",
                    "envelope_hash",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class PolicyDecisionRecord(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="policy_decisions",
    )
    decision = models.CharField(max_length=16, choices=PolicyDecision)
    input_refs = models.JSONField(default=list)
    input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    rule_bundle_version = models.CharField(max_length=64)
    reason_codes = models.JSONField(default=list)
    status = models.CharField(
        max_length=16,
        choices=PolicyRecordStatus,
        default=PolicyRecordStatus.ACTIVE,
    )
    valid_until = models.DateTimeField()
    invalidated_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "rule_bundle_version", "input_hash"],
                name="journey_policy_input_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "decision",
                    "input_refs",
                    "input_hash",
                    "rule_bundle_version",
                    "reason_codes",
                    "valid_until",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class DeliveryAttempt(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    channel_endpoint = models.ForeignKey(
        ChannelEndpoint,
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    message_version = models.ForeignKey(
        MessageVersion,
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    policy_decision = models.ForeignKey(
        PolicyDecisionRecord,
        on_delete=models.PROTECT,
        related_name="delivery_attempts",
    )
    provider_binding_version = models.CharField(max_length=128)
    logical_operation_id = models.UUIDField()
    action_version = models.PositiveBigIntegerField(default=1)
    idempotency_key = models.CharField(max_length=255)
    authorization_fence = models.CharField(max_length=255, blank=True)
    authorization_fence_version = models.PositiveSmallIntegerField(default=0)
    authorization_fence_document = models.JSONField(default=dict, blank=True)
    prepared_delivery_ref = models.CharField(max_length=512)
    provider_delivery_ref = models.CharField(max_length=512, blank=True)
    provider_receipt_ref = models.CharField(max_length=512, blank=True)
    provider_receipt_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    status = models.CharField(
        max_length=16,
        choices=DeliveryAttemptStatus,
        default=DeliveryAttemptStatus.PREPARED,
    )
    attempt_count = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=128, blank=True)
    prepared_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "logical_operation_id", "action_version"],
                name="journey_delivery_operation_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "scenario", "idempotency_key"],
                condition=Q(simulation=True),
                name="journey_sim_delivery_idem_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "idempotency_key"],
                condition=Q(simulation=False),
                name="journey_live_delivery_idem_uniq",
            ),
            models.CheckConstraint(
                condition=Q(action_version__gte=1),
                name="journey_delivery_action_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "journey": self.journey,
            "runtime_binding": self.runtime_binding,
            "channel_endpoint": self.channel_endpoint,
            "message_version": self.message_version,
            "policy_decision": self.policy_decision,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.runtime_binding_id != self.journey.runtime_binding_id:
            errors["runtime_binding"] = "Attempt binding must match its Journey."
        if self.activation_epoch != self.runtime_binding.activation_epoch:
            errors["activation_epoch"] = "Attempt activation epoch mismatch."
        if self.binding_generation != self.runtime_binding.generation:
            errors["binding_generation"] = "Attempt binding generation mismatch."
        if self.channel_endpoint.journey_id != self.journey_id:
            errors["channel_endpoint"] = "Endpoint must belong to the Journey."
        if self.message_version.journey_id != self.journey_id:
            errors["message_version"] = "Message must belong to the Journey."
        if self.policy_decision.journey_id != self.journey_id:
            errors["policy_decision"] = "Policy decision must belong to the Journey."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "runtime_binding_id",
                    "activation_epoch",
                    "binding_generation",
                    "channel_endpoint_id",
                    "message_version_id",
                    "policy_decision_id",
                    "provider_binding_version",
                    "logical_operation_id",
                    "action_version",
                    "idempotency_key",
                    "prepared_delivery_ref",
                ),
            )
        )
        if self.pk:
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values(
                    "status",
                    "authorization_fence",
                    "authorization_fence_version",
                    "authorization_fence_document",
                    "provider_receipt_hash",
                )
                .first()
            )
            if (
                stored
                and stored["provider_receipt_hash"]
                and (stored["provider_receipt_hash"] != self.provider_receipt_hash)
            ):
                errors["provider_receipt_hash"] = (
                    "Provider receipt hash is immutable after it is first persisted."
                )
            if stored and (
                stored["status"] != DeliveryAttemptStatus.PREPARED
                or stored["authorization_fence"]
                or stored["authorization_fence_version"]
                or stored["authorization_fence_document"]
            ):
                for field in (
                    "authorization_fence",
                    "authorization_fence_version",
                    "authorization_fence_document",
                ):
                    if stored[field] != getattr(self, field):
                        errors[field] = (
                            "Authorization fence evidence is immutable after first submission."
                        )
        if self.status == DeliveryAttemptStatus.PREPARED:
            if (
                self.authorization_fence
                or self.authorization_fence_version != 0
                or self.authorization_fence_document
            ):
                errors["authorization_fence"] = (
                    "PREPARED attempts cannot carry submitted authorization evidence."
                )
        elif self.authorization_fence_version == 2:
            if not isinstance(self.authorization_fence_document, dict) or not (
                self.authorization_fence_document
            ):
                errors["authorization_fence_document"] = (
                    "Authorization fence v2 requires its canonical source document."
                )
            elif self.authorization_fence != canonical_sha256(self.authorization_fence_document):
                errors["authorization_fence"] = (
                    "Authorization fence hash must match its canonical v2 document."
                )
        if errors:
            raise ValidationError(errors)


class EngagementEvent(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="engagement_events",
    )
    provider_binding_version = models.CharField(max_length=128)
    provider_event_id = models.CharField(max_length=512)
    event_type = models.CharField(max_length=32, choices=EngagementEventType)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField()
    payload_schema_version = models.CharField(max_length=64)
    payload_ref = models.CharField(max_length=1024)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_ip_digest = models.CharField(max_length=128, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "provider_binding_version",
                    "provider_event_id",
                ],
                name="journey_provider_event_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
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


class SuppressionEntry(JourneyModeBoundModel):
    normalized_account_key = models.CharField(max_length=512)
    channel_scope = models.CharField(max_length=64)
    source_event_id = models.UUIDField()
    reason_code = models.CharField(max_length=128)
    permanence = models.CharField(max_length=16, choices=SuppressionPermanence)
    suppressed_until = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=SuppressionStatus,
        default=SuppressionStatus.ACTIVE,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="created_growth_suppressions",
        null=True,
        blank=True,
    )
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="revoked_growth_suppressions",
        null=True,
        blank=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "scenario", "source_event_id"],
                condition=Q(simulation=True),
                name="journey_sim_suppression_event_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "source_event_id"],
                condition=Q(simulation=False),
                name="journey_live_supp_event_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(permanence=SuppressionPermanence.PERMANENT, suppressed_until__isnull=True)
                    | Q(permanence=SuppressionPermanence.UNTIL, suppressed_until__isnull=False)
                ),
                name="journey_suppression_duration_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_field_errors(
            self,
            (
                "normalized_account_key",
                "channel_scope",
                "source_event_id",
                "reason_code",
                "permanence",
                "suppressed_until",
            ),
        )
        if errors:
            raise ValidationError(errors)


class AutomationStopLatch(JourneyModeBoundModel):
    journey = models.OneToOneField(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="stop_latch",
    )
    normalized_account_key = models.CharField(max_length=512)
    source_event_id = models.UUIDField(unique=True)
    reason = models.CharField(max_length=32, choices=StopReason)
    latched_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [*JourneyModeBoundModel.Meta.constraints]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
        if self.normalized_account_key != self.journey.normalized_account_key:
            errors["normalized_account_key"] = "Stop latch account must match its Journey."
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


class FollowupSchedule(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="followup_schedules",
    )
    policy_version = models.CharField(max_length=64)
    due_at = models.DateTimeField()
    max_followups = models.PositiveSmallIntegerField()
    completed_followups = models.PositiveSmallIntegerField(default=0)
    trigger_event_id = models.UUIDField(null=True, blank=True)
    stop_reason = models.CharField(max_length=128, blank=True)
    status = models.CharField(
        max_length=16,
        choices=FollowupStatus,
        default=FollowupStatus.SCHEDULED,
    )

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey"],
                condition=Q(status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE]),
                name="journey_one_open_followup",
            ),
            models.CheckConstraint(
                condition=Q(completed_followups__lte=models.F("max_followups")),
                name="journey_followup_count_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
        errors.update(
            _immutable_field_errors(
                self,
                ("journey_id", "policy_version", "due_at", "max_followups"),
            )
        )
        if errors:
            raise ValidationError(errors)


class Handoff(JourneyModeBoundModel):
    subject_type = models.CharField(max_length=64)
    subject_id = models.UUIDField()
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="handoffs",
        null=True,
        blank=True,
    )
    handoff_type = models.CharField(max_length=32, choices=HandoffType)
    reason_codes = models.JSONField(default=list)
    source_event_id = models.UUIDField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=16,
        choices=HandoffStatus,
        default=HandoffStatus.OPEN,
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_growth_handoffs",
        null=True,
        blank=True,
    )
    resolution_code = models.CharField(max_length=64, blank=True)
    # Immutable deterministic evidence snapshot captured at creation: the
    # verified event reference, payload ref/hash and key payload fields.  LIVE
    # evidence must stay faithful to the raw Provider payload; it is never
    # rewritten after the Handoff opens.
    evidence = models.JSONField(default=dict, blank=True)
    # Recommended follow-up action for the takeover centre: a deterministic
    # human-action default at creation (e.g. HUMAN_FOLLOWUP), which an AI
    # decision may refine to CONTINUE | ITERATE | STOP | PAUSE for the
    # automation flow.  The AI recommendation never expands country, channel
    # or budget by itself.
    recommended_action = models.CharField(max_length=64, blank=True)
    recommended_action_reason = models.CharField(max_length=512, blank=True)
    opened_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "subject_type", "subject_id", "handoff_type"],
                condition=Q(status__in=[HandoffStatus.OPEN, HandoffStatus.ACCEPTED]),
                name="journey_one_open_handoff",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.journey_id:
            errors.update(_related_scope_errors(self, "journey", self.journey))
            if self.subject_type == "PROSPECT_JOURNEY" and self.subject_id != self.journey_id:
                errors["subject_id"] = "Journey subject must match journey_id."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "subject_type",
                    "subject_id",
                    "journey_id",
                    "handoff_type",
                    "reason_codes",
                    "source_event_id",
                    "evidence",
                    "opened_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class AiRecommendation(JourneyModeBoundModel):
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="ai_recommendations",
    )
    action = models.CharField(max_length=16, choices=AiRecommendationAction)
    reason_codes = models.JSONField(default=list)
    # Refs to the sanitized real-outcome inputs (events, attempts, policy
    # fence) the recommendation was derived from; never the raw payload body.
    evidence_refs = models.JSONField(default=list)
    # Canonical hash of the sanitized outcome input this recommendation answers.
    input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    model_route = models.CharField(max_length=128)
    proposal_ref = models.CharField(max_length=192, blank=True)
    status = models.CharField(
        max_length=16,
        choices=AiRecommendationStatus,
        default=AiRecommendationStatus.DRAFT,
    )
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="accepted_growth_ai_recommendations",
        null=True,
        blank=True,
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="rejected_growth_ai_recommendations",
        null=True,
        blank=True,
    )
    rejected_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["journey", "input_hash"],
                condition=Q(status=AiRecommendationStatus.DRAFT),
                name="journey_one_draft_ai_recommendation",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "journey", self.journey)
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "journey_id",
                    "action",
                    "reason_codes",
                    "evidence_refs",
                    "input_hash",
                    "model_route",
                    "proposal_ref",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class BudgetReservation(JourneyModeBoundModel):
    delivery_attempt = models.OneToOneField(
        DeliveryAttempt,
        on_delete=models.PROTECT,
        related_name="budget_reservation",
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="budget_reservations",
    )
    campaign = models.ForeignKey(
        "experiments.AutopilotCampaign",
        on_delete=models.PROTECT,
        related_name="budget_reservations",
    )
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="budget_reservations",
    )
    logical_operation_id = models.UUIDField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(
        max_length=16,
        choices=ReservationStatus,
        default=ReservationStatus.RESERVED,
    )
    reserved_at = models.DateTimeField()
    committed_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "logical_operation_id"],
                name="journey_budget_operation_uniq",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=Decimal("0")),
                name="journey_budget_amount_nonnegative",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "delivery_attempt": self.delivery_attempt,
            "campaign": self.campaign,
            "journey": self.journey,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.mandate.organization_id != self.organization_id:
            errors["mandate"] = "Mandate organization mismatch."
        elif self.mandate.execution_mode != self.execution_mode:
            errors["mandate"] = "Mandate execution mode mismatch."
        if self.campaign_id != self.journey.campaign_id:
            errors["campaign"] = "Reservation campaign must match its Journey."
        if self.delivery_attempt.journey_id != self.journey_id:
            errors["delivery_attempt"] = "Reservation attempt must belong to its Journey."
        if self.delivery_attempt.logical_operation_id != self.logical_operation_id:
            errors["logical_operation_id"] = (
                "Reservation logical operation must match its DeliveryAttempt."
            )
        if self.campaign.mandate_id != self.mandate_id:
            errors["mandate"] = "Reservation mandate must match its Campaign."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "delivery_attempt_id",
                    "mandate_id",
                    "campaign_id",
                    "journey_id",
                    "logical_operation_id",
                    "amount",
                    "currency",
                    "reserved_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class FrequencyReservation(JourneyModeBoundModel):
    delivery_attempt = models.OneToOneField(
        DeliveryAttempt,
        on_delete=models.PROTECT,
        related_name="frequency_reservation",
    )
    campaign = models.ForeignKey(
        "experiments.AutopilotCampaign",
        on_delete=models.PROTECT,
        related_name="frequency_reservations",
    )
    journey = models.ForeignKey(
        ProspectJourney,
        on_delete=models.PROTECT,
        related_name="frequency_reservations",
    )
    logical_operation_id = models.UUIDField()
    normalized_account_key = models.CharField(max_length=512)
    channel_scope = models.CharField(max_length=64)
    contact_kind = models.CharField(max_length=16, choices=ContactKind)
    bucket_date = models.DateField()
    status = models.CharField(
        max_length=16,
        choices=ReservationStatus,
        default=ReservationStatus.RESERVED,
    )
    reserved_at = models.DateTimeField()
    committed_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "logical_operation_id"],
                name="journey_frequency_operation_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "execution_mode",
                    "scenario",
                    "normalized_account_key",
                ],
                condition=Q(simulation=True, contact_kind=ContactKind.INITIAL),
                name="jrny_sim_initial_contact_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "execution_mode", "normalized_account_key"],
                condition=Q(simulation=False, contact_kind=ContactKind.INITIAL),
                name="jrny_live_initial_contact_uniq",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "delivery_attempt": self.delivery_attempt,
            "campaign": self.campaign,
            "journey": self.journey,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        if self.campaign_id != self.journey.campaign_id:
            errors["campaign"] = "Reservation campaign must match its Journey."
        if self.delivery_attempt.journey_id != self.journey_id:
            errors["delivery_attempt"] = "Reservation attempt must belong to its Journey."
        if self.delivery_attempt.logical_operation_id != self.logical_operation_id:
            errors["logical_operation_id"] = (
                "Reservation logical operation must match its DeliveryAttempt."
            )
        if self.normalized_account_key != self.journey.normalized_account_key:
            errors["normalized_account_key"] = "Reservation account must match its Journey."
        expected_contact_kind = (
            ContactKind.FOLLOWUP
            if self.delivery_attempt.message_version.message_type.startswith("FOLLOWUP")
            else ContactKind.INITIAL
        )
        if self.contact_kind != expected_contact_kind:
            errors["contact_kind"] = "Reservation contact kind must match its Message."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "delivery_attempt_id",
                    "campaign_id",
                    "journey_id",
                    "logical_operation_id",
                    "normalized_account_key",
                    "channel_scope",
                    "contact_kind",
                    "bucket_date",
                    "reserved_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class CampaignAuthorizationStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    SUPERSEDED = "SUPERSEDED", "Superseded by a newer authorization"
    REVOKED = "REVOKED", "Revoked by the operator"
    EXPIRED = "EXPIRED", "Expired"


class CampaignDeliveryAuthorization(TimeStampedUUIDModel):
    """One client-side, campaign-level authorization to deliver the Campaign.

    The client authorizes a Campaign once, in-product.  This row freezes the
    selection rules and limits at that moment into an immutable
    ``authorization_document`` (products, regions, account types, channel,
    target count, budget, daily delivery limit, approved claims), so later
    configuration drift cannot silently widen a delivery.  A new
    authorization supersedes the previous one (versioned per campaign).

    The send linearization point re-verifies that an ACTIVE authorization
    exists and that the current Campaign/Mandate still matches its frozen
    snapshot before any DeliveryAttempt may move PREPARED → SUBMITTED.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(max_length=16, choices=ExecutionMode)
    simulation = models.BooleanField(default=False)
    scenario = models.ForeignKey(
        "portfolio.SimulationScenario",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
        null=True,
        blank=True,
    )
    campaign = models.ForeignKey(
        "experiments.AutopilotCampaign",
        on_delete=models.PROTECT,
        related_name="delivery_authorizations",
    )
    version = models.PositiveBigIntegerField(default=1)
    authorizer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="granted_campaign_delivery_authorizations",
        null=True,
        blank=True,
    )
    authorized_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=CampaignAuthorizationStatus,
        default=CampaignAuthorizationStatus.ACTIVE,
    )
    authorization_document = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    superseded_by = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="superseded_authorizations",
        null=True,
        blank=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode__in=ExecutionMode.values),
                name="journeys_campaignauth_mode_valid",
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
                name="journeys_campaignauth_sim_valid",
            ),
            models.UniqueConstraint(
                fields=["organization", "campaign", "version"],
                name="journeys_campaignauth_version_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "campaign"],
                condition=Q(status=CampaignAuthorizationStatus.ACTIVE),
                name="journeys_campaignauth_one_active",
            ),
        ]
        ordering = ["-version"]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.simulation != bool(self.scenario_id):
            errors["scenario"] = "simulation flag and scenario must agree."
        if self.campaign_id and (
            self.organization_id != self.campaign.organization_id
            or self.execution_mode != self.campaign.execution_mode
            or self.simulation != self.campaign.simulation
            or self.scenario_id != self.campaign.scenario_id
        ):
            errors["campaign"] = "Authorization scope must match its Campaign."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "campaign_id",
                    "version",
                    "authorized_at",
                    "authorization_document",
                    "content_hash",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)
