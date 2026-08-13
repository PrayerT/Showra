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


class CanonicalSupplementStatus(models.TextChoices):
    READY = "READY", "Ready"
    REVIEW = "REVIEW", "Review"
    BLOCKED = "BLOCKED", "Blocked"


class ControlledPrivatePageDisableStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    SUCCEEDED = "SUCCEEDED", "Succeeded"


class ControlledPrivatePageAdmissionClass(models.TextChoices):
    RESEARCH_REVIEW = "RESEARCH_REVIEW", "Research review"
    EVIDENCE_REVIEW = "EVIDENCE_REVIEW", "Evidence review"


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


class CanonicalAccountQualificationSupplement(JourneyModeBoundModel):
    """Immutable deterministic facts that the eight-predicate ledger lacks.

    ``ShadowQualificationDecision`` proves the canonical source-verification
    predicates.  It deliberately does not classify the account-specific
    application fit, canonical account type, or exclusion result consumed by
    the standard Journey evaluator.  This row freezes that separate decision
    against one exact Study/Product/Hypothesis lineage.  Campaign admission is
    deliberately downstream: a page-only preparation case may consume this
    ledger without inventing a send-capable Campaign.  A newer canonical
    decision produces a new row; an existing row is never edited in place.
    """

    qualification_decision = models.ForeignKey(
        "market_research.ShadowQualificationDecision",
        on_delete=models.PROTECT,
        related_name="account_qualification_supplements",
    )
    study = models.ForeignKey(
        "market_research.LiveShadowStudy",
        on_delete=models.PROTECT,
        related_name="account_qualification_supplements",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="canonical_account_qualification_supplements",
    )
    product_promotion_assessment = models.ForeignKey(
        "portfolio.ProductPromotionAssessment",
        on_delete=models.PROTECT,
        related_name="canonical_account_qualification_supplements",
    )
    product_market_hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="canonical_account_qualification_supplements",
    )
    supplement_version = models.PositiveBigIntegerField(default=1)
    product_family = models.CharField(max_length=64)
    account_business_role = models.CharField(max_length=64)
    procurement_relationship = models.CharField(max_length=64)
    application_technical_fit = models.CharField(max_length=64)
    account_type = models.CharField(max_length=64)
    exclusion_classification = models.CharField(max_length=64)
    evidence_snapshot_ids = models.JSONField(default=list)
    source_bindings = models.JSONField(default=dict)
    source_bindings_hash = models.CharField(max_length=71, validators=[sha256_validator])
    status = models.CharField(max_length=16, choices=CanonicalSupplementStatus)
    reason_codes = models.JSONField(default=list, blank=True)
    rule_version = models.CharField(max_length=64)
    evaluated_at = models.DateTimeField()
    valid_until = models.DateTimeField()
    supplement_document = models.JSONField(default=dict)
    supplement_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "qualification_decision",
                    "study",
                    "rule_version",
                    "supplement_version",
                ],
                name="journey_canonical_supplement_ver_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "qualification_decision",
                    "study",
                    "rule_version",
                    "source_bindings_hash",
                ],
                name="journey_canonical_supplement_input_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    execution_mode=ExecutionMode.LIVE,
                    simulation=False,
                    scenario__isnull=True,
                ),
                name="journey_canonical_supplement_live",
            ),
            models.CheckConstraint(
                condition=Q(supplement_version__gte=1),
                name="journey_canonical_supplement_ver_pos",
            ),
            models.CheckConstraint(
                condition=Q(valid_until__gt=models.F("evaluated_at")),
                name="journey_canonical_supplement_expiry",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "valid_until"],
                name="journey_canon_supp_status_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "study": self.study,
            "product_snapshot": self.product_snapshot,
            "product_promotion_assessment": self.product_promotion_assessment,
            "product_market_hypothesis": self.product_market_hypothesis,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        decision = self.qualification_decision
        if (
            decision.organization_id != self.organization_id
            or decision.execution_mode != self.execution_mode
            or decision.simulation != self.simulation
        ):
            errors["qualification_decision"] = (
                "Qualification decision must share the supplement organization and mode."
            )
        study = self.study
        if (
            decision.search_run.study_id != study.id
            or self.product_market_hypothesis.product_promotion_assessment_id
            != self.product_promotion_assessment_id
            or self.product_market_hypothesis.product_snapshot_id != self.product_snapshot_id
            or study.product_snapshot_id != self.product_snapshot_id
            or study.product_promotion_assessment_id != self.product_promotion_assessment_id
            or study.product_market_hypothesis_id != self.product_market_hypothesis_id
        ):
            errors["study"] = "Supplement must preserve one exact decision/Study product lineage."
        if self.valid_until <= self.evaluated_at:
            errors["valid_until"] = "Supplement expiry must be after evaluation."
        evidence_ids = self.evidence_snapshot_ids
        if (
            not isinstance(evidence_ids, list)
            or any(not isinstance(value, str) or not value for value in evidence_ids)
            or evidence_ids != sorted(set(evidence_ids))
        ):
            errors["evidence_snapshot_ids"] = (
                "Supplement evidence IDs must be a sorted unique list."
            )
        if (
            not isinstance(self.reason_codes, list)
            or any(not isinstance(value, str) or not value for value in self.reason_codes)
            or self.reason_codes != sorted(set(self.reason_codes))
        ):
            errors["reason_codes"] = "Supplement reason codes must be sorted and unique."
        source_bindings = self.source_bindings
        expected_fact_values = {
            "ACCOUNT_BUSINESS_ROLE": self.account_business_role,
            "ACCOUNT_TYPE": self.account_type,
            "APPLICATION_TECHNICAL_FIT": self.application_technical_fit,
            "EXCLUSION": self.exclusion_classification,
            "PROCUREMENT_RELATIONSHIP": self.procurement_relationship,
            "PRODUCT_FAMILY": self.product_family,
        }
        fact_states: dict[str, str] = {}
        if not isinstance(source_bindings, dict):
            errors["source_bindings"] = "Supplement source bindings must be a JSON object."
        else:
            facts = source_bindings.get("facts")
            bindings_schema = source_bindings.get("schema_version")
            if (
                bindings_schema
                not in {
                    "showra.growth.canonical-account-supplement-source-bindings.v1",
                    "showra.growth.canonical-account-supplement-source-bindings.v2",
                }
                or source_bindings.get("qualification_decision_id")
                != str(self.qualification_decision_id)
                or source_bindings.get("qualification_decision_hash") != decision.decision_hash
                or source_bindings.get("live_shadow_study_id") != str(self.study_id)
                or source_bindings.get("live_shadow_study_scope_hash") != study.research_scope_hash
                or source_bindings.get("legal_entity_id") != str(decision.legal_entity_id)
                or source_bindings.get("legal_entity_identity_hash")
                != decision.legal_entity.identity_hash
                or source_bindings.get("product_snapshot_id") != str(self.product_snapshot_id)
                or source_bindings.get("product_snapshot_hash")
                != self.product_snapshot.content_hash
                or source_bindings.get("product_promotion_assessment_id")
                != str(self.product_promotion_assessment_id)
                or source_bindings.get("product_promotion_assessment_hash")
                != self.product_promotion_assessment.content_hash
                or source_bindings.get("product_market_hypothesis_id")
                != str(self.product_market_hypothesis_id)
                or source_bindings.get("product_market_hypothesis_hash")
                != self.product_market_hypothesis.content_hash
                or not isinstance(facts, dict)
                or set(facts) != set(expected_fact_values)
            ):
                errors["source_bindings"] = (
                    "Supplement source bindings must contain the exact canonical fact set."
                )
            else:
                bound_evidence_ids: set[str] = set()
                has_related_evidence = False
                for fact_code, expected_value in expected_fact_values.items():
                    fact = facts.get(fact_code)
                    if not isinstance(fact, dict):
                        errors["source_bindings"] = "Every canonical fact requires one binding."
                        continue
                    state = fact.get("state")
                    evidence = fact.get("evidence")
                    related_evidence = fact.get("related_evidence", [])
                    source_kind = fact.get("source_kind")
                    product_truth = fact.get("product_truth")
                    if (
                        frozenset(fact)
                        not in {
                            frozenset(
                                {
                                    "evidence",
                                    "product_truth",
                                    "source_kind",
                                    "state",
                                    "value",
                                }
                            ),
                            frozenset(
                                {
                                    "evidence",
                                    "product_truth",
                                    "related_evidence",
                                    "source_kind",
                                    "state",
                                    "value",
                                }
                            ),
                        }
                        or ("related_evidence" in fact) != bool(related_evidence)
                        or fact.get("value") != expected_value
                        or state
                        not in {
                            "VERIFIED_FACT",
                            "SUPPORTED_INFERENCE",
                            "UNKNOWN",
                        }
                        or not isinstance(evidence, list)
                        or evidence
                        != sorted(
                            evidence,
                            key=lambda value: (
                                value.get("snapshot_id", "") if isinstance(value, dict) else ""
                            ),
                        )
                        or any(
                            not isinstance(item, dict)
                            or set(item) != {"snapshot_hash", "snapshot_id"}
                            or not isinstance(item.get("snapshot_id"), str)
                            or not item["snapshot_id"]
                            or not isinstance(item.get("snapshot_hash"), str)
                            for item in evidence
                        )
                        or len(evidence)
                        != len(
                            {
                                item["snapshot_id"]
                                for item in evidence
                                if isinstance(item, dict) and "snapshot_id" in item
                            }
                        )
                        or not isinstance(related_evidence, list)
                        or related_evidence
                        != sorted(
                            related_evidence,
                            key=lambda value: (
                                value.get("link_id", "") if isinstance(value, dict) else ""
                            ),
                        )
                        or any(
                            not isinstance(item, dict)
                            or set(item)
                            != {
                                "application_hash",
                                "evidence_snapshot",
                                "link_id",
                                "predicate",
                                "related_target_discovery_attempt_id",
                                "related_target_discovery_authority_hash",
                                "related_target_discovery_lineage_hash",
                                "related_target_discovery_result_hash",
                                "target_discovery_receipt_lineage_kind",
                            }
                            or not isinstance(item.get("link_id"), str)
                            or not item["link_id"]
                            or not isinstance(item.get("application_hash"), str)
                            or item.get("target_discovery_receipt_lineage_kind")
                            != "RELATED_TARGET_DISCOVERY"
                            or not isinstance(item.get("evidence_snapshot"), dict)
                            or set(item["evidence_snapshot"]) != {"snapshot_hash", "snapshot_id"}
                            or not isinstance(
                                item["evidence_snapshot"].get("snapshot_id"),
                                str,
                            )
                            or not item["evidence_snapshot"]["snapshot_id"]
                            or not isinstance(
                                item["evidence_snapshot"].get("snapshot_hash"),
                                str,
                            )
                            for item in related_evidence
                        )
                        or len(related_evidence)
                        != len(
                            {
                                item["link_id"]
                                for item in related_evidence
                                if isinstance(item, dict) and "link_id" in item
                            }
                        )
                        or (state == "UNKNOWN") != (expected_value == "UNKNOWN")
                    ):
                        errors["source_bindings"] = (
                            "Canonical fact values, states, and evidence bindings are inconsistent."
                        )
                        continue
                    if state == "UNKNOWN":
                        valid_source_shape = (
                            source_kind == "NONE"
                            and not evidence
                            and not related_evidence
                            and product_truth is None
                        )
                    elif fact_code == "PRODUCT_FAMILY":
                        expected_product_truth = {
                            "approved_claim_refs": sorted(
                                {
                                    item["claim_id"]
                                    for item in self.product_snapshot.approved_claims
                                    if isinstance(item, dict)
                                    and item.get("approval_scope") == "OUTBOUND"
                                    and isinstance(item.get("claim_id"), str)
                                    and item["claim_id"]
                                }
                            ),
                            "assessment_evidence": sorted(
                                self.product_promotion_assessment.evidence_refs,
                                key=lambda item: (
                                    item.get("evidence_id", "") if isinstance(item, dict) else ""
                                ),
                            ),
                            "catalog_evidence": sorted(
                                self.product_snapshot.evidence_refs,
                                key=lambda item: (
                                    item.get("evidence_id", "") if isinstance(item, dict) else ""
                                ),
                            ),
                            "product_promotion_assessment_hash": (
                                self.product_promotion_assessment.content_hash
                            ),
                            "product_promotion_assessment_id": str(
                                self.product_promotion_assessment_id
                            ),
                            "product_snapshot_hash": self.product_snapshot.content_hash,
                            "product_snapshot_id": str(self.product_snapshot_id),
                        }
                        valid_source_shape = (
                            source_kind == "PRODUCT_TRUTH"
                            and not evidence
                            and not related_evidence
                            and product_truth == expected_product_truth
                            and bool(expected_product_truth["approved_claim_refs"])
                            and bool(expected_product_truth["catalog_evidence"])
                            and bool(expected_product_truth["assessment_evidence"])
                        )
                    else:
                        valid_source_shape = (
                            source_kind == "ACCOUNT_EVIDENCE"
                            and bool(evidence) != bool(related_evidence)
                            and product_truth is None
                        )
                    if not valid_source_shape:
                        errors["source_bindings"] = (
                            "Canonical facts must use their exact authoritative source kind."
                        )
                        continue
                    fact_states[fact_code] = state
                    bound_evidence_ids.update(item["snapshot_id"] for item in evidence)
                    has_related_evidence = has_related_evidence or bool(related_evidence)
                    bound_evidence_ids.update(
                        item["evidence_snapshot"]["snapshot_id"] for item in related_evidence
                    )
                if (
                    bindings_schema
                    == "showra.growth.canonical-account-supplement-source-bindings.v1"
                    and has_related_evidence
                ) or (
                    bindings_schema
                    == "showra.growth.canonical-account-supplement-source-bindings.v2"
                    and not has_related_evidence
                ):
                    errors["source_bindings"] = (
                        "Supplement source-binding version does not match its evidence ledger."
                    )
                if sorted(bound_evidence_ids) != self.evidence_snapshot_ids:
                    errors["evidence_snapshot_ids"] = (
                        "Supplement evidence IDs must equal the canonical fact bindings."
                    )
            if canonical_sha256(source_bindings) != self.source_bindings_hash:
                errors["source_bindings_hash"] = "Supplement source binding hash mismatch."
        predicate_outcomes = decision.predicate_outcomes
        direct_review_shape = (
            decision.qualification_level == "VERIFIED_DIRECT_ACCOUNT"
            and decision.recommendation == "REVIEW"
            and decision.buyer_signal_id is None
            and all(
                predicate_outcomes.get(code) == "PASS"
                for code in (
                    "LEGAL_ENTITY_STATUS",
                    "REGISTRATION_IDENTITY",
                    "OFFICIAL_DOMAIN_OWNERSHIP",
                    "DIRECT_ACCOUNT_ROLE",
                    "ONE_HOP_DOWNSTREAM",
                    "MAKE_OR_BUY",
                )
            )
            and all(
                predicate_outcomes.get(code) == "UNKNOWN"
                for code in ("ACTIVE_BUYER_SIGNAL", "SIGNAL_FRESHNESS")
            )
        )
        if direct_review_shape and isinstance(source_bindings, dict):
            identity_bundle = source_bindings.get("identity_evidence_bundle")
            issuer_profile = (
                identity_bundle.get("issuer_profile") if isinstance(identity_bundle, dict) else None
            )
            registry_exact = (
                identity_bundle.get("registry_exact") if isinstance(identity_bundle, dict) else None
            )
            try:
                from .canonical_account_supplements import (
                    build_canonical_research_review_source_bindings,
                )

                if not isinstance(issuer_profile, dict) or not isinstance(
                    registry_exact,
                    dict,
                ):
                    raise ValueError("exact identity bindings are absent")
                deterministic = build_canonical_research_review_source_bindings(
                    organization_id=self.organization_id,
                    decision_id=self.qualification_decision_id,
                    registry_attempt_id=registry_exact.get("registry_attempt_id"),
                    issuer_profile_attempt_id=issuer_profile.get("profile_attempt_id"),
                    issuer_profile_candidate_observation_id=issuer_profile.get(
                        "candidate_observation_id"
                    ),
                )
            except Exception:
                errors["source_bindings"] = (
                    "Direct-account research facts cannot be rebuilt from canonical rows."
                )
            else:
                if source_bindings.get("facts") != deterministic.model_dump(mode="json").get(
                    "facts"
                ):
                    errors["source_bindings"] = (
                        "Direct-account research facts must equal the server-built partial set."
                    )
        ready_shape = (
            self.product_family != "UNKNOWN"
            and self.account_business_role == "MANUFACTURER"
            and self.procurement_relationship == "VERIFIED_EXTERNAL_BUYER"
            and self.application_technical_fit == "VERIFIED_COMPATIBLE"
            and self.account_type != "UNKNOWN"
            and self.exclusion_classification == "CLEAR"
            and fact_states
            and set(fact_states.values()) == {"VERIFIED_FACT"}
            and self.account_type
            in {
                "INDUSTRIAL_IRON_POWDER": {"POWDER_METALLURGY_COMPONENT_MAKER"},
                "SINTERED_GEAR": {"POWER_TOOL_OEM"},
                "SINTERED_PUMP_ROTOR": {"HYDRAULIC_EQUIPMENT_OEM"},
                "SINTERED_BEARING_BUSHING": {"INDUSTRIAL_EQUIPMENT_OEM"},
            }.get(self.product_family, set())
        )
        blocked_shape = (
            (
                self.application_technical_fit == "INCOMPATIBLE"
                and fact_states.get("APPLICATION_TECHNICAL_FIT") == "VERIFIED_FACT"
            )
            or (
                self.exclusion_classification in {"COMPETITOR", "BLOCKLISTED"}
                and fact_states.get("EXCLUSION") == "VERIFIED_FACT"
            )
            or "CANONICAL_ACCOUNT_BLOCKED_BY_CURRENT_POLICY" in self.reason_codes
        )
        expected_status = (
            CanonicalSupplementStatus.BLOCKED
            if blocked_shape
            else CanonicalSupplementStatus.READY
            if ready_shape
            else CanonicalSupplementStatus.REVIEW
        )
        if self.status != expected_status:
            errors["status"] = "Supplement status must be derived from its classifications."
        if (self.status == CanonicalSupplementStatus.READY) != (not self.reason_codes):
            errors["reason_codes"] = "Only READY supplements have no reason codes."
        expected_document = {
            "account_business_role": self.account_business_role,
            "account_type": self.account_type,
            "application_technical_fit": self.application_technical_fit,
            "evidence_snapshot_ids": self.evidence_snapshot_ids,
            "evaluated_at": self.evaluated_at.isoformat(),
            "exclusion_classification": self.exclusion_classification,
            "product_family": self.product_family,
            "product_market_hypothesis_hash": self.product_market_hypothesis.content_hash,
            "product_market_hypothesis_id": str(self.product_market_hypothesis_id),
            "product_promotion_assessment_hash": self.product_promotion_assessment.content_hash,
            "product_promotion_assessment_id": str(self.product_promotion_assessment_id),
            "product_snapshot_hash": self.product_snapshot.content_hash,
            "product_snapshot_id": str(self.product_snapshot_id),
            "procurement_relationship": self.procurement_relationship,
            "qualification_decision_hash": decision.decision_hash,
            "qualification_decision_id": str(self.qualification_decision_id),
            "reason_codes": self.reason_codes,
            "rule_version": self.rule_version,
            "schema_version": "showra.growth.canonical-account-supplement.v1",
            "source_bindings_hash": self.source_bindings_hash,
            "status": self.status,
            "study_id": str(self.study_id),
            "study_scope_hash": self.study.research_scope_hash,
            "supplement_version": self.supplement_version,
            "valid_until": self.valid_until.isoformat(),
        }
        if self.supplement_document != expected_document:
            errors["supplement_document"] = "Supplement canonical document mismatch."
        if canonical_sha256(expected_document) != self.supplement_hash:
            errors["supplement_hash"] = "Supplement hash does not match its document."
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
            raise ValidationError("CanonicalAccountQualificationSupplement is immutable.")
        self.full_clean()
        return models.Model.save(self, *args, **kwargs)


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


class ControlledPrivatePageCase(JourneyModeBoundModel):
    """Immutable review-only page subject outside the outbound Journey graph."""

    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    mandate_version = models.PositiveBigIntegerField()
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    activation_epoch = models.PositiveBigIntegerField()
    binding_generation = models.PositiveBigIntegerField()
    study = models.ForeignKey(
        "market_research.LiveShadowStudy",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    qualification_supplement = models.ForeignKey(
        CanonicalAccountQualificationSupplement,
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    portfolio_snapshot = models.ForeignKey(
        "portfolio.PortfolioSnapshot",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    product_promotion_assessment = models.ForeignKey(
        "portfolio.ProductPromotionAssessment",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    product_market_hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    legal_entity = models.ForeignKey(
        "market_research.LegalEntityIdentity",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_cases",
    )
    case_version = models.PositiveBigIntegerField(default=1)
    admission_class = models.CharField(
        max_length=24,
        choices=ControlledPrivatePageAdmissionClass,
    )
    authority_ref = models.CharField(max_length=96)
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    qualification_projection_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    internal_budget_allocation_micros = models.PositiveBigIntegerField()
    approved_claim_refs = models.JSONField(default=list)
    normalized_account_key = models.CharField(max_length=512)
    recipient_name = models.CharField(max_length=255)
    recipient_label = models.CharField(max_length=255, blank=True)
    account_region = models.CharField(max_length=120)
    account_type = models.CharField(max_length=120)
    case_document = models.JSONField(default=dict)
    case_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    expires_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(
                    execution_mode=ExecutionMode.LIVE,
                    simulation=False,
                    scenario__isnull=True,
                ),
                name="journey_private_page_case_live",
            ),
            models.CheckConstraint(
                condition=(
                    Q(case_version__gte=1)
                    & Q(mandate_version__gte=1)
                    & Q(activation_epoch__gte=1)
                    & Q(binding_generation__gte=1)
                    & Q(internal_budget_allocation_micros__gte=10_000)
                ),
                name="journey_private_page_case_limits",
            ),
            models.CheckConstraint(
                condition=Q(recipient_label=""),
                name="jrn_privpg_case_no_label",
            ),
            models.UniqueConstraint(
                fields=["qualification_supplement", "case_version"],
                name="journey_private_page_case_version_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "case_content_hash"],
                name="journey_private_page_case_hash_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "mandate", "created_at"],
                name="jrn_privpg_case_scope_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field, related in {
            "study": self.study,
            "qualification_supplement": self.qualification_supplement,
            "portfolio_snapshot": self.portfolio_snapshot,
            "product_snapshot": self.product_snapshot,
            "product_promotion_assessment": self.product_promotion_assessment,
            "product_market_hypothesis": self.product_market_hypothesis,
            "legal_entity": self.legal_entity,
            "runtime_binding": self.runtime_binding,
        }.items():
            errors.update(_related_scope_errors(self, field, related))
        study = self.study
        supplement = self.qualification_supplement
        hypothesis = self.product_market_hypothesis
        if (
            self.mandate.organization_id != self.organization_id
            or self.mandate.execution_mode != self.execution_mode
            or self.mandate.version != self.mandate_version
            or study.mandate_id != self.mandate_id
            or study.mandate_version != self.mandate_version
            or study.runtime_binding_id != self.runtime_binding_id
            or study.runtime_activation_epoch != self.activation_epoch
            or study.runtime_generation != self.binding_generation
            or supplement.study_id != study.id
            or supplement.qualification_decision.legal_entity_id != self.legal_entity_id
            or supplement.product_snapshot_id != self.product_snapshot_id
            or supplement.product_promotion_assessment_id != self.product_promotion_assessment_id
            or supplement.product_market_hypothesis_id != self.product_market_hypothesis_id
            or study.portfolio_snapshot_id != self.portfolio_snapshot_id
            or study.product_snapshot_id != self.product_snapshot_id
            or study.product_promotion_assessment_id != self.product_promotion_assessment_id
            or study.product_market_hypothesis_id != self.product_market_hypothesis_id
        ):
            errors["study"] = "Private page case must preserve the exact Study-bound lineage."
        try:
            from growth_runtime.live_research_official_document_authority import (
                assert_controlled_private_page_mandate_limits_v1,
                resolve_controlled_private_page_authority_v1,
            )

            authority = resolve_controlled_private_page_authority_v1(self.mandate.portfolio_scope)
            if authority is None:
                raise ValueError("private-page authority is absent")
            assert_controlled_private_page_mandate_limits_v1(
                authority,
                allowed_regions=self.mandate.allowed_regions,
                allowed_account_types=self.mandate.allowed_account_types,
                allowed_channels=self.mandate.allowed_channels,
                daily_delivery_limit=self.mandate.daily_delivery_limit,
                total_budget=self.mandate.total_budget,
                max_followups=self.mandate.max_followups,
                allowed_claim_policy=self.mandate.allowed_claim_policy,
                allow_auto_create_experiment=self.mandate.allow_auto_create_experiment,
                allow_auto_promote=self.mandate.allow_auto_promote,
                max_active_experiments=self.mandate.max_active_experiments,
                max_active_programs=self.mandate.max_active_programs,
                experiment_budget_cap=self.mandate.experiment_budget_cap,
                program_budget_cap=self.mandate.program_budget_cap,
            )
        except (AttributeError, TypeError, ValueError):
            errors["mandate"] = "Private page case requires an exact zero-send page authority."
        else:
            account_type_scope_is_safe = (
                self.account_type in authority.allowed_account_types
                if self.admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW
                else self.account_type == "UNKNOWN"
            )
            if (
                self.authority_ref != authority.authority_ref
                or self.authority_hash != authority.content_hash
                or self.account_region != hypothesis.geographic_region
                or self.account_region not in authority.allowed_regions
                or self.account_type != supplement.account_type
                or not account_type_scope_is_safe
                or self.internal_budget_allocation_micros != 10_000
                or self.internal_budget_allocation_micros > authority.internal_budget_limit_micros
            ):
                errors["authority_hash"] = (
                    "Case region, account type, quota, and authority hash must stay frozen."
                )
        catalog_product_id = str(self.product_snapshot.catalog_product_id)
        allowed_products = self.mandate.allowed_product_ids
        if (
            (allowed_products is not None and catalog_product_id not in allowed_products)
            or catalog_product_id in self.mandate.excluded_product_ids
            or self.account_region in self.mandate.blocked_regions
            or hypothesis.downstream_industry in self.mandate.blocked_industries
        ):
            errors["product_snapshot"] = "Case product or target market is outside the Mandate."
        if (
            study.budget_limit_micros != 0
            or study.reserved_cost_micros != 0
            or study.charged_cost_micros != 0
        ):
            errors["study"] = "Research Study budget cannot authorize page materialization."
        if self.expires_at > supplement.valid_until or self.expires_at > study.expires_at:
            errors["expires_at"] = "Case expiry must fit the Study and supplement windows."
        if (
            not isinstance(self.approved_claim_refs, list)
            or not self.approved_claim_refs
            or self.approved_claim_refs != sorted(set(self.approved_claim_refs))
            or any(
                not isinstance(value, str) or not value or value != value.strip()
                for value in self.approved_claim_refs
            )
        ):
            errors["approved_claim_refs"] = "Approved Claim refs must be sorted and unique."
        if (
            not isinstance(self.case_document, dict)
            or canonical_sha256(self.case_document) != self.case_content_hash
        ):
            errors["case_content_hash"] = "Case hash must match its frozen document."
        elif (
            self.case_document.get("schema_version")
            != "showra.growth.controlled-private-page-case.v1"
            or self.case_document.get("case_version") != self.case_version
            or self.case_document.get("authority_ref") != self.authority_ref
            or self.case_document.get("authority_hash") != self.authority_hash
            or self.case_document.get("qualification_projection_hash")
            != self.qualification_projection_hash
            or self.case_document.get("account_region") != self.account_region
            or self.case_document.get("account_type") != self.account_type
            or self.case_document.get("admission_class") != self.admission_class
            or self.case_document.get("unknown_gate_codes")
            != (
                ["APPLICATION_TECHNICAL_FIT"]
                if self.admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW
                else ["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"]
            )
            or self.case_document.get("delivery_authorization") != "NONE"
            or self.case_document.get("buyer_label_authorization") != "NONE"
            or self.case_document.get("customer_side_effects") is not False
            or self.case_document.get("active_buyer_signal_required") is not False
        ):
            errors["case_document"] = "Case document crossed its private-page authority."
        facts = (
            supplement.source_bindings.get("facts")
            if isinstance(supplement.source_bindings, dict)
            else None
        )
        if self.admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW:
            expected_verified = {
                "ACCOUNT_BUSINESS_ROLE",
                "ACCOUNT_TYPE",
                "EXCLUSION",
                "PROCUREMENT_RELATIONSHIP",
                "PRODUCT_FAMILY",
            }
            if (
                supplement.status != CanonicalSupplementStatus.REVIEW
                or supplement.application_technical_fit != "UNKNOWN"
                or not isinstance(facts, dict)
                or not isinstance(facts.get("APPLICATION_TECHNICAL_FIT"), dict)
                or facts["APPLICATION_TECHNICAL_FIT"].get("state") != "UNKNOWN"
                or facts["APPLICATION_TECHNICAL_FIT"].get("value") != "UNKNOWN"
                or any(
                    not isinstance(facts.get(code), dict)
                    or facts[code].get("state") != "VERIFIED_FACT"
                    for code in expected_verified
                )
            ):
                errors["admission_class"] = (
                    "Research-review cases permit only an UNKNOWN application-fit gate."
                )
            else:
                try:
                    from .canonical_account_supplements import (
                        project_canonical_supplement_research_review,
                    )

                    review = project_canonical_supplement_research_review(supplement)
                except Exception:
                    errors["qualification_projection_hash"] = (
                        "Research-review projection is no longer safe."
                    )
                else:
                    if (
                        self.qualification_projection_hash != review.projection_hash
                        or self.account_region != review.account_region
                        or self.account_type != review.account_type
                        or self.approved_claim_refs != list(review.approved_claim_refs)
                    ):
                        errors["qualification_projection_hash"] = (
                            "Case must preserve the exact research-review projection."
                        )
        elif self.admission_class == ControlledPrivatePageAdmissionClass.EVIDENCE_REVIEW:
            expected_verified = {
                "ACCOUNT_BUSINESS_ROLE",
                "PROCUREMENT_RELATIONSHIP",
                "PRODUCT_FAMILY",
            }
            expected_unknown = {
                "ACCOUNT_TYPE",
                "APPLICATION_TECHNICAL_FIT",
                "EXCLUSION",
            }
            if (
                supplement.status != CanonicalSupplementStatus.REVIEW
                or supplement.account_type != "UNKNOWN"
                or supplement.application_technical_fit != "UNKNOWN"
                or supplement.exclusion_classification != "UNKNOWN"
                or not isinstance(facts, dict)
                or any(
                    not isinstance(facts.get(code), dict)
                    or facts[code].get("state") != "VERIFIED_FACT"
                    for code in expected_verified
                )
                or any(
                    not isinstance(facts.get(code), dict)
                    or facts[code].get("state") != "UNKNOWN"
                    or facts[code].get("value") != "UNKNOWN"
                    for code in expected_unknown
                )
            ):
                errors["admission_class"] = (
                    "Evidence-review cases require the exact three-verified/"
                    "three-unknown projection."
                )
            else:
                try:
                    from .canonical_account_supplements import (
                        project_canonical_supplement_evidence_review,
                    )

                    review = project_canonical_supplement_evidence_review(supplement)
                except Exception:
                    errors["qualification_projection_hash"] = (
                        "Evidence-review projection is no longer safe."
                    )
                else:
                    if (
                        self.qualification_projection_hash != review.projection_hash
                        or self.account_region != review.account_region
                        or self.account_type != review.account_type
                        or self.approved_claim_refs != list(review.approved_claim_refs)
                    ):
                        errors["qualification_projection_hash"] = (
                            "Case must preserve the exact evidence-review projection."
                        )
        else:
            errors["admission_class"] = "Private page admission class is invalid."
        for field_name in (
            "authority_ref",
            "admission_class",
            "normalized_account_key",
            "recipient_name",
            "account_region",
            "account_type",
        ):
            value = getattr(self, field_name)
            if not value or value != value.strip():
                errors[field_name] = "Private page case text must be canonical and non-empty."
        if self.recipient_label != "":
            errors["recipient_label"] = (
                "Controlled private page cases cannot carry a buyer or recipient label."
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
        if not self._state.adding:
            raise ValidationError("ControlledPrivatePageCase is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ControlledPrivatePagePreviewVersion(JourneyModeBoundModel):
    """Catalog-controlled preview version for a private page case only."""

    page_case = models.ForeignKey(
        ControlledPrivatePageCase,
        on_delete=models.PROTECT,
        related_name="preview_versions",
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="controlled_private_page_preview_versions",
    )
    version = models.PositiveBigIntegerField(default=1)
    subject_type = models.CharField(
        max_length=48,
        default="CONTROLLED_PRIVATE_PAGE_CASE",
        editable=False,
    )
    subject_version = models.PositiveBigIntegerField()
    subject_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    content_plan_artifact_ref = models.CharField(max_length=160)
    content_plan_artifact_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    content_plan_application_ref = models.CharField(max_length=160)
    content_plan_application_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    provider_binding_version = models.CharField(max_length=128)
    provider_page_version_ref = models.CharField(max_length=512)
    template_version = models.CharField(max_length=128)
    approved_claim_refs = models.JSONField(default=list)
    content_ref = models.CharField(max_length=1024)
    content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    public_access = models.BooleanField(default=False, editable=False)
    delivery_authorization = models.CharField(max_length=16, default="NONE", editable=False)
    buyer_label_authorization = models.CharField(max_length=16, default="NONE", editable=False)
    customer_side_effects = models.BooleanField(default=False, editable=False)
    token_digest = models.CharField(max_length=128)
    status = models.CharField(max_length=16, choices=PageStatus, default=PageStatus.GENERATED)
    ready_at = models.DateTimeField(null=True, blank=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(
                    execution_mode=ExecutionMode.LIVE,
                    simulation=False,
                    scenario__isnull=True,
                    public_access=False,
                    delivery_authorization="NONE",
                    buyer_label_authorization="NONE",
                    customer_side_effects=False,
                ),
                name="journey_private_preview_zero_effect",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1) & Q(subject_version__gte=1),
                name="journey_private_preview_versions",
            ),
            models.UniqueConstraint(
                fields=["page_case", "version"],
                name="journey_private_preview_version_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "provider_page_version_ref"],
                name="journey_private_preview_provider_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "expires_at"],
                name="jrn_privpg_prev_status_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "page_case", self.page_case)
        errors.update(_related_scope_errors(self, "product_snapshot", self.product_snapshot))
        if (
            self.product_snapshot_id != self.page_case.product_snapshot_id
            or self.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE"
            or self.subject_version != self.page_case.case_version
            or self.subject_content_hash != self.page_case.case_content_hash
            or self.authority_hash != self.page_case.authority_hash
            or not isinstance(self.approved_claim_refs, list)
            or not self.approved_claim_refs
            or self.approved_claim_refs != sorted(set(self.approved_claim_refs))
            or not set(self.approved_claim_refs).issubset(set(self.page_case.approved_claim_refs))
            or self.expires_at > self.page_case.expires_at
            or self.public_access
            or self.delivery_authorization != "NONE"
            or self.buyer_label_authorization != "NONE"
            or self.customer_side_effects
        ):
            errors["page_case"] = "Preview must preserve the zero-effect private page case."
        if (
            (self.status == PageStatus.READY and self.ready_at is None)
            or (self.status == PageStatus.DISABLED and self.disabled_at is None)
            or (self.status != PageStatus.DISABLED and self.disabled_at is not None)
        ):
            errors["status"] = "Preview status timestamps are incoherent."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "page_case_id",
                    "product_snapshot_id",
                    "version",
                    "subject_type",
                    "subject_version",
                    "subject_content_hash",
                    "authority_hash",
                    "content_plan_artifact_ref",
                    "content_plan_artifact_hash",
                    "content_plan_application_ref",
                    "content_plan_application_hash",
                    "provider_binding_version",
                    "provider_page_version_ref",
                    "template_version",
                    "approved_claim_refs",
                    "content_ref",
                    "content_hash",
                    "public_access",
                    "delivery_authorization",
                    "buyer_label_authorization",
                    "customer_side_effects",
                    "token_digest",
                    "expires_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)


class ControlledPrivatePageDisableOutbox(JourneyModeBoundModel):
    """Recoverable Provider-disable request after local preview eligibility closes."""

    preview_version = models.OneToOneField(
        ControlledPrivatePagePreviewVersion,
        on_delete=models.PROTECT,
        related_name="disable_outbox",
    )
    page_case = models.ForeignKey(
        ControlledPrivatePageCase,
        on_delete=models.PROTECT,
        related_name="disable_outbox_rows",
    )
    provider_page_version_ref = models.CharField(max_length=512)
    reason_code = models.CharField(max_length=64)
    status = models.CharField(
        max_length=16,
        choices=ControlledPrivatePageDisableStatus,
        default=ControlledPrivatePageDisableStatus.PENDING,
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    requested_at = models.DateTimeField()
    next_attempt_at = models.DateTimeField()
    claimed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=120, blank=True)

    class Meta(JourneyModeBoundModel.Meta):
        constraints = [
            *JourneyModeBoundModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(
                    execution_mode=ExecutionMode.LIVE,
                    simulation=False,
                    scenario__isnull=True,
                ),
                name="journey_privpg_outbox_live",
            ),
            models.CheckConstraint(
                condition=Q(attempt_count__lte=100),
                name="journey_privpg_outbox_attempts",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "next_attempt_at"],
                name="jrn_privpg_outbox_due_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "preview_version", self.preview_version)
        errors.update(_related_scope_errors(self, "page_case", self.page_case))
        if (
            self.preview_version.page_case_id != self.page_case_id
            or self.provider_page_version_ref != self.preview_version.provider_page_version_ref
            or self.preview_version.status not in {PageStatus.BLOCKED, PageStatus.DISABLED}
            or not self.reason_code
            or self.reason_code != self.reason_code.strip()
            or self.requested_at > self.next_attempt_at
            or (
                self.status == ControlledPrivatePageDisableStatus.SUCCEEDED
                and self.completed_at is None
            )
            or (
                self.status != ControlledPrivatePageDisableStatus.SUCCEEDED
                and self.completed_at is not None
            )
        ):
            errors["preview_version"] = "Disable outbox must bind a locally closed preview."
        errors.update(
            _immutable_field_errors(
                self,
                (
                    "preview_version_id",
                    "page_case_id",
                    "provider_page_version_ref",
                    "reason_code",
                    "requested_at",
                ),
            )
        )
        if errors:
            raise ValidationError(errors)
