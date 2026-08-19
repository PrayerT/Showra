from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.core.validators import RegexValidator
from django.db import connection, models
from django.db.models import Q
from django.utils.dateparse import parse_datetime

from common.models import TimeStampedUUIDModel
from portfolio.readiness import ReadinessRuleBundle
from teams.models import ExecutionMode

sha256_validator = RegexValidator(
    regex=r"^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)
hmac_sha256_validator = RegexValidator(
    regex=r"^hmac-sha256:[0-9a-f]{64}$",
    message="Expected an hmac-sha256:<64 lowercase hex> receipt.",
)
ed25519_signature_validator = RegexValidator(
    regex=r"^[A-Za-z0-9+/]{86}==$",
    message="Expected a canonical base64 Ed25519 signature.",
)
dispatch_authorization_ref_validator = RegexValidator(
    regex=(
        r"^network-dispatch-auth:"
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        r":epoch:[1-9][0-9]*$"
    ),
    message="Expected one canonical network dispatch authorization ref.",
)
dispatch_envelope_ref_validator = RegexValidator(
    regex=(
        r"^network-dispatch-envelope:"
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        r":epoch:[1-9][0-9]*$"
    ),
    message="Expected one canonical network dispatch envelope ref.",
)
transfer_object_ref_validator = RegexValidator(
    regex=r"^transfer-object:[0-9a-f]{64}$",
    message="Expected one canonical immutable transfer object ref.",
)
source_locator_ref_validator = RegexValidator(
    regex=r"^source-locator:[A-Za-z0-9_-]{32}$",
    message="Expected one opaque encrypted source locator ref.",
)
source_locator_redemption_ref_validator = RegexValidator(
    regex=r"^source-locator-redemption:[A-Za-z0-9_-]{32}$",
    message="Expected one opaque source locator redemption ref.",
)
ledger_identifier_validator = RegexValidator(
    regex=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    message="Expected a typed opaque ledger identifier.",
)
reason_code_validator = RegexValidator(
    regex=r"^[A-Z][A-Z0-9_]*$",
    message="Expected an uppercase machine-readable reason code.",
)
EMPTY_SHA256 = f"sha256:{hashlib.sha256(b'').hexdigest()}"


def canonical_sha256(value: dict) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def text_sha256(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def policy_covers_region(region: str, policy_regions: list[str]) -> bool:
    """区域包含语义：国粒度 policy（CN）覆盖其省粒度研究区域（CN-JS）。

    policy 声明的是搜索覆盖范围（国家粒度），产品/假设声明的是可交付/研究
    粒度（省份）；省粒度区域必须精确出现在 policy 中或由国粒度覆盖。
    """

    return any(
        region == covered or (covered.count("-") == 0 and region.startswith(covered + "-"))
        for covered in policy_regions
    )


def validate_https_uri(value: str) -> None:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValidationError(
            "Source URI must be HTTPS and cannot contain credentials or fragments."
        )


def _immutable_errors(instance: models.Model, fields: tuple[str, ...]) -> dict[str, str]:
    if not instance.pk:
        return {}
    field_pairs: list[tuple[str, str]] = []
    for field_name in fields:
        try:
            concrete_field = instance._meta.get_field(field_name)
        except FieldDoesNotExist:
            field_pairs.append((field_name, field_name))
        else:
            field_pairs.append((field_name, concrete_field.attname))
    stored = (
        type(instance)
        ._base_manager.filter(pk=instance.pk)
        .values(*(attname for _, attname in field_pairs))
        .first()
    )
    if stored is None:
        return {}
    return {
        field_name: "Frozen LIVE Shadow ledger values cannot be changed."
        for field_name, attname in field_pairs
        if stored[attname] != getattr(instance, attname)
    }


def _related_scope_errors(instance: models.Model, field_name: str, related) -> dict[str, str]:
    if related.organization_id != instance.organization_id:
        return {field_name: "Related record must belong to the same organization."}
    if related.execution_mode != ExecutionMode.LIVE or related.simulation:
        return {field_name: "Related record must use non-simulated LIVE scope."}
    return {}


class SearchRunStatus(models.TextChoices):
    RUNNING = "RUNNING", "Running"
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"


class SearchAttemptStatus(models.TextChoices):
    RESERVED = "RESERVED", "Reserved"
    RUNNING = "RUNNING", "Running"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED_RETRYABLE = "FAILED_RETRYABLE", "Failed retryable"
    FAILED_TERMINAL = "FAILED_TERMINAL", "Failed terminal"
    AMBIGUOUS = "AMBIGUOUS", "Ambiguous"
    CANCELLED = "CANCELLED", "Cancelled"


class SourceLocatorRedemptionTerminalReason(models.TextChoices):
    REDEEMED = "REDEEMED", "Redeemed"
    EXPIRED = "EXPIRED", "Expired"
    REVOKED = "REVOKED", "Revoked"


class SearchOperationKind(models.TextChoices):
    """Exact-operation discriminator frozen on every SearchAttempt.

    ``ACCOUNT_DISCOVERY`` runs the evergreen account-discovery contract: its
    execution request, result page and candidate observations are parsed with
    the live-account-discovery DTO family and every candidate stays
    permanently UNVERIFIED.  ``BUYER_EVIDENCE_SEARCH`` is the pre-existing
    buyer-evidence contract and must never be re-read as discovery.
    """

    BUYER_EVIDENCE_SEARCH = "BUYER_EVIDENCE_SEARCH", "Buyer evidence search"
    ACCOUNT_DISCOVERY = "ACCOUNT_DISCOVERY", "Account discovery"


class LiveShadowStrategyAction(models.TextChoices):
    ITERATE = "ITERATE", "Iterate"
    STOP = "STOP", "Stop"
    INCONCLUSIVE = "INCONCLUSIVE", "Inconclusive"


class LiveShadowLineageState(models.TextChoices):
    BOUND = "BOUND", "Bound"
    LEGACY_BLOCKED = "LEGACY_BLOCKED", "Legacy blocked"


class SearchExecutionGrantStatus(models.TextChoices):
    ISSUED = "ISSUED", "Issued"
    CONSUMED = "CONSUMED", "Consumed"
    CANCELLED = "CANCELLED", "Cancelled"


class SearchNetworkDispatchEnvelopeStatus(models.TextChoices):
    ISSUED = "ISSUED", "Issued"
    STARTED = "STARTED", "Started"


class LiveShadowOperationPhase(models.TextChoices):
    """Database-authorized phase for one exact production SearchAttempt."""

    ATTEMPT_DISPATCH = "ATTEMPT_DISPATCH", "Attempt dispatch"
    ATTEMPT_FAILURE_SETTLE = "ATTEMPT_FAILURE_SETTLE", "Attempt failure settle"
    ATTEMPT_RESULT_INGEST = "ATTEMPT_RESULT_INGEST", "Attempt result ingest"
    ATTEMPT_RECONCILE = "ATTEMPT_RECONCILE", "Attempt reconcile"
    ROUND_FINALIZE = "ROUND_FINALIZE", "Round finalize"


LIVE_SHADOW_LEDGER_DB_ROLE = "showra_growth_live_shadow_ledger"
LIVE_SHADOW_TENANT_SCOPE_PURPOSE = "LIVE_SHADOW_SEARCH_LEDGER"


class EvidenceAuthorizationBasis(models.TextChoices):
    PUBLIC_CORPORATE = "PUBLIC_CORPORATE", "Public corporate"
    AUTHORIZED_COMMERCIAL = "AUTHORIZED_COMMERCIAL", "Authorized commercial"


class SourceAccessMethod(models.TextChoices):
    OFFICIAL_PUBLIC_API = "OFFICIAL_PUBLIC_API", "Official public API"
    AUTHORIZED_COMMERCIAL_API = (
        "AUTHORIZED_COMMERCIAL_API",
        "Authorized commercial API",
    )
    PUBLIC_WEB = "PUBLIC_WEB", "Public web page"


class LegalEntityOperatingStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    INACTIVE = "INACTIVE", "Inactive"
    UNKNOWN = "UNKNOWN", "Unknown"


class LegalEntityAliasType(models.TextChoices):
    LEGAL_NAME = "LEGAL_NAME", "Legal name"
    TRADE_NAME = "TRADE_NAME", "Trade name"
    FORMER_NAME = "FORMER_NAME", "Former name"
    OFFICIAL_DOMAIN = "OFFICIAL_DOMAIN", "Official domain"


class BuyerSignalType(models.TextChoices):
    PUBLIC_RFQ = "PUBLIC_RFQ", "Public RFQ"
    PUBLIC_TENDER = "PUBLIC_TENDER", "Public tender"
    SUPPLIER_RECRUITMENT = "SUPPLIER_RECRUITMENT", "Supplier recruitment"
    PROCUREMENT_NOTICE = "PROCUREMENT_NOTICE", "Procurement notice"
    INBOUND_INQUIRY = "INBOUND_INQUIRY", "Inbound inquiry"
    SAMPLE_REQUEST = "SAMPLE_REQUEST", "Sample request"
    UNKNOWN = "UNKNOWN", "Unknown"


class PredicateOutcome(models.TextChoices):
    PASS = "PASS", "Pass"
    FAIL = "FAIL", "Fail"
    UNKNOWN = "UNKNOWN", "Unknown"


class QualificationPredicate(models.TextChoices):
    LEGAL_ENTITY_STATUS = "LEGAL_ENTITY_STATUS", "Legal entity status"
    REGISTRATION_IDENTITY = "REGISTRATION_IDENTITY", "Registration identity"
    OFFICIAL_DOMAIN_OWNERSHIP = (
        "OFFICIAL_DOMAIN_OWNERSHIP",
        "Official domain ownership",
    )
    DIRECT_ACCOUNT_ROLE = "DIRECT_ACCOUNT_ROLE", "Direct account role"
    ONE_HOP_DOWNSTREAM = "ONE_HOP_DOWNSTREAM", "One-hop downstream"
    MAKE_OR_BUY = "MAKE_OR_BUY", "Make-or-buy"
    ACTIVE_BUYER_SIGNAL = "ACTIVE_BUYER_SIGNAL", "Active buyer signal"
    SIGNAL_FRESHNESS = "SIGNAL_FRESHNESS", "Signal freshness"


class QualificationLevel(models.TextChoices):
    UNVERIFIED = "UNVERIFIED", "Unverified"
    VERIFIED_LEGAL_ENTITY = "VERIFIED_LEGAL_ENTITY", "Verified legal entity"
    VERIFIED_DIRECT_ACCOUNT = "VERIFIED_DIRECT_ACCOUNT", "Verified direct account"
    ACTIVE_BUYER_SIGNAL = "ACTIVE_BUYER_SIGNAL", "Active buyer signal"


class ShadowRecommendation(models.TextChoices):
    CANARY_CANDIDATE = "CANARY_CANDIDATE", "Canary candidate"
    BLOCK = "BLOCK", "Block"
    REVIEW = "REVIEW", "Review"


class EvidenceLevel(models.TextChoices):
    UNVERIFIED_LEGACY = "UNVERIFIED_LEGACY", "Unverified legacy"
    FETCHED_ORIGIN_SNAPSHOT = (
        "FETCHED_ORIGIN_SNAPSHOT",
        "Fetched origin snapshot",
    )
    OFFICIAL_REGISTRY_RECORD = (
        "OFFICIAL_REGISTRY_RECORD",
        "Official registry record",
    )


class EvidenceReceiptLineageKind(models.TextChoices):
    NONE = "NONE", "No verified receipt"
    SOURCE_FETCH = "SOURCE_FETCH", "Canonical source fetch"
    JIANGSU_OFFICIAL_REGISTRY = (
        "JIANGSU_OFFICIAL_REGISTRY",
        "Jiangsu official registry exact operation",
    )


class RelatedEntityRelationType(models.TextChoices):
    DIRECT_CUSTOMER = "DIRECT_CUSTOMER", "Direct customer"


class RelatedEntityNameKind(models.TextChoices):
    FULL_LEGAL_NAME = "FULL_LEGAL_NAME", "Full legal name"
    DISCLOSED_NAME = "DISCLOSED_NAME", "Disclosed name"


class RelatedEntityShortNameValidationStatus(models.TextChoices):
    RESERVED = "RESERVED", "Reserved"
    RUNNING = "RUNNING", "Running"
    PROFILE_VERIFIED = "PROFILE_VERIFIED", "Profile verified"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED_TERMINAL = "FAILED_TERMINAL", "Failed terminal"
    AMBIGUOUS = "AMBIGUOUS", "Ambiguous"
    CANCELLED = "CANCELLED", "Cancelled"


class RelatedTargetLookupMode(models.TextChoices):
    CNINFO_EXACT_LEGAL_NAME = (
        "CNINFO_EXACT_LEGAL_NAME",
        "CNInfo exact legal-name lookup",
    )
    CNINFO_DISCLOSED_NAME_SEARCH = (
        "CNINFO_DISCLOSED_NAME_SEARCH",
        "CNInfo disclosed-name search",
    )


PREDICATE_EVIDENCE_LEVELS = {
    QualificationPredicate.LEGAL_ENTITY_STATUS: frozenset({EvidenceLevel.OFFICIAL_REGISTRY_RECORD}),
    QualificationPredicate.REGISTRATION_IDENTITY: frozenset(
        {EvidenceLevel.OFFICIAL_REGISTRY_RECORD}
    ),
    QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: frozenset(
        {EvidenceLevel.OFFICIAL_REGISTRY_RECORD}
    ),
    QualificationPredicate.DIRECT_ACCOUNT_ROLE: frozenset({EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT}),
    QualificationPredicate.ONE_HOP_DOWNSTREAM: frozenset({EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT}),
    QualificationPredicate.MAKE_OR_BUY: frozenset({EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT}),
    QualificationPredicate.ACTIVE_BUYER_SIGNAL: frozenset({EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT}),
    QualificationPredicate.SIGNAL_FRESHNESS: frozenset({EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT}),
}


PREDICATE_FIELD_NAMES = {
    QualificationPredicate.LEGAL_ENTITY_STATUS: "legal_entity_status_predicate",
    QualificationPredicate.REGISTRATION_IDENTITY: "registration_identity_predicate",
    QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: "official_domain_ownership_predicate",
    QualificationPredicate.DIRECT_ACCOUNT_ROLE: "direct_account_role_predicate",
    QualificationPredicate.ONE_HOP_DOWNSTREAM: "one_hop_downstream_predicate",
    QualificationPredicate.MAKE_OR_BUY: "make_or_buy_predicate",
    QualificationPredicate.ACTIVE_BUYER_SIGNAL: "active_buyer_signal_predicate",
    QualificationPredicate.SIGNAL_FRESHNESS: "signal_freshness_predicate",
}


def derive_qualification(
    outcomes: dict[str, str],
) -> tuple[str, str]:
    legal = tuple(
        outcomes[key]
        for key in (
            QualificationPredicate.LEGAL_ENTITY_STATUS,
            QualificationPredicate.REGISTRATION_IDENTITY,
            QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP,
        )
    )
    direct = tuple(
        outcomes[key]
        for key in (
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        )
    )
    signal = tuple(
        outcomes[key]
        for key in (
            QualificationPredicate.ACTIVE_BUYER_SIGNAL,
            QualificationPredicate.SIGNAL_FRESHNESS,
        )
    )
    if PredicateOutcome.FAIL in legal:
        return QualificationLevel.UNVERIFIED, ShadowRecommendation.BLOCK
    if any(value != PredicateOutcome.PASS for value in legal):
        return QualificationLevel.UNVERIFIED, ShadowRecommendation.REVIEW
    if PredicateOutcome.FAIL in direct:
        return QualificationLevel.VERIFIED_LEGAL_ENTITY, ShadowRecommendation.BLOCK
    if any(value != PredicateOutcome.PASS for value in direct):
        return QualificationLevel.VERIFIED_LEGAL_ENTITY, ShadowRecommendation.REVIEW
    if PredicateOutcome.FAIL in signal:
        return QualificationLevel.VERIFIED_DIRECT_ACCOUNT, ShadowRecommendation.BLOCK
    if any(value != PredicateOutcome.PASS for value in signal):
        return QualificationLevel.VERIFIED_DIRECT_ACCOUNT, ShadowRecommendation.REVIEW
    return QualificationLevel.ACTIVE_BUYER_SIGNAL, ShadowRecommendation.CANARY_CANDIDATE


class LiveShadowLedgerModel(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    execution_mode = models.CharField(
        max_length=16,
        choices=((ExecutionMode.LIVE, "Live"),),
        default=ExecutionMode.LIVE,
        editable=False,
    )
    simulation = models.BooleanField(default=False, editable=False)
    correlation_id = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.LIVE),
                name="%(app_label)s_%(class)s_live_only",
            ),
            models.CheckConstraint(
                condition=Q(simulation=False),
                name="%(app_label)s_%(class)s_not_simulated",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.execution_mode != ExecutionMode.LIVE:
            errors["execution_mode"] = "Market research ledger records are LIVE-only."
        if self.simulation:
            errors["simulation"] = "LIVE Shadow observations cannot be simulated."
        errors.update(
            _immutable_errors(
                self,
                ("organization_id", "execution_mode", "simulation", "correlation_id"),
            )
        )
        if errors:
            raise ValidationError(errors)


class LiveShadowTenantAccessLease(TimeStampedUUIDModel):
    """Append-only, control-plane authority for one ledger transaction scope."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="live_shadow_tenant_access_leases",
    )
    token_sha256 = models.CharField(
        max_length=71,
        unique=True,
        validators=[sha256_validator],
    )
    allowed_db_role = models.CharField(
        max_length=128,
        default=LIVE_SHADOW_LEDGER_DB_ROLE,
        editable=False,
        validators=[ledger_identifier_validator],
    )
    worker_identity = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    purpose = models.CharField(
        max_length=64,
        default=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        editable=False,
        validators=[ledger_identifier_validator],
    )
    operation_ref = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    operation_phase = models.CharField(
        max_length=32,
        choices=LiveShadowOperationPhase,
        null=True,
        blank=True,
    )
    study = models.ForeignKey(
        "market_research.LiveShadowStudy",
        on_delete=models.PROTECT,
        related_name="tenant_access_leases",
        null=True,
        blank=True,
    )
    search_run = models.ForeignKey(
        "market_research.SearchRun",
        on_delete=models.PROTECT,
        related_name="tenant_access_leases",
        null=True,
        blank=True,
    )
    search_attempt = models.ForeignKey(
        "market_research.SearchAttempt",
        on_delete=models.PROTECT,
        related_name="tenant_access_leases",
        null=True,
        blank=True,
    )
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    revocation_epoch = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "operation_ref",
                    "operation_phase",
                    "revocation_epoch",
                ],
                name="market_research_exact_lease_operation_uniq",
            ),
            models.CheckConstraint(
                condition=Q(allowed_db_role=LIVE_SHADOW_LEDGER_DB_ROLE),
                name="market_research_tenant_lease_ledger_role",
            ),
            models.CheckConstraint(
                condition=Q(purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE),
                name="market_research_tenant_lease_purpose",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("issued_at")),
                name="market_research_tenant_lease_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(revocation_epoch__gte=1),
                name="market_research_tenant_lease_epoch_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        operation_phase__isnull=True,
                        study__isnull=True,
                        search_run__isnull=True,
                        search_attempt__isnull=True,
                    )
                    | Q(
                        operation_phase__in=LiveShadowOperationPhase.values,
                        study__isnull=False,
                        search_run__isnull=False,
                        search_attempt__isnull=False,
                    )
                ),
                name="market_research_exact_lease_shape_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "purpose", "operation_ref"],
                name="market_tenant_lease_op_idx",
            ),
            models.Index(
                fields=["expires_at"],
                name="market_tenant_lease_expiry_idx",
            ),
            models.Index(
                fields=["search_attempt", "operation_phase", "expires_at"],
                name="market_exact_lease_attempt_idx",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            tuple(
                field.name
                for field in self._meta.concrete_fields
                if field.name not in {"id", "created_at", "updated_at"}
            ),
        )
        if self.allowed_db_role != LIVE_SHADOW_LEDGER_DB_ROLE:
            errors["allowed_db_role"] = "Tenant access is restricted to the ledger role."
        if self.purpose != LIVE_SHADOW_TENANT_SCOPE_PURPOSE:
            errors["purpose"] = "Tenant access purpose is not admitted."
        if self.expires_at <= self.issued_at:
            errors["expires_at"] = "Tenant access lease must expire after issue."
        lifetime_seconds = (self.expires_at - self.issued_at).total_seconds()
        if not 5 <= lifetime_seconds <= 300:
            errors["expires_at"] = "Tenant access lease lifetime must be 5-300 seconds."
        if self.revocation_epoch < 1:
            errors["revocation_epoch"] = "Tenant access revocation epoch must be positive."
        if self.operation_phase not in LiveShadowOperationPhase.values:
            errors["operation_phase"] = "An exact LIVE Shadow operation phase is required."
        if not self.search_attempt_id or not self.search_run_id or not self.study_id:
            errors["search_attempt"] = "Tenant access must bind one existing SearchAttempt."
        else:
            attempt = self.search_attempt
            run = attempt.search_run
            if (
                attempt.organization_id != self.organization_id
                or attempt.execution_mode != ExecutionMode.LIVE
                or attempt.simulation
                or attempt.operation_key != self.operation_ref
                or attempt.search_run_id != self.search_run_id
                or run.study_id != self.study_id
                or run.organization_id != self.organization_id
            ):
                errors["search_attempt"] = "Tenant access exact operation lineage mismatch."
            if self.operation_phase == LiveShadowOperationPhase.ATTEMPT_DISPATCH and (
                attempt.reservation_expires_at is None
                or self.expires_at > attempt.reservation_expires_at
            ):
                errors["expires_at"] = "Dispatch access cannot outlive its SearchAttempt."
        if errors:
            raise ValidationError(errors)


class LiveShadowTenantAccessRevocation(TimeStampedUUIDModel):
    """Append-only revocation record serialized on the protected lease row."""

    lease = models.OneToOneField(
        LiveShadowTenantAccessLease,
        on_delete=models.PROTECT,
        related_name="revocation",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="live_shadow_tenant_access_revocations",
    )
    revocation_epoch = models.PositiveBigIntegerField()
    reason_code = models.CharField(max_length=128, validators=[reason_code_validator])
    revoked_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(revocation_epoch__gte=1),
                name="market_research_tenant_revoke_epoch_positive",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            tuple(
                field.name
                for field in self._meta.concrete_fields
                if field.name not in {"id", "created_at", "updated_at"}
            ),
        )
        if self.lease.organization_id != self.organization_id:
            errors["lease"] = "Revocation must preserve tenant scope."
        if self.revocation_epoch != self.lease.revocation_epoch:
            errors["revocation_epoch"] = "Revocation must match the lease epoch."
        if errors:
            raise ValidationError(errors)


class LiveShadowTenantScopeAudit(TimeStampedUUIDModel):
    """Committed proof that one transaction consumed one tenant capability."""

    lease = models.OneToOneField(
        LiveShadowTenantAccessLease,
        on_delete=models.PROTECT,
        related_name="scope_audit",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="live_shadow_tenant_scope_audits",
    )
    allowed_db_role = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    worker_identity = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    purpose = models.CharField(max_length=64, validators=[ledger_identifier_validator])
    operation_ref = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    operation_phase = models.CharField(
        max_length=32,
        choices=LiveShadowOperationPhase,
        null=True,
        blank=True,
    )
    study = models.ForeignKey(
        "market_research.LiveShadowStudy",
        on_delete=models.PROTECT,
        related_name="tenant_scope_audits",
        null=True,
        blank=True,
    )
    search_run = models.ForeignKey(
        "market_research.SearchRun",
        on_delete=models.PROTECT,
        related_name="tenant_scope_audits",
        null=True,
        blank=True,
    )
    search_attempt = models.ForeignKey(
        "market_research.SearchAttempt",
        on_delete=models.PROTECT,
        related_name="tenant_scope_audits",
        null=True,
        blank=True,
    )
    invoker_current_user = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    invoker_session_user = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    backend_pid = models.PositiveIntegerField()
    transaction_id = models.PositiveBigIntegerField()
    consumed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["invoker_session_user", "backend_pid", "transaction_id"],
                name="market_research_tenant_scope_transaction_uniq",
            ),
            models.CheckConstraint(
                condition=Q(allowed_db_role=LIVE_SHADOW_LEDGER_DB_ROLE),
                name="market_research_tenant_scope_ledger_role",
            ),
            models.CheckConstraint(
                condition=Q(purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE),
                name="market_research_tenant_scope_purpose",
            ),
            models.CheckConstraint(
                condition=Q(backend_pid__gte=1),
                name="market_research_tenant_scope_pid_positive",
            ),
            models.CheckConstraint(
                condition=Q(transaction_id__gte=1),
                name="market_research_tenant_scope_xid_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        operation_phase__isnull=True,
                        study__isnull=True,
                        search_run__isnull=True,
                        search_attempt__isnull=True,
                    )
                    | Q(
                        operation_phase__in=LiveShadowOperationPhase.values,
                        study__isnull=False,
                        search_run__isnull=False,
                        search_attempt__isnull=False,
                    )
                ),
                name="market_research_exact_scope_shape_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["invoker_session_user", "backend_pid", "transaction_id"],
                name="market_tenant_scope_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            tuple(
                field.name
                for field in self._meta.concrete_fields
                if field.name not in {"id", "created_at", "updated_at"}
            ),
        )
        lease = self.lease
        if (
            lease.organization_id != self.organization_id
            or lease.allowed_db_role != self.allowed_db_role
            or lease.worker_identity != self.worker_identity
            or lease.purpose != self.purpose
            or lease.operation_ref != self.operation_ref
            or lease.operation_phase != self.operation_phase
            or lease.study_id != self.study_id
            or lease.search_run_id != self.search_run_id
            or lease.search_attempt_id != self.search_attempt_id
        ):
            errors["lease"] = "Scope audit must preserve every frozen lease binding."
        if self.invoker_current_user != self.allowed_db_role:
            errors["invoker_current_user"] = "Scope must run as the admitted ledger role."
        if errors:
            raise ValidationError(errors)


class SearchProviderBinding(LiveShadowLedgerModel):
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    provider_contract_version = models.CharField(max_length=64)
    binding_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    source_policy_id = models.CharField(max_length=128)
    source_policy_version = models.CharField(max_length=128)
    source_policy_document = models.JSONField()
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    source_policy_expires_at = models.DateTimeField(null=True, blank=True)
    network_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    capability_hash = models.CharField(max_length=71, validators=[sha256_validator])
    response_receipt_key_id = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    response_receipt_key_version = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    registry_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    supports_fetch = models.BooleanField(default=False, editable=False)
    persisted_personal_data = models.BooleanField(default=False, editable=False)
    redaction_policy_version = models.CharField(max_length=128, default="unverified-legacy")
    authorization_basis = models.CharField(max_length=32, choices=EvidenceAuthorizationBasis)
    access_method = models.CharField(max_length=32, choices=SourceAccessMethod)
    admitted_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "provider_id", "binding_version"],
                name="market_research_unique_provider_binding_version",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False, customer_write_operations=False),
                name="market_research_provider_read_only",
            ),
            models.CheckConstraint(
                condition=Q(persisted_personal_data=False),
                name="market_research_binding_no_persisted_personal_data",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("admitted_at")),
                name="market_research_provider_expiry_after_admission",
            ),
            models.CheckConstraint(
                condition=(
                    Q(source_policy_expires_at__isnull=True)
                    | Q(source_policy_expires_at__gt=models.F("admitted_at"))
                ),
                name="market_research_policy_expiry_after_admission",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "provider_id", "binding_version"],
                name="market_provider_bind_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            (
                "provider_id",
                "provider_version",
                "provider_contract_version",
                "binding_version",
                "source_id",
                "source_policy_id",
                "source_policy_version",
                "source_policy_document",
                "source_policy_hash",
                "source_policy_set_hash",
                "source_policy_expires_at",
                "network_policy_hash",
                "capability_hash",
                "response_receipt_key_id",
                "response_receipt_key_version",
                "registry_snapshot_hash",
                "supports_fetch",
                "persisted_personal_data",
                "redaction_policy_version",
                "authorization_basis",
                "access_method",
                "admitted_at",
                "expires_at",
                "customer_side_effects",
                "customer_write_operations",
            ),
        )
        if not isinstance(self.source_policy_document, dict) or not self.source_policy_document:
            errors["source_policy_document"] = "Source policy must be a non-empty JSON object."
        elif canonical_sha256(self.source_policy_document) != self.source_policy_hash:
            errors["source_policy_hash"] = "Source policy hash does not match its document."
        elif (
            self.source_policy_document.get("source_id") != self.source_id
            or self.source_policy_document.get("policy_version") != self.source_policy_version
            or not isinstance(
                self.source_policy_document.get("official_or_authorized_interface"), bool
            )
            or self.source_policy_document.get("requires_login") is not False
            or self.source_policy_document.get("requires_captcha") is not False
            or self.source_policy_document.get("persisted_personal_data") is not False
            or not isinstance(
                self.source_policy_document.get("upstream_may_return_personal_data"),
                bool,
            )
            or self.source_policy_document.get("redaction_policy_version")
            != self.redaction_policy_version
            or self.source_policy_document.get("authorization_basis") != self.authorization_basis
            or self.source_policy_document.get("access_method") != self.access_method
        ):
            errors["source_policy_document"] = "Source policy is not a safe frozen binding."
        if self.expires_at is not None and self.expires_at <= self.admitted_at:
            errors["expires_at"] = "Provider expiry must be after admission."
        if (
            self.source_policy_expires_at is not None
            and self.source_policy_expires_at <= self.admitted_at
        ):
            errors["source_policy_expires_at"] = "Source policy expiry must be after admission."
        if (
            self.customer_side_effects
            or self.customer_write_operations
            or self.persisted_personal_data
        ):
            errors["customer_side_effects"] = "LIVE Shadow bindings must be read-only."
        if errors:
            raise ValidationError(errors)


def search_provider_binding_fingerprint(binding: SearchProviderBinding) -> str:
    """Return the stable identity hash frozen by a LIVE Shadow study.

    Dates are deliberately excluded: admission/expiry are independently
    re-checked at execution time, while this fingerprint binds every provider,
    registry, capability, source-policy, network-policy, receipt-key, and
    read-only capability identifier that determines what code may execute.
    """

    return canonical_sha256(
        {
            "access_method": binding.access_method,
            "authorization_basis": binding.authorization_basis,
            "binding_id": str(binding.id),
            "binding_version": binding.binding_version,
            "capability_hash": binding.capability_hash,
            "customer_side_effects": binding.customer_side_effects,
            "customer_write_operations": binding.customer_write_operations,
            "execution_mode": binding.execution_mode,
            "network_policy_hash": binding.network_policy_hash,
            "organization_id": str(binding.organization_id),
            "persisted_personal_data": binding.persisted_personal_data,
            "provider_contract_version": binding.provider_contract_version,
            "provider_id": binding.provider_id,
            "provider_version": binding.provider_version,
            "redaction_policy_version": binding.redaction_policy_version,
            "registry_snapshot_hash": binding.registry_snapshot_hash,
            "response_receipt_key_id": binding.response_receipt_key_id,
            "response_receipt_key_version": binding.response_receipt_key_version,
            "simulation": binding.simulation,
            "source_id": binding.source_id,
            "source_policy_hash": binding.source_policy_hash,
            "source_policy_id": binding.source_policy_id,
            "source_policy_set_hash": binding.source_policy_set_hash,
            "source_policy_version": binding.source_policy_version,
            "supports_fetch": binding.supports_fetch,
        }
    )


class SearchProviderAdmission(LiveShadowLedgerModel):
    """Independent platform permission for one bounded read-only Provider binding."""

    provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="search_admissions",
    )
    admission_key = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    admission_version = models.PositiveBigIntegerField(default=1)
    issuer_id = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    operation_scope = models.CharField(max_length=32, default="SEARCH_ONLY", editable=False)
    max_source_fetches = models.PositiveSmallIntegerField(default=0, editable=False)
    request_limit_per_minute = models.PositiveIntegerField()
    cost_limit_micros_per_minute = models.PositiveBigIntegerField()
    max_cost_micros_per_request = models.PositiveBigIntegerField()
    reservation_ttl_seconds = models.PositiveSmallIntegerField(default=30)
    binding_fingerprint = models.CharField(max_length=71, validators=[sha256_validator])
    admission_document = models.JSONField()
    admission_hash = models.CharField(max_length=71, validators=[sha256_validator])
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "admission_key"],
                name="market_research_search_admission_key_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    Q(operation_scope="SEARCH_ONLY", max_source_fetches=0)
                    | Q(
                        operation_scope="PUBLIC_READ",
                        max_source_fetches__gte=1,
                        max_source_fetches__lte=5,
                    )
                ),
                name="market_research_search_admission_scope_only",
            ),
            models.CheckConstraint(
                condition=Q(
                    customer_side_effects=False,
                    customer_write_operations=False,
                ),
                name="market_research_search_admission_read_only",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("issued_at")),
                name="market_research_search_admission_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(request_limit_per_minute__gte=1),
                name="market_research_search_admission_request_limit_positive",
            ),
            models.CheckConstraint(
                condition=Q(reservation_ttl_seconds__gte=5) & Q(reservation_ttl_seconds__lte=60),
                name="market_research_search_admission_ttl_bounded",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "provider_binding", "expires_at"],
                name="market_search_admission_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "provider_binding", self.provider_binding)
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if not (
            (self.operation_scope == "SEARCH_ONLY" and self.max_source_fetches == 0)
            or (
                self.operation_scope == "PUBLIC_READ"
                and 1 <= self.max_source_fetches <= 5
                and self.provider_binding.supports_fetch
            )
        ):
            errors["operation_scope"] = (
                "Provider admission must be SEARCH_ONLY or a bounded fetch-capable PUBLIC_READ."
            )
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "Search admission cannot permit writes."
        if self.expires_at <= self.issued_at:
            errors["expires_at"] = "Admission expiry must be after issue time."
        if not 10 <= self.reservation_ttl_seconds <= 60:
            errors["reservation_ttl_seconds"] = "Reservation TTL must be 10-60 seconds."
        if self.binding_fingerprint != search_provider_binding_fingerprint(self.provider_binding):
            errors["binding_fingerprint"] = "Admission binding fingerprint mismatch."
        expected_document = {
            "admission_key": self.admission_key,
            "admission_version": self.admission_version,
            "binding_fingerprint": self.binding_fingerprint,
            "cost_limit_micros_per_minute": self.cost_limit_micros_per_minute,
            "customer_side_effects": self.customer_side_effects,
            "customer_write_operations": self.customer_write_operations,
            "expires_at": self.expires_at.isoformat(),
            "issuer_id": self.issuer_id,
            "max_cost_micros_per_request": self.max_cost_micros_per_request,
            "max_source_fetches": self.max_source_fetches,
            "operation_scope": self.operation_scope,
            "organization_id": str(self.organization_id),
            "provider_binding_id": str(self.provider_binding_id),
            "request_limit_per_minute": self.request_limit_per_minute,
            "reservation_ttl_seconds": self.reservation_ttl_seconds,
        }
        if self.admission_document != expected_document:
            errors["admission_document"] = "Admission document mismatch."
        if canonical_sha256(expected_document) != self.admission_hash:
            errors["admission_hash"] = "Admission hash mismatch."
        if errors:
            raise ValidationError(errors)


def live_shadow_assessment_gates_pass(assessment) -> bool:
    """Validate frozen readiness gates without widening the Ledger role's table reads."""

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            current_user = cursor.fetchone()[0]
            if current_user == LIVE_SHADOW_LEDGER_DB_ROLE:
                cursor.execute(
                    "SELECT public.growth_live_shadow_assessment_gates_pass(%s, %s)",
                    [assessment.id, assessment.organization_id],
                )
                row = cursor.fetchone()
                return bool(row and row[0])

    gate_ids = assessment.gate_result_ids
    if not isinstance(gate_ids, list) or not gate_ids or len(gate_ids) != len(set(gate_ids)):
        return False
    gate_rows = list(
        assessment.portfolio_snapshot.product_promotion_gate_results.filter(id__in=gate_ids).values(
            "id",
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "team_run_id",
            "portfolio_snapshot_id",
            "product_snapshot_id",
            "mandate_id",
            "mandate_version",
            "catalog_product_id",
            "catalog_snapshot_id",
            "catalog_snapshot_version",
            "index_content_hash",
            "assessment_version",
            "rule_bundle_version",
            "ordinal",
            "outcome",
            "reason_codes",
        )
    )
    gates_by_id = {str(gate["id"]): gate for gate in gate_rows}
    expected_scope = {
        "organization_id": assessment.organization_id,
        "execution_mode": ExecutionMode.LIVE,
        "simulation": False,
        "scenario_id": None,
        "team_run_id": assessment.team_run_id,
        "portfolio_snapshot_id": assessment.portfolio_snapshot_id,
        "product_snapshot_id": assessment.product_snapshot_id,
        "mandate_id": assessment.mandate_id,
        "mandate_version": assessment.mandate_version,
        "catalog_product_id": assessment.catalog_product_id,
        "catalog_snapshot_id": assessment.catalog_snapshot_id,
        "catalog_snapshot_version": assessment.catalog_snapshot_version,
        "index_content_hash": assessment.index_content_hash,
        "assessment_version": assessment.assessment_version,
        "rule_bundle_version": ReadinessRuleBundle.STRICT_V2.value,
    }
    for ordinal, gate_id in enumerate(gate_ids, start=1):
        gate = gates_by_id.get(str(gate_id))
        if (
            gate is None
            or gate["ordinal"] != ordinal
            or gate["outcome"] != "PASS"
            or gate["reason_codes"]
            or any(gate[field] != expected for field, expected in expected_scope.items())
        ):
            return False
    return len(gates_by_id) == len(gate_ids)


class LiveProviderQuotaWindow(TimeStampedUUIDModel):
    """Platform-global provider quota with no tenant business payload.

    One row is shared by every organization and worker using the same admitted
    provider/source/policy during one UTC minute. Tenant-scoped attempts only
    keep a lease reference to this aggregate operational row.
    """

    execution_mode = models.CharField(
        max_length=16,
        choices=((ExecutionMode.LIVE, "Live"),),
        default=ExecutionMode.LIVE,
        editable=False,
    )
    simulation = models.BooleanField(default=False, editable=False)
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    window_start = models.DateTimeField()
    window_end = models.DateTimeField()
    request_limit = models.PositiveIntegerField()
    cost_limit_micros = models.PositiveBigIntegerField()
    reserved_request_count = models.PositiveIntegerField(default=0)
    consumed_request_count = models.PositiveIntegerField(default=0)
    reserved_cost_micros = models.PositiveBigIntegerField(default=0)
    charged_cost_micros = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.LIVE),
                name="market_research_quota_live_only",
            ),
            models.CheckConstraint(
                condition=Q(simulation=False),
                name="market_research_quota_not_simulated",
            ),
            models.UniqueConstraint(
                fields=[
                    "provider_id",
                    "provider_version",
                    "source_id",
                    "source_policy_hash",
                    "window_start",
                    "window_end",
                ],
                name="market_research_global_quota_window_uniq",
            ),
            models.CheckConstraint(
                condition=Q(window_end__gt=models.F("window_start")),
                name="market_research_quota_window_valid",
            ),
            models.CheckConstraint(
                condition=Q(request_limit__gte=1),
                name="market_research_quota_request_limit_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(reserved_request_count__lte=models.F("request_limit"))
                    & Q(consumed_request_count__lte=models.F("request_limit"))
                ),
                name="market_research_quota_component_requests_bounded",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        reserved_request_count__lte=(
                            models.F("request_limit") - models.F("consumed_request_count")
                        )
                    )
                ),
                name="market_research_quota_total_requests_bounded",
            ),
            models.CheckConstraint(
                condition=Q(reserved_cost_micros__lte=models.F("cost_limit_micros")),
                name="market_research_quota_reserved_cost_bounded",
            ),
            models.CheckConstraint(
                condition=Q(
                    charged_cost_micros__lte=(
                        models.F("cost_limit_micros") - models.F("reserved_cost_micros")
                    )
                ),
                name="market_research_quota_total_cost_bounded",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider_id", "source_id", "window_start"],
                name="market_quota_window_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.execution_mode != ExecutionMode.LIVE or self.simulation:
            errors["execution_mode"] = "Provider quota windows are LIVE-only."
        errors.update(
            _immutable_errors(
                self,
                (
                    "execution_mode",
                    "simulation",
                    "provider_id",
                    "provider_version",
                    "source_id",
                    "source_policy_hash",
                    "window_start",
                    "window_end",
                    "request_limit",
                    "cost_limit_micros",
                ),
            )
        )
        if self.window_end <= self.window_start:
            errors["window_end"] = "Quota window end must be after its start."
        if self.request_limit < 1:
            errors["request_limit"] = "Quota request limit must be positive."
        if self.reserved_request_count + self.consumed_request_count > self.request_limit:
            errors["reserved_request_count"] = "Quota request capacity is exceeded."
        if self.reserved_cost_micros + self.charged_cost_micros > self.cost_limit_micros:
            errors["reserved_cost_micros"] = "Quota cost capacity is exceeded."
        if errors:
            raise ValidationError(errors)


class LiveShadowStudy(LiveShadowLedgerModel):
    study_key = models.CharField(max_length=160, validators=[ledger_identifier_validator])
    lineage_state = models.CharField(
        max_length=24,
        choices=LiveShadowLineageState,
        default=LiveShadowLineageState.LEGACY_BLOCKED,
    )
    portfolio_snapshot = models.ForeignKey(
        "portfolio.PortfolioSnapshot",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
        null=True,
        blank=True,
    )
    portfolio_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
    )
    product_snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    product_promotion_assessment = models.ForeignKey(
        "portfolio.ProductPromotionAssessment",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
        null=True,
        blank=True,
    )
    product_promotion_assessment_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    readiness_rule_bundle_version = models.CharField(
        max_length=64,
        null=True,
        blank=True,
    )
    product_market_hypothesis = models.ForeignKey(
        "portfolio.ProductMarketHypothesis",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
        null=True,
        blank=True,
    )
    product_market_hypothesis_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    product_market_hypothesis_version = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )
    search_provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
        null=True,
        blank=True,
    )
    search_provider_binding_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    provider_registry_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    provider_capability_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    source_policy_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    source_policy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    network_policy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    research_scope_document = models.JSONField(default=dict, blank=True)
    research_scope_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
    )
    mandate_version = models.PositiveBigIntegerField()
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="live_shadow_studies",
    )
    runtime_activation_epoch = models.PositiveBigIntegerField()
    runtime_generation = models.PositiveBigIntegerField()
    planned_round_count = models.PositiveSmallIntegerField(default=3)
    schedule_document = models.JSONField()
    schedule_hash = models.CharField(max_length=71, validators=[sha256_validator])
    multiround_authority_document = models.JSONField(default=dict, blank=True)
    multiround_authority_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    initial_query_strategy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    budget_limit_micros = models.PositiveBigIntegerField()
    reserved_cost_micros = models.PositiveBigIntegerField(default=0)
    charged_cost_micros = models.PositiveBigIntegerField(default=0)
    admitted_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "study_key"],
                name="market_research_study_key_uniq",
            ),
            models.CheckConstraint(
                condition=Q(planned_round_count__gte=1),
                name="market_research_study_rounds_positive",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("admitted_at")),
                name="market_research_study_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_study_read_only",
            ),
            models.CheckConstraint(
                condition=Q(lineage_state__in=LiveShadowLineageState.values),
                name="market_research_study_lineage_state_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(lineage_state=LiveShadowLineageState.LEGACY_BLOCKED)
                    | Q(
                        lineage_state=LiveShadowLineageState.BOUND,
                        portfolio_snapshot__isnull=False,
                        portfolio_snapshot_hash__isnull=False,
                        product_promotion_assessment__isnull=False,
                        product_promotion_assessment_hash__isnull=False,
                        readiness_rule_bundle_version__isnull=False,
                        product_market_hypothesis__isnull=False,
                        product_market_hypothesis_hash__isnull=False,
                        product_market_hypothesis_version__isnull=False,
                        search_provider_binding__isnull=False,
                        search_provider_binding_hash__isnull=False,
                        provider_registry_snapshot_hash__isnull=False,
                        provider_capability_hash__isnull=False,
                        source_policy_set_hash__isnull=False,
                        source_policy_hash__isnull=False,
                        network_policy_hash__isnull=False,
                        research_scope_hash__isnull=False,
                    )
                ),
                name="market_research_bound_study_lineage_complete",
            ),
            models.CheckConstraint(
                condition=Q(reserved_cost_micros__lte=models.F("budget_limit_micros")),
                name="market_research_study_reserved_budget_bounded",
            ),
            models.CheckConstraint(
                condition=Q(
                    charged_cost_micros__lte=(
                        models.F("budget_limit_micros") - models.F("reserved_cost_micros")
                    )
                ),
                name="market_research_study_total_budget_bounded",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "expires_at"],
                name="market_study_org_expiry_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        errors.update(
            _immutable_errors(
                self,
                (
                    "study_key",
                    "lineage_state",
                    "portfolio_snapshot_id",
                    "portfolio_snapshot_hash",
                    "product_snapshot_id",
                    "product_snapshot_hash",
                    "product_promotion_assessment_id",
                    "product_promotion_assessment_hash",
                    "readiness_rule_bundle_version",
                    "product_market_hypothesis_id",
                    "product_market_hypothesis_hash",
                    "product_market_hypothesis_version",
                    "search_provider_binding_id",
                    "search_provider_binding_hash",
                    "provider_registry_snapshot_hash",
                    "provider_capability_hash",
                    "source_policy_set_hash",
                    "source_policy_hash",
                    "network_policy_hash",
                    "research_scope_document",
                    "research_scope_hash",
                    "mandate_id",
                    "mandate_version",
                    "runtime_binding_id",
                    "runtime_activation_epoch",
                    "runtime_generation",
                    "planned_round_count",
                    "schedule_document",
                    "schedule_hash",
                    "multiround_authority_document",
                    "multiround_authority_hash",
                    "initial_query_strategy_hash",
                    "budget_limit_micros",
                    "admitted_at",
                    "expires_at",
                    "customer_side_effects",
                ),
            )
        )
        for field_name, related in (
            ("product_snapshot", self.product_snapshot),
            ("mandate", self.mandate),
            ("runtime_binding", self.runtime_binding),
        ):
            if related.organization_id != self.organization_id:
                errors[field_name] = "Study lineage must belong to the organization."
            if related.execution_mode != ExecutionMode.LIVE:
                errors[field_name] = "Study lineage must use LIVE mode."
            if getattr(related, "simulation", False):
                errors[field_name] = "Study lineage cannot use simulation data."
        if self.product_snapshot.content_hash != self.product_snapshot_hash:
            errors["product_snapshot_hash"] = "Pinned product snapshot hash mismatch."
        if self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        runtime_binding = self.runtime_binding
        if (
            runtime_binding.mandate_id != self.mandate_id
            or runtime_binding.mandate_version != self.mandate_version
            or runtime_binding.activation_epoch != self.runtime_activation_epoch
            or runtime_binding.generation != self.runtime_generation
            or runtime_binding.execution_profile != "LIVE_SHADOW"
        ):
            errors["runtime_binding"] = "Study runtime lineage is not an exact LIVE Shadow binding."
        if canonical_sha256(self.schedule_document) != self.schedule_hash:
            errors["schedule_hash"] = "Schedule hash does not match its frozen document."
        if bool(self.multiround_authority_document) != bool(self.multiround_authority_hash) or (
            self.multiround_authority_document
            and canonical_sha256(self.multiround_authority_document)
            != self.multiround_authority_hash
        ):
            errors["multiround_authority_hash"] = (
                "Multiround authority document/hash must be absent together or exact."
            )
        if self.expires_at <= self.admitted_at:
            errors["expires_at"] = "Study expiry must be after admission."
        if self.reserved_cost_micros + self.charged_cost_micros > self.budget_limit_micros:
            errors["reserved_cost_micros"] = "Study budget capacity is exceeded."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "LIVE Shadow studies cannot cause side effects."
        if self.lineage_state == LiveShadowLineageState.LEGACY_BLOCKED:
            if self._state.adding:
                errors["lineage_state"] = "New LIVE Shadow studies must use BOUND lineage."
            if errors:
                raise ValidationError(errors)
            return
        if self.lineage_state != LiveShadowLineageState.BOUND:
            errors["lineage_state"] = "Unknown LIVE Shadow lineage state."
            raise ValidationError(errors)

        required_fields = (
            "portfolio_snapshot_id",
            "portfolio_snapshot_hash",
            "product_promotion_assessment_id",
            "product_promotion_assessment_hash",
            "readiness_rule_bundle_version",
            "product_market_hypothesis_id",
            "product_market_hypothesis_hash",
            "product_market_hypothesis_version",
            "search_provider_binding_id",
            "search_provider_binding_hash",
            "provider_registry_snapshot_hash",
            "provider_capability_hash",
            "source_policy_set_hash",
            "source_policy_hash",
            "network_policy_hash",
            "research_scope_hash",
        )
        missing_lineage = False
        for field_name in required_fields:
            if getattr(self, field_name) in (None, ""):
                missing_lineage = True
                errors[field_name.removesuffix("_id")] = "BOUND studies require frozen lineage."
        if missing_lineage:
            raise ValidationError(errors)

        for field_name, related in (
            ("portfolio_snapshot", self.portfolio_snapshot),
            ("product_promotion_assessment", self.product_promotion_assessment),
            ("product_market_hypothesis", self.product_market_hypothesis),
            ("search_provider_binding", self.search_provider_binding),
        ):
            if related.organization_id != self.organization_id:
                errors[field_name] = "Study lineage must belong to the organization."
            if related.execution_mode != ExecutionMode.LIVE:
                errors[field_name] = "Study lineage must use LIVE mode."
            if getattr(related, "simulation", False):
                errors[field_name] = "Study lineage cannot use simulation data."
        portfolio_snapshot = self.portfolio_snapshot
        assessment = self.product_promotion_assessment
        hypothesis = self.product_market_hypothesis
        provider = self.search_provider_binding
        if portfolio_snapshot.content_hash != self.portfolio_snapshot_hash:
            errors["portfolio_snapshot_hash"] = "Pinned portfolio snapshot hash mismatch."
        if self.product_snapshot.content_hash != self.product_snapshot_hash:
            errors["product_snapshot_hash"] = "Pinned product snapshot hash mismatch."
        if self.product_snapshot.portfolio_snapshot_id != self.portfolio_snapshot_id:
            errors["product_snapshot"] = "Pinned product is outside the frozen portfolio."
        if assessment.content_hash != self.product_promotion_assessment_hash:
            errors["product_promotion_assessment_hash"] = "Pinned assessment hash mismatch."
        if (
            assessment.status != "READY"
            or assessment.rule_bundle_version != ReadinessRuleBundle.STRICT_V2.value
            or self.readiness_rule_bundle_version != ReadinessRuleBundle.STRICT_V2.value
            or assessment.portfolio_snapshot_id != self.portfolio_snapshot_id
            or assessment.product_snapshot_id != self.product_snapshot_id
            or assessment.mandate_id != self.mandate_id
            or assessment.mandate_version != self.mandate_version
            or assessment.rule_bundle_version != self.readiness_rule_bundle_version
        ):
            errors["product_promotion_assessment"] = (
                "Study requires the exact READY product assessment lineage."
            )
        if not live_shadow_assessment_gates_pass(assessment):
            errors["product_promotion_assessment"] = "Every frozen readiness gate must PASS."
        if hypothesis.content_hash != self.product_market_hypothesis_hash:
            errors["product_market_hypothesis_hash"] = "Pinned hypothesis hash mismatch."
        if hypothesis.version != self.product_market_hypothesis_version:
            errors["product_market_hypothesis_version"] = "Pinned hypothesis version mismatch."
        if (
            hypothesis.status != "SELECTED"
            or hypothesis.stale_reason_codes
            or hypothesis.portfolio_snapshot_id != self.portfolio_snapshot_id
            or hypothesis.product_snapshot_id != self.product_snapshot_id
            or hypothesis.product_promotion_assessment_id != self.product_promotion_assessment_id
            or hypothesis.mandate_id != self.mandate_id
            or hypothesis.mandate_version != self.mandate_version
        ):
            errors["product_market_hypothesis"] = (
                "Study requires the exact non-stale SELECTED hypothesis lineage."
            )
        hypothesis_gates = hypothesis.product_market_gates
        rationale = (
            hypothesis.selection_rationale
            if isinstance(hypothesis.selection_rationale, dict)
            else {}
        )
        research_only = (
            hypothesis.preferred_channel == "NO_OUTBOUND_CHANNEL"
            and rationale.get("research_only") is True
            and rationale.get("delivery_authorization") == "NONE"
        )
        invalid_gates = False
        if isinstance(hypothesis_gates, list):
            for gate in hypothesis_gates:
                unresolved_direct_account = bool(
                    research_only
                    and isinstance(gate, dict)
                    and gate.get("gate_code") == "DIRECT_ACCOUNT_TYPE"
                    and gate.get("outcome") == "REVIEW"
                    and gate.get("reason_codes")
                    == ["DIRECT_ACCOUNT_RELATION_REQUIRES_INDEPENDENT_RESEARCH"]
                )
                if (
                    not isinstance(gate, dict)
                    or not isinstance(gate.get("gate_code"), str)
                    or not gate["gate_code"]
                    or (
                        not unresolved_direct_account
                        and (gate.get("outcome") != "PASS" or gate.get("reason_codes") != [])
                    )
                ):
                    invalid_gates = True
                    break
        if (
            not isinstance(hypothesis_gates, list)
            or not hypothesis_gates
            or invalid_gates
            or len({gate["gate_code"] for gate in hypothesis_gates}) != len(hypothesis_gates)
        ):
            errors["product_market_hypothesis"] = (
                "Every gate must PASS, except the exact research-only direct-account REVIEW."
            )
        if search_provider_binding_fingerprint(provider) != self.search_provider_binding_hash:
            errors["search_provider_binding_hash"] = "Pinned provider binding hash mismatch."
        provider_hashes = {
            "provider_registry_snapshot_hash": provider.registry_snapshot_hash,
            "provider_capability_hash": provider.capability_hash,
            "source_policy_set_hash": provider.source_policy_set_hash,
            "source_policy_hash": provider.source_policy_hash,
            "network_policy_hash": provider.network_policy_hash,
        }
        for field_name, expected in provider_hashes.items():
            if getattr(self, field_name) != expected:
                errors[field_name] = "Pinned provider admission hash mismatch."
        if (
            provider.admitted_at > self.admitted_at
            or (provider.expires_at is not None and provider.expires_at < self.expires_at)
            or (
                provider.source_policy_expires_at is not None
                and provider.source_policy_expires_at < self.expires_at
            )
        ):
            errors["search_provider_binding"] = (
                "Provider and source-policy admission must cover the entire study."
            )
        v1_scope_keys = {
            "schema_version",
            "hypothesis_ref",
            "product_snapshot_ref",
            "application_scenario",
            "target_account_type",
            "geographic_regions",
            "source_id",
            "research_purpose",
            "product_terms",
            "application_terms",
        }
        v2_scope_keys = v1_scope_keys | {
            "query_plan_ref",
            "query_plan_hash",
            "published_after",
            "published_before",
        }
        scope = self.research_scope_document
        common_scope_invalid = (
            not isinstance(scope, dict)
            or scope.get("hypothesis_ref") != str(hypothesis.id)
            or scope.get("product_snapshot_ref") != str(self.product_snapshot_id)
            or scope.get("application_scenario") != hypothesis.application_scenario
            or scope.get("target_account_type") != hypothesis.target_account_type
            or not isinstance(scope.get("geographic_regions"), list)
            or not scope["geographic_regions"]
            or any(
                not isinstance(region, str) or not region for region in scope["geographic_regions"]
            )
            or len(scope["geographic_regions"]) != len(set(scope["geographic_regions"]))
            or scope["geographic_regions"] != [hypothesis.geographic_region]
            or scope.get("source_id") != provider.source_id
            or scope.get("research_purpose") != "buyer-evidence-research"
            or not isinstance(provider.source_policy_document.get("allowed_purposes"), list)
            or "buyer-evidence-research" not in provider.source_policy_document["allowed_purposes"]
            or not isinstance(provider.source_policy_document.get("prohibited_purposes"), list)
            or "buyer-evidence-research" in provider.source_policy_document["prohibited_purposes"]
            or not isinstance(provider.source_policy_document.get("regions"), list)
            or not policy_covers_region(
                hypothesis.geographic_region,
                provider.source_policy_document["regions"],
            )
        )
        scope_version = scope.get("schema_version") if isinstance(scope, dict) else None
        if scope_version == "live-shadow-research-scope-v1":
            versioned_scope_invalid = (
                set(scope) != v1_scope_keys
                or scope.get("product_terms") != [self.product_snapshot.product_name]
                or scope.get("application_terms") != [hypothesis.application_scenario]
            )
        elif scope_version == "live-shadow-research-scope-v2":
            published_after = parse_datetime(scope.get("published_after", ""))
            published_before = parse_datetime(scope.get("published_before", ""))
            rounds = self.schedule_document.get("rounds", [])
            scheduled_times = [
                parse_datetime(item.get("scheduled_for", ""))
                for item in rounds
                if isinstance(item, dict)
            ]
            term_groups = (scope.get("product_terms"), scope.get("application_terms"))
            authority = self.multiround_authority_document
            frozen_query_scope = {
                field_name: scope.get(field_name)
                for field_name in (
                    "query_plan_ref",
                    "query_plan_hash",
                    "product_terms",
                    "application_terms",
                    "published_after",
                    "published_before",
                )
            }
            versioned_scope_invalid = (
                set(scope) != v2_scope_keys
                or any(
                    not isinstance(terms, list)
                    or not 1 <= len(terms) <= 8
                    or len(terms) != len(set(terms))
                    or any(
                        not isinstance(term, str) or not term or term != term.strip()
                        for term in terms
                    )
                    for terms in term_groups
                )
                or not isinstance(scope.get("query_plan_ref"), str)
                or not scope["query_plan_ref"]
                or len(scope["query_plan_ref"]) > 256
                or not isinstance(scope.get("query_plan_hash"), str)
                or re.fullmatch(r"[a-f0-9]{64}", scope["query_plan_hash"]) is None
                or published_after is None
                or published_after.tzinfo is None
                or published_before is None
                or published_before.tzinfo is None
                or published_after >= published_before
                or not scheduled_times
                or any(value is None or value.tzinfo is None for value in scheduled_times)
                or published_before > min(scheduled_times)
                or not isinstance(authority, dict)
                or authority.get("schema_version")
                != "showra.growth.live-research-study-schedule-extension.v2"
                or authority.get("approved_query_plan_scope_document") != frozen_query_scope
                or authority.get("approved_query_plan_scope_hash")
                != canonical_sha256(frozen_query_scope)
            )
        else:
            versioned_scope_invalid = True
        if common_scope_invalid or versioned_scope_invalid:
            errors["research_scope_document"] = (
                "Research scope must freeze its selected lineage and versioned QueryPlan semantics."
            )
        elif canonical_sha256(scope) != self.research_scope_hash:
            errors["research_scope_hash"] = "Research scope hash mismatch."
        if self.mandate.version != self.mandate_version:
            errors["mandate_version"] = "Pinned mandate version mismatch."
        binding = self.runtime_binding
        if (
            binding.mandate_id != self.mandate_id
            or binding.mandate_version != self.mandate_version
            or binding.activation_epoch != self.runtime_activation_epoch
            or binding.generation != self.runtime_generation
            or binding.execution_profile != "LIVE_SHADOW"
        ):
            errors["runtime_binding"] = "Study runtime lineage is not an exact LIVE Shadow binding."
        if canonical_sha256(self.schedule_document) != self.schedule_hash:
            errors["schedule_hash"] = "Schedule hash does not match its frozen document."
        if self.expires_at <= self.admitted_at:
            errors["expires_at"] = "Study expiry must be after admission."
        if self.reserved_cost_micros + self.charged_cost_micros > self.budget_limit_micros:
            errors["reserved_cost_micros"] = "Study budget capacity is exceeded."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "LIVE Shadow studies cannot cause side effects."
        if errors:
            raise ValidationError(errors)


class SearchRun(LiveShadowLedgerModel):
    study = models.ForeignKey(
        LiveShadowStudy,
        on_delete=models.PROTECT,
        related_name="search_runs",
    )
    round_number = models.PositiveSmallIntegerField()
    scheduled_for = models.DateTimeField()
    product_snapshot = models.ForeignKey(
        "portfolio.ProductSnapshot",
        on_delete=models.PROTECT,
        related_name="live_shadow_search_runs",
    )
    product_snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    mandate = models.ForeignKey(
        "teams.GrowthMandate",
        on_delete=models.PROTECT,
        related_name="live_shadow_search_runs",
    )
    mandate_version = models.PositiveBigIntegerField()
    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="live_shadow_search_runs",
    )
    runtime_activation_epoch = models.PositiveBigIntegerField()
    runtime_generation = models.PositiveBigIntegerField()
    query_strategy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="search_runs",
    )
    run_key = models.CharField(max_length=160, validators=[ledger_identifier_validator])
    query_contract_version = models.CharField(max_length=64)
    query_document = models.JSONField()
    query_hash = models.CharField(max_length=71, validators=[sha256_validator])
    initial_cursor = models.CharField(max_length=512, null=True, blank=True)
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    binding_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    source_policy_version = models.CharField(max_length=128)
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_expires_at = models.DateTimeField(null=True, blank=True)
    authorization_basis = models.CharField(max_length=32, choices=EvidenceAuthorizationBasis)
    access_method = models.CharField(max_length=32, choices=SourceAccessMethod)
    started_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    output_cursor = models.CharField(max_length=512, null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=SearchRunStatus,
        default=SearchRunStatus.RUNNING,
    )
    page_count = models.PositiveIntegerField(default=0)
    candidate_count = models.PositiveIntegerField(default=0)
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "run_key"],
                name="market_research_unique_search_run_key",
            ),
            models.UniqueConstraint(
                fields=["organization", "study", "round_number"],
                name="market_research_unique_study_round",
            ),
            models.CheckConstraint(
                condition=Q(round_number__gte=1),
                name="market_research_search_round_positive",
            ),
            models.CheckConstraint(
                condition=Q(status__in=SearchRunStatus.values),
                name="market_research_search_run_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=SearchRunStatus.RUNNING, completed_at__isnull=True)
                    | Q(
                        status__in=[SearchRunStatus.COMPLETED, SearchRunStatus.FAILED],
                        completed_at__isnull=False,
                    )
                ),
                name="market_research_search_run_completion_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "started_at"],
                name="market_search_run_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "study", self.study)
        errors.update(_related_scope_errors(self, "provider_binding", self.provider_binding))
        errors.update(
            _immutable_errors(
                self,
                (
                    "study_id",
                    "round_number",
                    "scheduled_for",
                    "product_snapshot_id",
                    "product_snapshot_hash",
                    "mandate_id",
                    "mandate_version",
                    "runtime_binding_id",
                    "runtime_activation_epoch",
                    "runtime_generation",
                    "query_strategy_hash",
                    "provider_binding_id",
                    "run_key",
                    "query_contract_version",
                    "query_document",
                    "query_hash",
                    "initial_cursor",
                    "provider_id",
                    "provider_version",
                    "binding_version",
                    "source_id",
                    "source_policy_version",
                    "source_policy_hash",
                    "source_policy_expires_at",
                    "authorization_basis",
                    "access_method",
                    "started_at",
                ),
            )
        )
        study = self.study
        frozen_study_values = {
            "product_snapshot_id": study.product_snapshot_id,
            "product_snapshot_hash": study.product_snapshot_hash,
            "mandate_id": study.mandate_id,
            "mandate_version": study.mandate_version,
            "runtime_binding_id": study.runtime_binding_id,
            "runtime_activation_epoch": study.runtime_activation_epoch,
            "runtime_generation": study.runtime_generation,
        }
        if any(getattr(self, key) != value for key, value in frozen_study_values.items()):
            errors["study"] = "Search run must preserve exact study lineage."
        if self.started_at < study.admitted_at or self.started_at >= study.expires_at:
            errors["started_at"] = "Search run must start inside the admitted study window."
        if not 1 <= self.round_number <= study.planned_round_count:
            errors["round_number"] = "Search round is outside the study schedule."
        binding = self.provider_binding
        frozen_binding_values = {
            "provider_id": binding.provider_id,
            "provider_version": binding.provider_version,
            "binding_version": binding.binding_version,
            "source_id": binding.source_id,
            "source_policy_version": binding.source_policy_version,
            "source_policy_hash": binding.source_policy_hash,
            "source_policy_expires_at": binding.source_policy_expires_at,
            "authorization_basis": binding.authorization_basis,
            "access_method": binding.access_method,
        }
        if any(getattr(self, key) != value for key, value in frozen_binding_values.items()):
            errors["provider_binding"] = (
                "Run provider and source policy snapshot must match binding."
            )
        if (
            self.started_at < binding.admitted_at
            or (binding.expires_at is not None and self.started_at >= binding.expires_at)
            or (
                binding.source_policy_expires_at is not None
                and self.started_at >= binding.source_policy_expires_at
            )
        ):
            errors["started_at"] = "Search run must start inside provider admission."
        parsed_query = None
        if not isinstance(self.query_document, dict) or not self.query_document:
            errors["query_document"] = "Query must be a non-empty JSON object."
        else:
            try:
                from providers.live_account_discovery_contracts import (
                    LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
                    LiveAccountDiscoveryQueryV2,
                )
                from providers.live_search_contracts import (
                    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
                    LIVE_SEARCH_CONTRACT_VERSION,
                    LiveBuyerEvidenceSearchQueryV1,
                    LiveRelatedTargetSearchQueryV1,
                )

                if self.query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
                    query_model = LiveBuyerEvidenceSearchQueryV1
                elif self.query_contract_version == LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1:
                    query_model = LiveRelatedTargetSearchQueryV1
                elif self.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
                    query_model = LiveAccountDiscoveryQueryV2
                else:
                    raise ValueError("unsupported SearchRun query contract")
                parsed_query = query_model.model_validate_json(
                    json.dumps(
                        self.query_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            except (TypeError, ValueError):
                errors["query_document"] = (
                    "Query does not satisfy its explicit frozen contract version."
                )
            else:
                if parsed_query.model_dump(mode="json") != self.query_document:
                    errors["query_document"] = (
                        "Query document must be the canonical frozen DTO projection."
                    )
                if canonical_sha256(self.query_document) != self.query_hash:
                    errors["query_hash"] = "Query hash does not match its frozen document."
                if parsed_query.execution_mode.value != ExecutionMode.LIVE:
                    errors["query_document"] = "Frozen query must explicitly use LIVE mode."
                if parsed_query.scenario_id is not None:
                    errors["query_document"] = (
                        "LIVE Shadow queries cannot reference simulation scenarios."
                    )
                if parsed_query.source_ids != (self.source_id,):
                    errors["query_document"] = "Query must use exactly the bound source."
                if parsed_query.product_snapshot_ref != str(self.product_snapshot_id):
                    errors["query_document"] = "Query must pin the study ProductSnapshot."
                if parsed_query.cursor != self.initial_cursor:
                    errors["initial_cursor"] = "Run cursor must match the frozen query."
                scope = study.research_scope_document
                if self.query_contract_version in {
                    LIVE_SEARCH_CONTRACT_VERSION,
                    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
                }:
                    frozen_query = parsed_query.model_dump(mode="json")
                    if tuple(parsed_query.product_terms) != tuple(scope.get("product_terms", ())):
                        errors["query_document"] = (
                            "Buyer-evidence query product terms must match the Study scope."
                        )
                    if self.query_contract_version == LIVE_SEARCH_CONTRACT_VERSION and tuple(
                        parsed_query.application_terms
                    ) != tuple(scope.get("application_terms", ())):
                        errors["query_document"] = (
                            "Buyer-evidence query application terms must match the Study scope."
                        )
                    if scope.get("schema_version") == "live-shadow-research-scope-v2" and (
                        frozen_query.get("published_after") != scope.get("published_after")
                        or frozen_query.get("published_before") != scope.get("published_before")
                    ):
                        errors["query_document"] = (
                            "Buyer-evidence query publication window must match the Study scope."
                        )
                if (
                    self.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                    and parsed_query.product_snapshot_hash
                    != self.product_snapshot_hash.removeprefix("sha256:")
                ):
                    errors["query_document"] = (
                        "V2 query must pin the bound ProductSnapshot content hash."
                    )
                if self.query_contract_version == LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1:
                    preclaim = RelatedTargetDiscoveryAttempt.objects.filter(
                        organization_id=self.organization_id,
                        study_id=self.study_id,
                        target_round_number=self.round_number,
                        target_run_key=self.run_key,
                        target_query_hash=self.query_hash,
                        target_query_strategy_hash=self.query_strategy_hash,
                        related_entity_observation_id=(parsed_query.related_entity_observation_ref),
                        related_entity_observation_result_hash=(
                            parsed_query.related_entity_observation_result_hash
                        ),
                    ).first()
                    short_name_preclaim = None
                    if preclaim is None:
                        short_name_preclaim = (
                            RelatedEntityShortNameValidationAttempt.objects.filter(
                                organization_id=self.organization_id,
                                study_id=self.study_id,
                                target_round_number=self.round_number,
                                target_run_key=self.run_key,
                                target_query_hash=self.query_hash,
                                target_query_strategy_hash=self.query_strategy_hash,
                                predicted_observation_id=(
                                    parsed_query.related_entity_observation_ref
                                ),
                                predicted_observation_result_hash=(
                                    parsed_query.related_entity_observation_result_hash
                                ),
                                status__in=[
                                    RelatedEntityShortNameValidationStatus.RESERVED,
                                    RelatedEntityShortNameValidationStatus.RUNNING,
                                ],
                            )
                            .filter(target_query_document=self.query_document)
                            .first()
                        )
                    if (
                        tuple(parsed_query.product_terms) != tuple(scope.get("product_terms", ()))
                        or (preclaim is None and short_name_preclaim is None)
                        or (
                            preclaim is not None
                            and preclaim.target_query_document != self.query_document
                        )
                        or (
                            short_name_preclaim is not None
                            and (
                                short_name_preclaim.target_query_strategy_document.get(
                                    "related_target_discovery_attempt_ref"
                                )
                                != str(short_name_preclaim.predicted_related_target_discovery_id)
                                or short_name_preclaim.source_search_run_id == self.id
                                or short_name_preclaim.source_search_run.study_id != self.study_id
                            )
                        )
                    ):
                        errors["query_document"] = (
                            "Related-target query requires its exact observation-bound preclaim."
                        )
        terminal = self.status in {SearchRunStatus.COMPLETED, SearchRunStatus.FAILED}
        if terminal != bool(self.completed_at):
            errors["completed_at"] = "Only terminal runs have a completion timestamp."
        if errors:
            raise ValidationError(errors)


class SearchAttempt(LiveShadowLedgerModel):
    search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="attempts",
    )
    operation_kind = models.CharField(
        max_length=32,
        choices=SearchOperationKind,
        default=SearchOperationKind.BUYER_EVIDENCE_SEARCH,
    )
    quota_window = models.ForeignKey(
        LiveProviderQuotaWindow,
        on_delete=models.PROTECT,
        related_name="attempt_leases",
    )
    reservation_key = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    provider_admission = models.ForeignKey(
        SearchProviderAdmission,
        on_delete=models.PROTECT,
        related_name="search_attempts",
        null=True,
        blank=True,
    )
    operation_key = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
        null=True,
        blank=True,
    )
    page_ordinal = models.PositiveIntegerField()
    attempt_ordinal = models.PositiveSmallIntegerField()
    request_cursor = models.CharField(max_length=512, null=True, blank=True)
    query_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_cost_micros = models.PositiveBigIntegerField()
    charged_cost_micros = models.PositiveBigIntegerField(default=0)
    reserved_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField(null=True, blank=True)
    network_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    quota_released_at = models.DateTimeField(null=True, blank=True)
    ledger_completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    reservation_document = models.JSONField(default=dict)
    reservation_hash = models.CharField(max_length=71, validators=[sha256_validator])
    request_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    execution_request_document = models.JSONField(default=dict)
    execution_request_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "reservation_key"],
                name="market_research_attempt_reservation_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_key"],
                condition=Q(operation_key__isnull=False),
                name="market_research_attempt_operation_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "search_run", "page_ordinal", "attempt_ordinal"],
                name="market_research_attempt_ordinal_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "search_run", "page_ordinal"],
                condition=Q(status=SearchAttemptStatus.SUCCEEDED),
                name="market_research_one_success_attempt_page",
            ),
            models.CheckConstraint(
                condition=Q(page_ordinal__gte=1) & Q(attempt_ordinal__gte=1),
                name="market_research_attempt_ordinals_positive",
            ),
            models.CheckConstraint(
                condition=Q(status__in=SearchAttemptStatus.values),
                name="market_research_attempt_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(operation_kind__in=SearchOperationKind.values),
                name="market_research_attempt_operation_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(charged_cost_micros__lte=models.F("reserved_cost_micros")),
                name="market_research_attempt_charge_bounded",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_attempt_read_only",
            ),
            # 生产形态 attempt（reserve 时绑定 operation_key/provider_admission/
            # reservation_expires_at）：终态结算必须落 ledger_completed_at，
            # 例外是 CANCELLED —— cancel_search_attempt_without_network 在
            # 未消费网络的 RESERVED 上释放容量且不写 ledger（production_pilot
            # 的 EXECUTOR_INTERRUPTED_RECOVERED 路径同款）。非生产形态
            # （reserve_search_attempt 兼容原语，三字段全空）由服务层统一
            # 维护 ledger 完整性，约束不介入。
            models.CheckConstraint(
                condition=(
                    Q(
                        operation_key__isnull=True,
                        provider_admission__isnull=True,
                        reservation_expires_at__isnull=True,
                    )
                    | (
                        Q(
                            operation_key__isnull=False,
                            provider_admission__isnull=False,
                            reservation_expires_at__isnull=False,
                        )
                        & Q(reservation_expires_at__gt=models.F("reserved_at"))
                        & (
                            Q(
                                status__in=[
                                    SearchAttemptStatus.RESERVED,
                                    SearchAttemptStatus.RUNNING,
                                    SearchAttemptStatus.CANCELLED,
                                ],
                                ledger_completed_at__isnull=True,
                            )
                            | Q(
                                status__in=[
                                    SearchAttemptStatus.SUCCEEDED,
                                    SearchAttemptStatus.FAILED_RETRYABLE,
                                    SearchAttemptStatus.FAILED_TERMINAL,
                                    SearchAttemptStatus.AMBIGUOUS,
                                ],
                                ledger_completed_at__isnull=False,
                            )
                        )
                    )
                ),
                name="market_research_attempt_production_lineage_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=SearchAttemptStatus.RESERVED,
                        network_started_at__isnull=True,
                        completed_at__isnull=True,
                        quota_released_at__isnull=True,
                        charged_cost_micros=0,
                        error_code="",
                    )
                    | Q(
                        status=SearchAttemptStatus.RUNNING,
                        network_started_at__isnull=False,
                        completed_at__isnull=True,
                        quota_released_at__isnull=True,
                        charged_cost_micros=0,
                        error_code="",
                    )
                    | Q(
                        status=SearchAttemptStatus.SUCCEEDED,
                        network_started_at__isnull=False,
                        completed_at__isnull=False,
                        quota_released_at__isnull=True,
                        error_code="",
                    )
                    | Q(
                        status__in=[
                            SearchAttemptStatus.FAILED_RETRYABLE,
                            SearchAttemptStatus.FAILED_TERMINAL,
                        ],
                        completed_at__isnull=False,
                    )
                    | Q(
                        status=SearchAttemptStatus.AMBIGUOUS,
                        network_started_at__isnull=False,
                        completed_at__isnull=False,
                        quota_released_at__isnull=True,
                    )
                    | Q(
                        status=SearchAttemptStatus.CANCELLED,
                        network_started_at__isnull=True,
                        completed_at__isnull=False,
                        quota_released_at__isnull=False,
                        charged_cost_micros=0,
                    )
                ),
                name="market_research_attempt_lifecycle_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "search_run", "status"],
                name="market_attempt_run_status_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_run", self.search_run)
        errors.update(
            _immutable_errors(
                self,
                (
                    "search_run_id",
                    "operation_kind",
                    "quota_window_id",
                    "reservation_key",
                    "provider_admission_id",
                    "operation_key",
                    "page_ordinal",
                    "attempt_ordinal",
                    "request_cursor",
                    "query_hash",
                    "provider_id",
                    "provider_version",
                    "source_id",
                    "source_policy_hash",
                    "reserved_cost_micros",
                    "reserved_at",
                    "reservation_expires_at",
                    "reservation_document",
                    "reservation_hash",
                    "request_nonce",
                    "execution_request_document",
                    "execution_request_hash",
                    "customer_side_effects",
                ),
            )
        )
        run = self.search_run
        if (
            self.query_hash != run.query_hash
            or self.provider_id != run.provider_id
            or self.provider_version != run.provider_version
            or self.source_id != run.source_id
            or self.source_policy_hash != run.source_policy_hash
        ):
            errors["search_run"] = "Attempt must preserve exact run/provider lineage."
        quota = self.quota_window
        if (
            quota.execution_mode != ExecutionMode.LIVE
            or quota.simulation
            or quota.provider_id != self.provider_id
            or quota.provider_version != self.provider_version
            or quota.source_id != self.source_id
            or quota.source_policy_hash != self.source_policy_hash
        ):
            errors["quota_window"] = "Attempt quota lease lineage mismatch."
        if self.operation_key is not None:
            admission = self.provider_admission
            if (
                admission is None
                or admission.organization_id != self.organization_id
                or admission.provider_binding_id != run.provider_binding_id
                or admission.operation_scope != "SEARCH_ONLY"
                or admission.max_source_fetches != 0
                or self.reservation_expires_at is None
                or self.reservation_expires_at <= self.reserved_at
            ):
                errors["provider_admission"] = "Production attempt admission is invalid."
        reservation_document = {
            "attempt_ordinal": self.attempt_ordinal,
            "page_ordinal": self.page_ordinal,
            "provider_id": self.provider_id,
            "provider_version": self.provider_version,
            "query_hash": self.query_hash,
            "quota_window_id": str(self.quota_window_id),
            "request_cursor": self.request_cursor,
            "request_nonce": self.request_nonce,
            "reservation_key": self.reservation_key,
            "reserved_at": self.reserved_at.isoformat(),
            "reserved_cost_micros": self.reserved_cost_micros,
            "search_run_id": str(self.search_run_id),
            "source_id": self.source_id,
            "source_policy_hash": self.source_policy_hash,
        }
        if self.reservation_document != reservation_document:
            errors["reservation_document"] = "Attempt reservation document mismatch."
        if canonical_sha256(reservation_document) != self.reservation_hash:
            errors["reservation_hash"] = "Attempt reservation hash mismatch."
        try:
            from providers.live_account_discovery_contracts import (
                LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
                LiveAccountDiscoveryExecutionRequestV1,
                LiveAccountDiscoveryExecutionRequestV2,
            )
            from providers.live_search_contracts import (
                LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
                LIVE_SEARCH_CONTRACT_VERSION,
                LiveSearchExecutionRequestV1,
            )

            if self.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
                request_model = (
                    LiveAccountDiscoveryExecutionRequestV2
                    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                    else LiveAccountDiscoveryExecutionRequestV1
                )
            elif run.query_contract_version in {
                LIVE_SEARCH_CONTRACT_VERSION,
                LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
            }:
                request_model = LiveSearchExecutionRequestV1
            else:
                raise ValueError(
                    "buyer-evidence operation cannot execute an account-discovery V2 run"
                )
            execution_request = request_model.model_validate_json(
                json.dumps(
                    self.execution_request_document,
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError):
            errors["execution_request_document"] = (
                "Execution request does not satisfy the operation/run contract pair."
            )
        else:
            binding = run.provider_binding
            if (
                execution_request.search_attempt_ref != str(self.id)
                or execution_request.provider_binding_ref != str(binding.id)
                or execution_request.request_nonce != self.request_nonce
                or (
                    run.query_contract_version != LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                    and execution_request.provider_capabilities_hash != binding.capability_hash
                )
                or execution_request.query_hash != self.query_hash
                or execution_request.query.model_dump(mode="json") != run.query_document
            ):
                errors["execution_request_document"] = (
                    "Execution request does not preserve attempt/run/binding lineage."
                )
        if canonical_sha256(self.execution_request_document) != self.execution_request_hash:
            errors["execution_request_hash"] = "Execution request hash mismatch."
        if self.charged_cost_micros > self.reserved_cost_micros:
            errors["charged_cost_micros"] = "Attempt charge exceeds worst-case reservation."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Search attempts cannot cause customer writes."
        if self.status == SearchAttemptStatus.RESERVED:
            if any((self.network_started_at, self.completed_at, self.quota_released_at)):
                errors["status"] = "Reserved attempts cannot have network or terminal timestamps."
        elif self.status == SearchAttemptStatus.RUNNING:
            if self.network_started_at is None or self.completed_at is not None:
                errors["status"] = "Running attempts require only a network start timestamp."
        elif self.completed_at is None:
            errors["completed_at"] = "Terminal attempts require a completion timestamp."
        if self.operation_key is not None:
            terminal = self.status not in {
                SearchAttemptStatus.RESERVED,
                SearchAttemptStatus.RUNNING,
            }
            if terminal != (self.ledger_completed_at is not None):
                errors["ledger_completed_at"] = (
                    "Production terminal state requires a database completion timestamp."
                )
        if self.quota_released_at is not None and self.network_started_at is not None:
            errors["quota_released_at"] = "A network-started reservation can never be released."
        if self.status == SearchAttemptStatus.AMBIGUOUS and self.network_started_at is None:
            errors["status"] = "Ambiguous outcome requires a recorded network start."
        if errors:
            raise ValidationError(errors)


class SearchExecutionGrant(LiveShadowLedgerModel):
    """One-time capability consumed by the ledger before network dispatch."""

    search_attempt = models.OneToOneField(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="execution_grant",
    )
    provider_admission = models.ForeignKey(
        SearchProviderAdmission,
        on_delete=models.PROTECT,
        related_name="execution_grants",
    )
    operation_key = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    capability_id = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    capability_document = models.JSONField()
    capability_hash = models.CharField(max_length=71, validators=[sha256_validator])
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    consumed_by_worker = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
        blank=True,
    )
    status = models.CharField(
        max_length=16,
        choices=SearchExecutionGrantStatus,
        default=SearchExecutionGrantStatus.ISSUED,
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "capability_id"],
                name="market_research_search_grant_capability_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_key"],
                name="market_research_search_grant_operation_uniq",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("issued_at")),
                name="market_research_search_grant_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_search_grant_read_only",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=SearchExecutionGrantStatus.ISSUED,
                        consumed_at__isnull=True,
                        consumed_by_worker="",
                    )
                    | Q(
                        status=SearchExecutionGrantStatus.CONSUMED,
                        consumed_at__isnull=False,
                    )
                    | Q(
                        status=SearchExecutionGrantStatus.CANCELLED,
                        consumed_at__isnull=True,
                        consumed_by_worker="",
                    )
                ),
                name="market_research_search_grant_lifecycle_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_attempt", self.search_attempt)
        errors.update(_related_scope_errors(self, "provider_admission", self.provider_admission))
        errors.update(
            _immutable_errors(
                self,
                (
                    "search_attempt_id",
                    "provider_admission_id",
                    "operation_key",
                    "capability_id",
                    "capability_document",
                    "capability_hash",
                    "issued_at",
                    "expires_at",
                    "customer_side_effects",
                ),
            )
        )
        attempt = self.search_attempt
        if (
            attempt.operation_key != self.operation_key
            or attempt.provider_admission_id != self.provider_admission_id
        ):
            errors["search_attempt"] = "Grant must preserve attempt operation lineage."
        expected_document = {
            "capability_id": self.capability_id,
            "execution_request_hash": attempt.execution_request_hash,
            "expires_at": self.expires_at.isoformat(),
            "operation_key": self.operation_key,
            "organization_id": str(self.organization_id),
            "provider_admission_hash": self.provider_admission.admission_hash,
            "search_attempt_id": str(self.search_attempt_id),
        }
        if self.capability_document != expected_document:
            errors["capability_document"] = "Execution grant document mismatch."
        if canonical_sha256(expected_document) != self.capability_hash:
            errors["capability_hash"] = "Execution grant hash mismatch."
        if (
            attempt.reservation_expires_at is None
            or self.expires_at > attempt.reservation_expires_at
        ):
            errors["expires_at"] = "Grant cannot outlive its search reservation."
        if self.status == SearchExecutionGrantStatus.CONSUMED:
            if self.consumed_at is None or not self.consumed_by_worker:
                errors["consumed_at"] = "Consumed grant requires time and worker identity."
        elif self.consumed_at is not None or self.consumed_by_worker:
            errors["consumed_at"] = "Unconsumed grant cannot carry a consumer."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Search grants cannot authorize writes."
        if errors:
            raise ValidationError(errors)


class SearchNetworkDispatchAuthorization(LiveShadowLedgerModel):
    """Immutable post-intent authority used to build one encrypted request."""

    search_attempt = models.OneToOneField(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="network_dispatch_authorization",
    )
    execution_grant = models.OneToOneField(
        SearchExecutionGrant,
        on_delete=models.PROTECT,
        related_name="network_dispatch_authorization",
    )
    dispatch_intent_audit = models.OneToOneField(
        LiveShadowTenantScopeAudit,
        on_delete=models.PROTECT,
        related_name="network_dispatch_authorization",
    )
    provider_binding = models.ForeignKey(
        "market_research.SearchProviderBinding",
        on_delete=models.PROTECT,
        related_name="network_dispatch_authorizations",
    )
    provider_admission = models.ForeignKey(
        "market_research.SearchProviderAdmission",
        on_delete=models.PROTECT,
        related_name="network_dispatch_authorizations",
    )
    operation_key = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    authorization_ref = models.CharField(
        max_length=180,
        validators=[dispatch_authorization_ref_validator],
    )
    jti = models.UUIDField(unique=True, editable=False)
    authorization_document = models.JSONField()
    authorization_hash = models.CharField(max_length=71, validators=[sha256_validator])
    signer_key_id = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    signer_key_version = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    signing_epoch = models.PositiveBigIntegerField()
    temporal_namespace = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    temporal_workflow_id = models.CharField(
        max_length=256,
        validators=[ledger_identifier_validator],
    )
    temporal_workflow_run_id = models.CharField(
        max_length=256,
        validators=[ledger_identifier_validator],
    )
    temporal_activity_id = models.CharField(
        max_length=256,
        validators=[ledger_identifier_validator],
    )
    temporal_activity_attempt = models.PositiveIntegerField()
    temporal_scheduled_at = models.DateTimeField()
    dispatch_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    network_worker_identity = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    lease_revocation_epoch = models.PositiveBigIntegerField()
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.LIVE),
                name="market_dispatch_auth_live",
            ),
            models.CheckConstraint(
                condition=Q(simulation=False),
                name="market_dispatch_auth_nosim",
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_key"],
                name="market_research_dispatch_auth_operation_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "authorization_ref"],
                name="market_research_dispatch_auth_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    signing_epoch__gte=1,
                    lease_revocation_epoch__gte=1,
                    temporal_activity_attempt__gte=1,
                ),
                name="market_research_dispatch_auth_epochs_positive",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("issued_at")),
                name="market_research_dispatch_auth_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_dispatch_auth_read_only",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "network_worker_identity", "expires_at"],
                name="market_dispatch_auth_wkr_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            tuple(
                field.name
                for field in self._meta.concrete_fields
                if field.name not in {"id", "created_at", "updated_at"}
            ),
        )
        attempt = self.search_attempt
        grant = self.execution_grant
        intent = self.dispatch_intent_audit
        lease = intent.lease
        run = attempt.search_run
        if self._state.adding and (
            attempt.organization_id != self.organization_id
            or attempt.operation_key != self.operation_key
            or attempt.status != SearchAttemptStatus.RESERVED
            or attempt.network_started_at is not None
            or grant.organization_id != self.organization_id
            or grant.search_attempt_id != attempt.id
            or grant.provider_admission_id != self.provider_admission_id
            or grant.operation_key != self.operation_key
            or grant.status != SearchExecutionGrantStatus.ISSUED
            or grant.consumed_at is not None
            or grant.consumed_by_worker
        ):
            errors["search_attempt"] = "Dispatch authorization requires RESERVED/ISSUED state."
        if (
            intent.organization_id != self.organization_id
            or intent.search_attempt_id != attempt.id
            or intent.operation_ref != self.operation_key
            or intent.operation_phase != LiveShadowOperationPhase.ATTEMPT_DISPATCH
            or lease.id != intent.lease_id
            or lease.revocation_epoch != self.lease_revocation_epoch
        ):
            errors["dispatch_intent_audit"] = "Dispatch authorization lacks exact intent lineage."
        if (
            run.provider_binding_id != self.provider_binding_id
            or attempt.provider_admission_id != self.provider_admission_id
            or self.provider_admission.provider_binding_id != self.provider_binding_id
        ):
            errors["provider_binding"] = "Dispatch authorization provider lineage mismatch."
        expected_ref = f"network-dispatch-auth:{self.id}:epoch:{self.signing_epoch}"
        expected_document = search_network_dispatch_authorization_document(self)
        if self.authorization_ref != expected_ref:
            errors["authorization_ref"] = "Dispatch authorization ref is not canonical."
        if self.authorization_document != expected_document:
            errors["authorization_document"] = "Dispatch authorization document mismatch."
        if canonical_sha256(expected_document) != self.authorization_hash:
            errors["authorization_hash"] = "Dispatch authorization hash mismatch."
        if (
            intent.consumed_at > self.issued_at
            or self.temporal_scheduled_at > self.issued_at
            or self.expires_at <= self.issued_at
            or self.expires_at > attempt.reservation_expires_at
            or self.expires_at > grant.expires_at
            or self.expires_at > self.provider_admission.expires_at
            or self.expires_at > lease.expires_at
        ):
            errors["expires_at"] = "Dispatch authorization exceeded frozen authority."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Search dispatch cannot authorize customer writes."
        if errors:
            raise ValidationError(errors)


class SearchNetworkDispatchEnvelopeBinding(LiveShadowLedgerModel):
    """Signed post-transfer binding and the durable pre-I/O START latch."""

    authorization = models.OneToOneField(
        SearchNetworkDispatchAuthorization,
        on_delete=models.PROTECT,
        related_name="envelope_binding",
    )

    search_attempt = models.OneToOneField(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="network_dispatch_envelope",
    )
    execution_grant = models.OneToOneField(
        SearchExecutionGrant,
        on_delete=models.PROTECT,
        related_name="network_dispatch_envelope",
    )
    dispatch_intent_audit = models.OneToOneField(
        LiveShadowTenantScopeAudit,
        on_delete=models.PROTECT,
        related_name="network_dispatch_envelope",
    )
    provider_binding = models.ForeignKey(
        "market_research.SearchProviderBinding",
        on_delete=models.PROTECT,
        related_name="network_dispatch_envelopes",
    )
    provider_admission = models.ForeignKey(
        "market_research.SearchProviderAdmission",
        on_delete=models.PROTECT,
        related_name="network_dispatch_envelopes",
    )
    operation_key = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    binding_ref = models.CharField(
        max_length=180,
        validators=[dispatch_envelope_ref_validator],
    )
    authorization_hash = models.CharField(max_length=71, validators=[sha256_validator])
    capability_token_sha256 = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    binding_document = models.JSONField()
    binding_hash = models.CharField(max_length=71, validators=[sha256_validator])
    signer_key_id = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    signer_key_version = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    signing_epoch = models.PositiveBigIntegerField()
    signature_b64 = models.CharField(
        max_length=88,
        validators=[ed25519_signature_validator],
    )
    request_object_ref = models.CharField(
        max_length=80,
        validators=[transfer_object_ref_validator],
    )
    request_object_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    request_plaintext_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    request_lineage_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    network_worker_identity = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=SearchNetworkDispatchEnvelopeStatus,
        default=SearchNetworkDispatchEnvelopeStatus.ISSUED,
    )
    started_at = models.DateTimeField(null=True, blank=True)
    started_by_workload = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
        blank=True,
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(execution_mode=ExecutionMode.LIVE),
                name="market_dispatch_env_live",
            ),
            models.CheckConstraint(
                condition=Q(simulation=False),
                name="market_dispatch_env_nosim",
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_key"],
                name="market_research_dispatch_env_operation_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "binding_ref"],
                name="market_research_dispatch_env_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(signing_epoch__gte=1),
                name="market_research_dispatch_env_epoch_positive",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("issued_at")),
                name="market_research_dispatch_env_expiry_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_dispatch_env_read_only",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=SearchNetworkDispatchEnvelopeStatus.ISSUED,
                        started_at__isnull=True,
                        started_by_workload="",
                    )
                    | Q(
                        status=SearchNetworkDispatchEnvelopeStatus.STARTED,
                        started_at__isnull=False,
                    )
                    & ~Q(started_by_workload="")
                ),
                name="market_research_dispatch_env_lifecycle_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "network_worker_identity", "expires_at"],
                name="market_dispatch_env_wkr_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _immutable_errors(
            self,
            tuple(
                field.name
                for field in self._meta.concrete_fields
                if field.name
                not in {
                    "id",
                    "created_at",
                    "updated_at",
                    "status",
                    "started_at",
                    "started_by_workload",
                }
            ),
        )
        authorization = self.authorization
        attempt = self.search_attempt
        grant = self.execution_grant
        intent = self.dispatch_intent_audit
        run = attempt.search_run
        lineage_matches = (
            authorization.organization_id == self.organization_id
            and authorization.search_attempt_id == attempt.id
            and authorization.execution_grant_id == grant.id
            and authorization.dispatch_intent_audit_id == intent.id
            and authorization.provider_binding_id == self.provider_binding_id
            and authorization.provider_admission_id == self.provider_admission_id
            and authorization.operation_key == self.operation_key
            and authorization.authorization_hash == self.authorization_hash
            and authorization.signer_key_id == self.signer_key_id
            and authorization.signer_key_version == self.signer_key_version
            and authorization.signing_epoch == self.signing_epoch
            and authorization.network_worker_identity == self.network_worker_identity
        )
        if not lineage_matches:
            errors["authorization"] = "Envelope crossed its dispatch authorization."
        if (
            intent.organization_id != self.organization_id
            or intent.search_attempt_id != attempt.id
            or intent.operation_ref != self.operation_key
            or intent.operation_phase != LiveShadowOperationPhase.ATTEMPT_DISPATCH
        ):
            errors["dispatch_intent_audit"] = "Network dispatch requires one committed intent."
        if (
            run.provider_binding_id != self.provider_binding_id
            or attempt.provider_admission_id != self.provider_admission_id
            or self.provider_admission.provider_binding_id != self.provider_binding_id
        ):
            errors["provider_binding"] = "Network dispatch provider lineage mismatch."
        if self.status == SearchNetworkDispatchEnvelopeStatus.ISSUED:
            state_matches = (
                attempt.status == SearchAttemptStatus.RESERVED
                and attempt.network_started_at is None
                and grant.status == SearchExecutionGrantStatus.ISSUED
                and grant.consumed_at is None
                and not grant.consumed_by_worker
                and self.started_at is None
                and not self.started_by_workload
            )
        else:
            state_matches = (
                attempt.status == SearchAttemptStatus.RUNNING
                and attempt.network_started_at == self.started_at
                and grant.status == SearchExecutionGrantStatus.CONSUMED
                and grant.consumed_at == self.started_at
                and grant.consumed_by_worker == self.started_by_workload
                and self.started_by_workload == self.network_worker_identity
            )
        if not state_matches:
            errors["search_attempt"] = "Envelope lifecycle crossed Attempt/Grant state."
        expected_ref = f"network-dispatch-envelope:{authorization.id}:epoch:{self.signing_epoch}"
        expected_document = search_network_dispatch_binding_document(self)
        if self.binding_ref != expected_ref:
            errors["binding_ref"] = "Envelope binding ref is not canonical."
        if self.binding_document != expected_document:
            errors["binding_document"] = "Envelope binding document mismatch."
        if canonical_sha256(expected_document) != self.binding_hash:
            errors["binding_hash"] = "Envelope binding hash mismatch."
        if (
            self.issued_at != authorization.issued_at
            or self.expires_at != authorization.expires_at
            or self.expires_at > attempt.reservation_expires_at
            or self.expires_at > grant.expires_at
            or self.expires_at > self.provider_admission.expires_at
            or self.expires_at > authorization.expires_at
        ):
            errors["expires_at"] = "Envelope binding exceeded dispatch authorization."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Search dispatch cannot authorize customer writes."
        if self.pk:
            previous_lifecycle = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values("status", "started_at", "started_by_workload")
                .first()
            )
            unchanged_lifecycle = previous_lifecycle is not None and all(
                previous_lifecycle[field_name] == getattr(self, field_name)
                for field_name in ("status", "started_at", "started_by_workload")
            )
            allowed_transition = (
                previous_lifecycle is not None
                and previous_lifecycle["status"] == SearchNetworkDispatchEnvelopeStatus.ISSUED
                and self.status == SearchNetworkDispatchEnvelopeStatus.STARTED
            )
            if (
                previous_lifecycle is not None
                and not unchanged_lifecycle
                and not allowed_transition
            ):
                errors["status"] = "Envelope binding transition is not monotonic."
        if self.status == SearchNetworkDispatchEnvelopeStatus.STARTED:
            if self.started_at is None or not self.started_by_workload:
                errors["started_at"] = "Started dispatch requires time and workload identity."
        elif self.started_at is not None or self.started_by_workload:
            errors["started_at"] = "Unstarted dispatch cannot carry START evidence."
        if errors:
            raise ValidationError(errors)


def search_network_dispatch_authorization_document(
    authorization: SearchNetworkDispatchAuthorization,
) -> dict[str, object]:
    attempt = authorization.search_attempt
    grant = authorization.execution_grant
    intent = authorization.dispatch_intent_audit
    lease = intent.lease
    run = attempt.search_run
    binding = authorization.provider_binding
    return {
        "authorization_id": str(authorization.id),
        "authorization_ref": authorization.authorization_ref,
        "dispatch_intent_audit_id": str(intent.id),
        "dispatch_intent_consumed_at": intent.consumed_at.isoformat(),
        "dispatch_lease_id": str(lease.id),
        "dispatch_nonce": authorization.dispatch_nonce,
        "execution_grant_hash": grant.capability_hash,
        "execution_grant_id": str(grant.id),
        "execution_request_hash": attempt.execution_request_hash,
        "expires_at": authorization.expires_at.isoformat(),
        "initial_status": "CLAIMED",
        "issued_at": authorization.issued_at.isoformat(),
        "jti": str(authorization.jti),
        "lease_revocation_epoch": authorization.lease_revocation_epoch,
        "network_policy_hash": binding.network_policy_hash,
        "network_worker_identity": authorization.network_worker_identity,
        "operation_key": authorization.operation_key,
        "organization_id": str(authorization.organization_id),
        "provider_admission_hash": authorization.provider_admission.admission_hash,
        "provider_admission_id": str(authorization.provider_admission_id),
        "provider_binding_fingerprint": authorization.provider_admission.binding_fingerprint,
        "provider_binding_id": str(authorization.provider_binding_id),
        "provider_capability_hash": binding.capability_hash,
        "provider_id": binding.provider_id,
        "provider_registry_hash": binding.registry_snapshot_hash,
        "provider_version": binding.provider_version,
        "query_hash": attempt.query_hash,
        "request_nonce": attempt.request_nonce,
        "round_ordinal": run.round_number,
        "schema_version": "showra.growth.network-dispatch-authorization.v2",
        "search_attempt_id": str(attempt.id),
        "search_run_id": str(attempt.search_run_id),
        "signer_key_id": authorization.signer_key_id,
        "signer_key_version": authorization.signer_key_version,
        "signing_epoch": authorization.signing_epoch,
        "source_policy_hash": binding.source_policy_hash,
        "source_policy_set_hash": binding.source_policy_set_hash,
        "study_id": str(run.study_id),
        "temporal_activity_attempt": authorization.temporal_activity_attempt,
        "temporal_activity_id": authorization.temporal_activity_id,
        "temporal_namespace": authorization.temporal_namespace,
        "temporal_scheduled_at": authorization.temporal_scheduled_at.isoformat(),
        "temporal_workflow_id": authorization.temporal_workflow_id,
        "temporal_workflow_run_id": authorization.temporal_workflow_run_id,
    }


def search_network_dispatch_binding_document(
    binding: SearchNetworkDispatchEnvelopeBinding,
) -> dict[str, object]:
    authorization = binding.authorization
    return {
        "authorization_hash": authorization.authorization_hash,
        "authorization_id": str(authorization.id),
        "authorization_ref": authorization.authorization_ref,
        "binding_id": str(binding.id),
        "binding_ref": binding.binding_ref,
        "capability_token_sha256": binding.capability_token_sha256,
        "expires_at": binding.expires_at.isoformat(),
        "initial_status": "ISSUED",
        "issued_at": binding.issued_at.isoformat(),
        "jti": str(authorization.jti),
        "network_worker_identity": binding.network_worker_identity,
        "request_lineage_hash": binding.request_lineage_hash,
        "request_object_hash": binding.request_object_hash,
        "request_object_ref": binding.request_object_ref,
        "request_plaintext_hash": binding.request_plaintext_hash,
        "schema_version": "showra.growth.network-dispatch-envelope-binding.v2",
        "signer_key_id": binding.signer_key_id,
        "signer_key_version": binding.signer_key_version,
        "signing_epoch": binding.signing_epoch,
    }


class SearchPageReceipt(LiveShadowLedgerModel):
    search_run = models.ForeignKey(SearchRun, on_delete=models.PROTECT, related_name="pages")
    search_attempt = models.OneToOneField(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="page_receipt",
    )
    page_ordinal = models.PositiveIntegerField()
    request_cursor = models.CharField(max_length=512, null=True, blank=True)
    next_cursor = models.CharField(max_length=512, null=True, blank=True)
    captured_at = models.DateTimeField()
    query_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_response_hash = models.CharField(max_length=71, validators=[sha256_validator])
    result_set_hash = models.CharField(max_length=71, validators=[sha256_validator])
    execution_request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_receipt_payload_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    provider_receipt_hmac = models.CharField(
        max_length=76,
        validators=[hmac_sha256_validator],
    )
    response_receipt_key_id = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    response_receipt_key_version = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    provider_receipt_verified_at = models.DateTimeField()
    receipt_hash = models.CharField(max_length=71, validators=[sha256_validator])
    receipt_document = models.JSONField(default=dict)
    result_page_document = models.JSONField(default=dict)
    candidate_count = models.PositiveIntegerField(default=0)
    raw_hit_count = models.PositiveIntegerField(default=0)
    accepted_hit_count = models.PositiveIntegerField(default=0)
    rejected_hit_count = models.PositiveIntegerField(default=0)
    rejection_reason_counts = models.JSONField(default=list, blank=True)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "search_run", "page_ordinal"],
                name="market_research_unique_page_ordinal",
            ),
        ]
        ordering = ("page_ordinal", "id")

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_run", self.search_run)
        errors.update(_related_scope_errors(self, "search_attempt", self.search_attempt))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        run = self.search_run
        attempt = self.search_attempt
        if (
            attempt.search_run_id != run.id
            or attempt.page_ordinal != self.page_ordinal
            or attempt.status != SearchAttemptStatus.SUCCEEDED
        ):
            errors["search_attempt"] = "Page receipt requires its unique successful attempt."
        if (
            self.query_hash != run.query_hash
            or self.provider_id != run.provider_id
            or self.provider_version != run.provider_version
            or self.source_policy_hash != run.source_policy_hash
        ):
            errors["search_run"] = "Page receipt must preserve the run provider/query lineage."
        receipt_document = {
            "accepted_hit_count": self.accepted_hit_count,
            "candidate_count": self.candidate_count,
            "captured_at": self.captured_at.isoformat(),
            "next_cursor": self.next_cursor,
            "page_ordinal": self.page_ordinal,
            "provider_id": self.provider_id,
            "execution_request_hash": self.execution_request_hash,
            "provider_receipt_hmac": self.provider_receipt_hmac,
            "provider_receipt_payload_hash": self.provider_receipt_payload_hash,
            "provider_receipt_verified_at": self.provider_receipt_verified_at.isoformat(),
            "provider_response_hash": self.provider_response_hash,
            "provider_version": self.provider_version,
            "query_hash": self.query_hash,
            "request_cursor": self.request_cursor,
            "raw_hit_count": self.raw_hit_count,
            "rejected_hit_count": self.rejected_hit_count,
            "rejection_reason_counts": self.rejection_reason_counts,
            "result_set_hash": self.result_set_hash,
            "response_receipt_key_id": self.response_receipt_key_id,
            "response_receipt_key_version": self.response_receipt_key_version,
            "result_page_hash": canonical_sha256(self.result_page_document),
            "search_attempt_id": str(self.search_attempt_id),
            "search_run_id": str(self.search_run_id),
            "source_policy_hash": self.source_policy_hash,
        }
        if attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
            from providers.live_account_discovery_contracts import (
                LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
                LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
                LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
            )

            receipt_document["contract_version"] = (
                LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
                if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                else LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
            )
        if canonical_sha256(receipt_document) != self.receipt_hash:
            errors["receipt_hash"] = "Page receipt hash does not match frozen receipt fields."
        if self.receipt_document != receipt_document:
            errors["receipt_document"] = "Page receipt document mismatch."
        try:
            if attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
                from providers.live_account_discovery_contracts import (
                    LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
                    LiveAccountDiscoveryResultPageV1,
                    LiveAccountDiscoveryResultPageV2,
                )

                result_model = (
                    LiveAccountDiscoveryResultPageV2
                    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                    else LiveAccountDiscoveryResultPageV1
                )
                result_page = result_model.model_validate_json(
                    json.dumps(
                        self.result_page_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            else:
                from providers.live_search_contracts import LiveSearchResultPageV1

                result_page = LiveSearchResultPageV1.model_validate_json(
                    json.dumps(
                        self.result_page_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
        except (TypeError, ValueError):
            errors["result_page_document"] = (
                "Result page does not satisfy the operation/run contract pair."
            )
        else:
            v2_lineage_mismatch = False
            if attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
                from providers.live_account_discovery_contracts import (
                    LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
                )

                if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
                    v2_lineage_mismatch = any(
                        getattr(result_page, field_name) != run.query_document.get(field_name)
                        for field_name in (
                            "query_plan_ref",
                            "query_plan_hash",
                            "query_plan_artifact_ref",
                            "query_plan_artifact_hash",
                            "variant_id",
                        )
                    )
            expected_capability_hash = (
                attempt.execution_request_document.get("provider_capabilities_hash")
                if (
                    attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
                    and run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
                )
                else run.provider_binding.capability_hash
            )
            if (
                result_page.query_id != run.query_document.get("query_id")
                or result_page.provider_id != self.provider_id
                or result_page.search_attempt_ref != str(attempt.id)
                or result_page.provider_binding_ref != str(run.provider_binding_id)
                or result_page.request_nonce != attempt.request_nonce
                or result_page.provider_capabilities_hash != expected_capability_hash
                or result_page.query_hash != self.query_hash
                or result_page.captured_at != self.captured_at
                or result_page.response_receipt_key_id != self.response_receipt_key_id
                or result_page.response_receipt_key_version != self.response_receipt_key_version
                or result_page.next_cursor != self.next_cursor
                or result_page.provider_response_hash != self.provider_response_hash
                or result_page.result_set_hash != self.result_set_hash
                or result_page.provider_receipt_payload_hash != self.provider_receipt_payload_hash
                or result_page.provider_receipt_hmac != self.provider_receipt_hmac
                or result_page.raw_hit_count != self.raw_hit_count
                or result_page.accepted_hit_count != self.accepted_hit_count
                or result_page.rejected_hit_count != self.rejected_hit_count
                or result_page.model_dump(mode="json") != self.result_page_document
                or v2_lineage_mismatch
            ):
                errors["result_page_document"] = (
                    "Result page indexes do not match the frozen versioned DTO."
                )
        if self.candidate_count != self.accepted_hit_count:
            errors["candidate_count"] = "Candidate count must equal accepted hit count."
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            errors["raw_hit_count"] = "Raw hits must equal accepted plus rejected hits."
        if not isinstance(self.rejection_reason_counts, list):
            errors["rejection_reason_counts"] = "Rejection counts must be a frozen list."
        else:
            reason_codes = [
                item.get("reason_code")
                for item in self.rejection_reason_counts
                if isinstance(item, dict)
            ]
            counts = [
                item.get("count") for item in self.rejection_reason_counts if isinstance(item, dict)
            ]
            if (
                len(reason_codes) != len(self.rejection_reason_counts)
                or reason_codes != sorted(reason_codes)
                or len(reason_codes) != len(set(reason_codes))
                or any(not isinstance(value, int) or value < 1 for value in counts)
                or sum(counts) != self.rejected_hit_count
            ):
                errors["rejection_reason_counts"] = "Rejection counts are not canonical."
        if self.execution_request_hash != attempt.execution_request_hash:
            errors["execution_request_hash"] = "Page must bind the exact execution request."
        if (
            self.response_receipt_key_id != run.provider_binding.response_receipt_key_id
            or self.response_receipt_key_version
            != run.provider_binding.response_receipt_key_version
        ):
            errors["response_receipt_key_id"] = (
                "Page receipt key must match the frozen provider binding."
            )
        if self.provider_receipt_verified_at < self.captured_at:
            errors["provider_receipt_verified_at"] = (
                "Provider receipt cannot be verified before page capture."
            )
        if errors:
            raise ValidationError(errors)


class SearchCandidateObservation(LiveShadowLedgerModel):
    search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="candidate_observations",
    )
    page_receipt = models.ForeignKey(
        SearchPageReceipt,
        on_delete=models.PROTECT,
        related_name="candidate_observations",
    )
    provider_candidate_ref = models.CharField(max_length=255)
    source_id = models.CharField(max_length=128)
    legal_name_hint = models.CharField(max_length=500, blank=True)
    jurisdiction_hint = models.CharField(max_length=64, blank=True)
    registration_identifier_hint = models.CharField(max_length=128, blank=True)
    official_domain_hint = models.CharField(max_length=253, blank=True)
    notice_identifier = models.CharField(max_length=255)
    notice_title = models.CharField(max_length=1000)
    buyer_signal_type_hint = models.CharField(max_length=32, choices=BuyerSignalType)
    published_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    sanitized_snippet = models.TextField(blank=True)
    captured_at = models.DateTimeField()
    observation_document = models.JSONField()
    observation_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_ref_documents = models.JSONField(default=list)
    source_ref_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    resolved_identity = models.ForeignKey(
        "LegalEntityIdentity",
        on_delete=models.PROTECT,
        related_name="candidate_observations",
        null=True,
        blank=True,
    )

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "search_run", "provider_candidate_ref"],
                name="market_research_unique_candidate_per_run",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(legal_name_hint="")
                    | ~Q(registration_identifier_hint="")
                    | ~Q(official_domain_hint="")
                ),
                name="market_research_candidate_has_identity_hint",
            ),
            models.CheckConstraint(
                condition=Q(buyer_signal_type_hint__in=BuyerSignalType.values),
                name="market_research_candidate_signal_hint_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__isnull=True)
                    | Q(published_at__isnull=True)
                    | Q(expires_at__gt=models.F("published_at"))
                ),
                name="market_research_candidate_expiry_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_run", self.search_run)
        errors.update(_related_scope_errors(self, "page_receipt", self.page_receipt))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at", "resolved_identity"}
                ),
            )
        )
        if self.page_receipt.search_run_id != self.search_run_id:
            errors["page_receipt"] = "Candidate page must belong to the same search run."
        if self.captured_at != self.page_receipt.captured_at:
            errors["captured_at"] = "Candidate capture time is derived from its page receipt."
        if self.source_id != self.search_run.source_id:
            errors["source_id"] = "Candidate source must match the frozen search source."
        if self.resolved_identity_id:
            errors.update(_related_scope_errors(self, "resolved_identity", self.resolved_identity))
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values_list("resolved_identity_id", flat=True)
                .first()
                if self.pk
                else None
            )
            if stored is not None and stored != self.resolved_identity_id:
                errors["resolved_identity"] = "Candidate identity resolution is write-once."
        if not any(
            (self.legal_name_hint, self.registration_identifier_hint, self.official_domain_hint)
        ):
            errors["legal_name_hint"] = "Candidate must contain a legal-entity identity hint."
        if not isinstance(self.observation_document, dict) or not self.observation_document:
            errors["observation_document"] = "Observation must be a non-empty JSON object."
        elif canonical_sha256(self.observation_document) != self.observation_hash:
            errors["observation_hash"] = "Observation hash does not match its document."
        expected_observation = {
            "buyer_signal_type_hint": self.buyer_signal_type_hint,
            "candidate_ref": self.provider_candidate_ref,
            "expires_at": (
                self.expires_at.isoformat().replace("+00:00", "Z") if self.expires_at else None
            ),
            "jurisdiction_hint": self.jurisdiction_hint or None,
            "legal_name_hint": self.legal_name_hint or None,
            "notice_identifier": self.notice_identifier,
            "notice_title": self.notice_title,
            "official_domain_hint": self.official_domain_hint or None,
            "published_at": (
                self.published_at.isoformat().replace("+00:00", "Z") if self.published_at else None
            ),
            "registration_identifier_hint": self.registration_identifier_hint or None,
            "sanitized_snippet": self.sanitized_snippet or None,
            "simulation": False,
            "source_id": self.source_id,
            "source_refs": self.source_ref_documents,
        }
        if self.observation_document != expected_observation:
            errors["observation_document"] = "Observation indexes do not match frozen content."
        try:
            if (
                self.page_receipt.search_attempt.operation_kind
                == SearchOperationKind.ACCOUNT_DISCOVERY
            ):
                from providers.live_account_discovery_contracts import (
                    LiveAccountDiscoveryCandidateObservationV1,
                )

                observation = LiveAccountDiscoveryCandidateObservationV1.model_validate_json(
                    json.dumps(
                        self.observation_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            else:
                from providers.live_search_contracts import LiveSearchCandidateObservationV1

                observation = LiveSearchCandidateObservationV1.model_validate_json(
                    json.dumps(
                        self.observation_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
        except (TypeError, ValueError):
            errors["observation_document"] = (
                "Observation does not satisfy the complete frozen V1 DTO."
            )
        else:
            if any(
                source_ref.captured_at > self.page_receipt.captured_at
                for source_ref in observation.source_refs
            ):
                errors["captured_at"] = "Candidate source metadata postdates its page receipt."
            frozen_page_observations = self.page_receipt.result_page_document.get(
                "observations",
                [],
            )
            exact_matches = [
                item
                for item in frozen_page_observations
                if isinstance(item, dict) and item.get("candidate_ref") == observation.candidate_ref
            ]
            if exact_matches != [self.observation_document]:
                errors["page_receipt"] = (
                    "Candidate must exactly match one accepted observation on its page receipt."
                )
        if not isinstance(self.source_ref_documents, list) or not self.source_ref_documents:
            errors["source_ref_documents"] = "Candidate must freeze exact source references."
        elif (
            canonical_sha256({"source_refs": self.source_ref_documents}) != self.source_ref_set_hash
        ):
            errors["source_ref_set_hash"] = "Source reference set hash does not match."
        if (
            self.expires_at is not None
            and self.published_at is not None
            and self.expires_at <= self.published_at
        ):
            errors["expires_at"] = "Candidate expiry must be after publication."
        if errors:
            raise ValidationError(errors)


class SourceFetchAttempt(LiveShadowLedgerModel):
    """One exact-operation source-fetch attempt against a frozen source ref.

    Mirrors ``SearchAttempt`` under the live-source-fetch contract: a
    reservation is issued against an admitted fetch-capable provider binding,
    the attempt is begun before any network I/O, and a successful commit
    persists a fetch-verified ``SourceEvidenceSnapshot`` plus the signed
    staged-result references.  Non-production attempts (no operation key) are
    conformance shapes only and must stay without ledger settlement.
    """

    search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="source_fetch_attempts",
    )
    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="source_fetch_attempts",
    )
    fetch_provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="source_fetch_attempts",
    )
    provider_admission = models.ForeignKey(
        SearchProviderAdmission,
        on_delete=models.PROTECT,
        related_name="source_fetch_attempts",
        null=True,
        blank=True,
    )
    source_fetch_intent_ref = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    source_ref = models.CharField(max_length=255)
    source_document_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_locator_capability_ref = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    source_locator_capability_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    operation_key = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
        null=True,
        blank=True,
    )
    attempt_ordinal = models.PositiveSmallIntegerField()
    reserved_cost_micros = models.PositiveBigIntegerField()
    charged_cost_micros = models.PositiveBigIntegerField(default=0)
    request_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    reservation_document = models.JSONField(default=dict)
    reservation_hash = models.CharField(max_length=71, validators=[sha256_validator])
    execution_request_document = models.JSONField(default=dict)
    execution_request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField(null=True, blank=True)
    network_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    ledger_completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    staged_result_ref = models.CharField(
        max_length=180,
        blank=True,
        validators=[ledger_identifier_validator],
    )
    staged_result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_payload_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "operation_key"],
                condition=Q(operation_key__isnull=False),
                name="market_research_source_fetch_operation_key_uniq",
            ),
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "search_run",
                    "source_fetch_intent_ref",
                    "attempt_ordinal",
                ],
                name="market_research_source_fetch_intent_ordinal_uniq",
            ),
            models.UniqueConstraint(
                fields=["organization", "search_run", "source_fetch_intent_ref"],
                condition=Q(status=SearchAttemptStatus.SUCCEEDED),
                name="market_research_one_success_source_fetch_intent",
            ),
            models.CheckConstraint(
                condition=Q(attempt_ordinal__gte=1),
                name="market_research_source_fetch_ordinal_positive",
            ),
            models.CheckConstraint(
                condition=Q(status__in=SearchAttemptStatus.values),
                name="market_research_source_fetch_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_source_fetch_read_only",
            ),
            models.CheckConstraint(
                condition=Q(charged_cost_micros__lte=models.F("reserved_cost_micros")),
                name="market_research_source_fetch_charge_bounded",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        operation_key__isnull=True,
                        provider_admission__isnull=True,
                        reservation_expires_at__isnull=True,
                        ledger_completed_at__isnull=True,
                    )
                    | (
                        Q(
                            operation_key__isnull=False,
                            provider_admission__isnull=False,
                            reservation_expires_at__isnull=False,
                        )
                        & Q(reservation_expires_at__gt=models.F("reserved_at"))
                        & (
                            Q(
                                status__in=[
                                    SearchAttemptStatus.RESERVED,
                                    SearchAttemptStatus.RUNNING,
                                ],
                                ledger_completed_at__isnull=True,
                            )
                            | Q(
                                status__in=[
                                    SearchAttemptStatus.SUCCEEDED,
                                    SearchAttemptStatus.FAILED_RETRYABLE,
                                    SearchAttemptStatus.FAILED_TERMINAL,
                                    SearchAttemptStatus.AMBIGUOUS,
                                    SearchAttemptStatus.CANCELLED,
                                ],
                                ledger_completed_at__isnull=False,
                            )
                        )
                    )
                ),
                name="market_research_source_fetch_production_lineage_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status=SearchAttemptStatus.RESERVED,
                        network_started_at__isnull=True,
                        completed_at__isnull=True,
                        charged_cost_micros=0,
                        error_code="",
                    )
                    | Q(
                        status=SearchAttemptStatus.RUNNING,
                        network_started_at__isnull=False,
                        completed_at__isnull=True,
                        charged_cost_micros=0,
                        error_code="",
                    )
                    | Q(
                        status=SearchAttemptStatus.SUCCEEDED,
                        network_started_at__isnull=False,
                        completed_at__isnull=False,
                        error_code="",
                        staged_result_ref__gt="",
                    )
                    | Q(
                        status__in=[
                            SearchAttemptStatus.FAILED_RETRYABLE,
                            SearchAttemptStatus.FAILED_TERMINAL,
                        ],
                        completed_at__isnull=False,
                    )
                    | Q(
                        status=SearchAttemptStatus.AMBIGUOUS,
                        network_started_at__isnull=False,
                        completed_at__isnull=False,
                    )
                    | Q(
                        status=SearchAttemptStatus.CANCELLED,
                        network_started_at__isnull=True,
                        completed_at__isnull=False,
                        charged_cost_micros=0,
                    )
                ),
                name="market_research_source_fetch_lifecycle_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "search_run", "status"],
                name="market_src_fetch_run_st_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_run", self.search_run)
        errors.update(
            _related_scope_errors(self, "candidate_observation", self.candidate_observation)
        )
        errors.update(
            _related_scope_errors(self, "fetch_provider_binding", self.fetch_provider_binding)
        )
        if self.provider_admission_id is not None:
            errors.update(
                _related_scope_errors(
                    self,
                    "provider_admission",
                    self.provider_admission,
                )
            )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "status",
                        "error_code",
                        "charged_cost_micros",
                        "network_started_at",
                        "completed_at",
                        "ledger_completed_at",
                        "staged_result_ref",
                        "staged_result_hash",
                        "provider_receipt_payload_hash",
                    }
                ),
            )
        )
        run = self.search_run
        candidate = self.candidate_observation
        binding = self.fetch_provider_binding
        if candidate.search_run_id != run.id:
            errors["candidate_observation"] = "Fetch candidate must belong to the same search run."
        if binding.organization_id != self.organization_id or not binding.supports_fetch:
            errors["fetch_provider_binding"] = (
                "Fetch provider binding must be admitted for source fetch."
            )
        if self.operation_key is not None:
            if self.provider_admission_id is None:
                errors["provider_admission"] = (
                    "Production source-fetch attempts require an issued admission."
                )
            elif self.provider_admission.provider_binding_id != self.fetch_provider_binding_id:
                errors["provider_admission"] = (
                    "Source-fetch admission must belong to the fetch provider binding."
                )
        frozen_refs = {
            item.get("source_ref"): item
            for item in candidate.source_ref_documents
            if isinstance(item, dict) and isinstance(item.get("source_ref"), str)
        }
        frozen_ref = frozen_refs.get(self.source_ref)
        if frozen_ref is None:
            errors["source_ref"] = "Fetch source ref must be frozen on the candidate."
        else:
            try:
                from providers.live_account_discovery_contracts import (
                    LiveAccountDiscoverySourceRefV1,
                )
                from providers.live_search_contracts import LiveSearchSourceRefV1

                source_ref_type = (
                    LiveAccountDiscoverySourceRefV1
                    if candidate.page_receipt.search_attempt.operation_kind
                    == SearchOperationKind.ACCOUNT_DISCOVERY
                    else LiveSearchSourceRefV1
                )
                parsed_ref = source_ref_type.model_validate_json(
                    json.dumps(frozen_ref, ensure_ascii=False, allow_nan=False, sort_keys=True)
                )
            except (TypeError, ValueError):
                errors["source_ref"] = "Frozen source ref does not satisfy the V1 DTO."
            else:
                if (
                    parsed_ref.source_id != binding.source_id
                    or parsed_ref.authorization_basis.value != binding.authorization_basis
                    or parsed_ref.access_method.value != binding.access_method
                    or parsed_ref.terms_content_hash
                    != binding.source_policy_document.get("terms_content_hash")
                ):
                    errors["source_ref"] = (
                        "Fetch source ref must preserve the provider binding lineage."
                    )
                expected_document_hash = canonical_sha256(
                    {
                        "document_id": parsed_ref.document_id,
                        "source_id": parsed_ref.source_id,
                        "source_policy_hash": binding.source_policy_hash,
                        "source_ref": parsed_ref.source_ref,
                        "source_uri": parsed_ref.source_uri,
                    }
                )
                if self.source_document_hash != expected_document_hash:
                    errors["source_document_hash"] = (
                        "Source document hash must freeze the exact source ref."
                    )
        reservation_document = {
            "attempt_ordinal": self.attempt_ordinal,
            "fetch_provider_binding_id": str(self.fetch_provider_binding_id),
            "provider_admission_id": (
                str(self.provider_admission_id) if self.provider_admission_id else None
            ),
            "request_nonce": self.request_nonce,
            "reservation_key": self.operation_key or f"conformance:{self.id}",
            "reserved_at": self.reserved_at.isoformat(),
            "reserved_cost_micros": self.reserved_cost_micros,
            "search_run_id": str(self.search_run_id),
            "source_document_hash": self.source_document_hash,
            "source_fetch_intent_ref": self.source_fetch_intent_ref,
            "source_locator_capability_hash": self.source_locator_capability_hash,
            "source_locator_capability_ref": self.source_locator_capability_ref,
            "source_ref": self.source_ref,
        }
        if self.reservation_document != reservation_document:
            errors["reservation_document"] = "Source-fetch reservation document mismatch."
        if canonical_sha256(reservation_document) != self.reservation_hash:
            errors["reservation_hash"] = "Source-fetch reservation hash mismatch."
        if not isinstance(self.execution_request_document, dict):
            errors["execution_request_document"] = "Execution request must be a JSON object."
        elif canonical_sha256(self.execution_request_document) != self.execution_request_hash:
            errors["execution_request_hash"] = "Source-fetch execution request hash mismatch."
        else:
            try:
                from providers.live_source_fetch_contracts import SourceFetchRequestV1

                execution_request = SourceFetchRequestV1.model_validate_json(
                    json.dumps(
                        self.execution_request_document,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            except (TypeError, ValueError):
                errors["execution_request_document"] = (
                    "Execution request does not satisfy the frozen V1 DTO."
                )
            else:
                if (
                    execution_request.fetch_attempt_ref != str(self.id)
                    or execution_request.provider_binding_ref != str(binding.id)
                    or execution_request.source_ref != self.source_ref
                    or execution_request.origin_source_id != binding.source_id
                    or execution_request.discovery_source_id != run.source_id
                    or execution_request.purpose != "buyer-evidence-research"
                ):
                    errors["execution_request_document"] = (
                        "Execution request does not preserve attempt/run/binding lineage."
                    )
        if self.charged_cost_micros > self.reserved_cost_micros:
            errors["charged_cost_micros"] = "Source-fetch charge exceeds worst-case reservation."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Source-fetch attempts cannot cause customer writes."
        if self.status == SearchAttemptStatus.RESERVED:
            if any((self.network_started_at, self.completed_at)):
                errors["status"] = "Reserved source-fetch attempts cannot have network timestamps."
        elif self.status == SearchAttemptStatus.RUNNING:
            if self.network_started_at is None or self.completed_at is not None:
                errors["status"] = (
                    "Running source-fetch attempts require only a network start timestamp."
                )
        elif self.completed_at is None:
            errors["completed_at"] = "Terminal source-fetch attempts require a completion time."
        if self.operation_key is not None:
            terminal = self.status not in {
                SearchAttemptStatus.RESERVED,
                SearchAttemptStatus.RUNNING,
            }
            if terminal != (self.ledger_completed_at is not None):
                errors["ledger_completed_at"] = (
                    "Production terminal state requires a database completion timestamp."
                )
        if self.status == SearchAttemptStatus.SUCCEEDED:
            if not self.staged_result_ref or not self.staged_result_hash:
                errors["staged_result_ref"] = (
                    "Successful source-fetch attempts must freeze their staged result."
                )
            try:
                evidence_snapshot = self.source_evidence_snapshot
            except SourceEvidenceSnapshot.DoesNotExist:
                evidence_snapshot = None
            if evidence_snapshot is None:
                errors["source_evidence_snapshot"] = (
                    "Successful source-fetch attempts require a verified evidence snapshot."
                )
        if errors:
            raise ValidationError(errors)


def canonical_source_fetch_v2_authority_pin_document(
    *,
    source_fetch_attempt_id: uuid.UUID,
    fetch_provider_binding_id: uuid.UUID,
    reservation_hash: str,
    execution_request_hash: str,
    registry_snapshot_hash: str,
    provider_capabilities_hash: str,
    provider_config_hash: str,
    source_fetch_policy_set_hash: str,
    source_fetch_admission_set_hash: str,
    source_fetch_admission_hash: str,
    source_fetch_admission_payload_hash: str,
    source_fetch_admission_ref: str,
) -> dict[str, str]:
    return {
        "schema_version": "showra.growth.canonical-source-fetch-v2-authority-pin.v1",
        "source_fetch_attempt_ref": str(source_fetch_attempt_id),
        "fetch_provider_binding_ref": str(fetch_provider_binding_id),
        "reservation_hash": reservation_hash,
        "execution_request_hash": execution_request_hash,
        "registry_snapshot_hash": registry_snapshot_hash,
        "provider_capabilities_hash": provider_capabilities_hash,
        "provider_config_hash": provider_config_hash,
        "source_fetch_policy_set_hash": source_fetch_policy_set_hash,
        "source_fetch_admission_set_hash": source_fetch_admission_set_hash,
        "source_fetch_admission_hash": source_fetch_admission_hash,
        "source_fetch_admission_payload_hash": source_fetch_admission_payload_hash,
        "source_fetch_admission_ref": source_fetch_admission_ref,
    }


class CanonicalSourceFetchV2AuthorityPin(LiveShadowLedgerModel):
    """Immutable pre-I/O pin for one independently admitted V2 fetcher."""

    source_fetch_attempt = models.OneToOneField(
        SourceFetchAttempt,
        on_delete=models.PROTECT,
        related_name="canonical_v2_authority_pin",
    )
    fetch_provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="canonical_v2_source_fetch_authority_pins",
    )
    registry_snapshot_document = models.JSONField()
    registry_snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_config_document = models.JSONField()
    provider_capabilities_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_fetch_admission_document = models.JSONField()
    source_fetch_admission_hash = models.CharField(max_length=71, validators=[sha256_validator])
    authority_pin_document = models.JSONField()
    authority_pin_hash = models.CharField(max_length=71, validators=[sha256_validator])
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(customer_side_effects=False, customer_write_operations=False),
                name="market_research_canonical_fetch_v2_pin_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "source_fetch_attempt",
            self.source_fetch_attempt,
        )
        errors.update(
            _related_scope_errors(
                self,
                "fetch_provider_binding",
                self.fetch_provider_binding,
            )
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        attempt = self.source_fetch_attempt
        binding = self.fetch_provider_binding
        if (
            attempt.fetch_provider_binding_id != binding.id
            or attempt.operation_key is None
            or attempt.provider_admission_id is None
        ):
            errors["source_fetch_attempt"] = (
                "V2 authority pin requires one production-shaped fetch attempt."
            )
        from providers.contracts import ProviderKind
        from providers.live_source_fetch_contracts import (
            SourceFetchProviderConfigV2,
            SourcePolicyState,
        )
        from providers.registry import (
            ProviderRegistrySnapshot,
            RegistryPurpose,
            SourceFetchAdmissionRecordV1,
        )

        registry = config = admission = None
        try:
            registry = ProviderRegistrySnapshot.model_validate_json(
                json.dumps(self.registry_snapshot_document),
                strict=False,
            )
        except (AttributeError, TypeError, ValueError) as error:
            error_path = getattr(error, "errors", lambda **_kwargs: [])(
                include_input=False,
                include_url=False,
            )
            errors["registry_snapshot_document"] = (
                "V2 registry snapshot failed its strict contract at "
                f"{error_path[0].get('loc') if error_path else 'boundary'}."
            )
        try:
            config = SourceFetchProviderConfigV2.model_validate_json(
                json.dumps(self.provider_config_document),
                strict=False,
            )
        except (AttributeError, TypeError, ValueError) as error:
            error_path = getattr(error, "errors", lambda **_kwargs: [])(
                include_input=False,
                include_url=False,
            )
            errors["provider_config_document"] = (
                "V2 Provider config failed its strict contract at "
                f"{error_path[0].get('loc') if error_path else 'boundary'}."
            )
        try:
            admission = SourceFetchAdmissionRecordV1.model_validate_json(
                json.dumps(self.source_fetch_admission_document),
                strict=False,
            )
        except (AttributeError, TypeError, ValueError) as error:
            error_path = getattr(error, "errors", lambda **_kwargs: [])(
                include_input=False,
                include_url=False,
            )
            errors["source_fetch_admission_document"] = (
                "V2 source-fetch admission failed its strict contract at "
                f"{error_path[0].get('loc') if error_path else 'boundary'}."
            )
        if registry is not None and config is not None and admission is not None:
            registry_hash_document = {
                "execution_mode": registry.execution_mode.value,
                "live_send_enabled": registry.live_send_enabled,
                "sealed": registry.sealed,
                "registrations": [item.model_dump(mode="json") for item in registry.registrations],
                "registry_purpose": registry.registry_purpose.value,
                "source_policy_set_hash": registry.source_policy_set_hash,
                "source_fetch_policy_set_hash": registry.source_fetch_policy_set_hash,
                "source_fetch_admission_set_hash": (registry.source_fetch_admission_set_hash),
                "network_policy_hash": registry.network_policy_hash,
            }
            config_document = config.model_dump(mode="json")
            admission_document = admission.model_dump(mode="json")
            provider_capabilities_hash = canonical_sha256(config_document)
            admission_hash = canonical_sha256(admission_document)
            fetch_registrations = tuple(
                item
                for item in registry.registrations
                if item.provider_kind is ProviderKind.SOURCE_FETCH
            )
            expected_fetch_policy_hash = canonical_sha256(
                [
                    {
                        "provider_id": config.provider_id,
                        "provider_version": config.provider_version,
                        "origin_source_id": config.origin_source_id,
                        "terms_content_hash": config.terms_content_hash,
                        "source_policy_version": config.source_policy_version,
                        "source_policy_hash": config.source_policy_hash,
                        "network_policy_version": config.network_policy_version,
                        "network_policy_hash": config.network_policy_hash,
                        "policy_state": config.policy_state.value,
                    }
                ]
            )
            expected_admission_set_hash = canonical_sha256([admission_document])
        else:
            provider_capabilities_hash = admission_hash = ""
            fetch_registrations = ()
            expected_fetch_policy_hash = expected_admission_set_hash = ""
        if registry is not None and config is not None and admission is not None:
            if (
                not registry.sealed
                or registry.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
                or registry.execution_mode.value != ExecutionMode.LIVE
                or registry.live_send_enabled
                or canonical_sha256(registry_hash_document) != registry.content_hash
                or registry.model_dump(mode="json") != self.registry_snapshot_document
                or registry.content_hash != self.registry_snapshot_hash
                or registry.network_policy_hash != binding.network_policy_hash
                or len(fetch_registrations) != 1
                or fetch_registrations[0].provider_id != config.provider_id
                or fetch_registrations[0].provider_version != config.provider_version
                or fetch_registrations[0].capabilities_hash != provider_capabilities_hash
                or self.provider_capabilities_hash != provider_capabilities_hash
                or config_document != self.provider_config_document
                or self.source_fetch_admission_hash != admission_hash
                or admission_document != self.source_fetch_admission_document
                or registry.source_fetch_policy_set_hash != expected_fetch_policy_hash
                or registry.source_fetch_admission_set_hash != expected_admission_set_hash
                or config.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN
                or config.customer_side_effects
                or config.provider_id != binding.provider_id
                or config.provider_version != binding.provider_version
                or config.origin_source_id != binding.source_id
                or config.source_policy_version != binding.source_policy_version
                or config.source_policy_hash != binding.source_policy_hash
                or config.network_policy_hash != binding.network_policy_hash
                or config.receipt_key_id != binding.response_receipt_key_id
                or config.receipt_key_version != binding.response_receipt_key_version
                or config.redaction_policy_version != binding.redaction_policy_version
                or admission.provider_id != config.provider_id
                or admission.provider_version != config.provider_version
                or admission.origin_source_id != config.origin_source_id
                or admission.provider_config_hash != config.config_hash
                or admission.source_policy_hash != config.source_policy_hash
                or admission.network_policy_hash != config.network_policy_hash
                or not admission.admitted_at <= attempt.reserved_at < admission.expires_at
            ):
                errors["registry_snapshot_document"] = (
                    "V2 registry, admission, Provider, and binding are not exact."
                )
            expected_pin = canonical_source_fetch_v2_authority_pin_document(
                source_fetch_attempt_id=attempt.id,
                fetch_provider_binding_id=binding.id,
                reservation_hash=attempt.reservation_hash,
                execution_request_hash=attempt.execution_request_hash,
                registry_snapshot_hash=registry.content_hash,
                provider_capabilities_hash=provider_capabilities_hash,
                provider_config_hash=config.config_hash,
                source_fetch_policy_set_hash=expected_fetch_policy_hash,
                source_fetch_admission_set_hash=expected_admission_set_hash,
                source_fetch_admission_hash=admission_hash,
                source_fetch_admission_payload_hash=admission.payload_hash,
                source_fetch_admission_ref=admission.admission_ref,
            )
            if (
                self.authority_pin_document != expected_pin
                or canonical_sha256(expected_pin) != self.authority_pin_hash
            ):
                errors["authority_pin_hash"] = "V2 authority pin hash mismatch."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "V2 fetch authority is read-only."
        if errors:
            raise ValidationError(errors)


class CninfoIssuerProfileAttempt(LiveShadowLedgerModel):
    """Dedicated preclaim/receipt ledger for one CNInfo issuer-profile read."""

    parent_search_attempt = models.ForeignKey(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="cninfo_issuer_profile_attempts",
    )
    search_provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="cninfo_issuer_profile_attempts",
    )
    provider_admission = models.ForeignKey(
        SearchProviderAdmission,
        on_delete=models.PROTECT,
        related_name="cninfo_issuer_profile_attempts",
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    target_ref = models.CharField(max_length=180, validators=[ledger_identifier_validator])
    target_hash = models.CharField(max_length=71, validators=[sha256_validator])
    canonical_candidate_ref = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    security_code = models.CharField(max_length=16)
    cninfo_organization_id = models.CharField(max_length=32)
    issuer_name_hint = models.CharField(max_length=80)
    geographic_regions = models.JSONField()
    request_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    request_document = models.JSONField()
    request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField()
    network_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_payload_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_verified = models.BooleanField(default=False)
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["parent_search_attempt", "target_ref"],
                name="market_research_cninfo_profile_target_once",
            ),
            models.CheckConstraint(
                condition=Q(reservation_expires_at__gt=models.F("reserved_at")),
                name="market_research_cninfo_profile_reservation_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False, customer_write_operations=False),
                name="market_research_cninfo_profile_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "parent_search_attempt",
            self.parent_search_attempt,
        )
        errors.update(
            _related_scope_errors(
                self,
                "search_provider_binding",
                self.search_provider_binding,
            )
        )
        errors.update(
            _related_scope_errors(
                self,
                "provider_admission",
                self.provider_admission,
            )
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "network_started_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "result_document",
                        "result_hash",
                        "provider_receipt_payload_hash",
                        "provider_receipt_verified",
                    }
                ),
            )
        )
        parent = self.parent_search_attempt
        binding = self.search_provider_binding
        admission = self.provider_admission
        if (
            parent.search_run.provider_binding_id != binding.id
            or parent.provider_admission_id != admission.id
            or admission.provider_binding_id != binding.id
            or parent.operation_key is None
            or parent.status not in {SearchAttemptStatus.RUNNING, SearchAttemptStatus.SUCCEEDED}
        ):
            errors["parent_search_attempt"] = (
                "Issuer profile must remain inside one production Search authority."
            )
        expected_request = {
            "contract_version": "cninfo-issuer-profile-execution-v1",
            "profile_attempt_ref": str(self.id),
            "parent_search_attempt_ref": str(parent.id),
            "provider_binding_ref": str(binding.id),
            "target_ref": self.target_ref,
            "target_hash": self.target_hash,
            "canonical_candidate_ref": self.canonical_candidate_ref,
            "security_code": self.security_code,
            "cninfo_organization_id": self.cninfo_organization_id,
            "issuer_name_hint": self.issuer_name_hint,
            "geographic_regions": self.geographic_regions,
            "request_nonce": self.request_nonce,
        }
        if (
            self.request_document != expected_request
            or canonical_sha256(expected_request) != self.request_hash
        ):
            errors["request_hash"] = "Issuer-profile request hash mismatch."
        if (
            not re.fullmatch(r"[A-Za-z0-9]{1,16}", self.security_code)
            or not re.fullmatch(
                r"[A-Za-z0-9]{1,32}",
                self.cninfo_organization_id,
            )
            or not self.issuer_name_hint.strip()
            or not isinstance(self.geographic_regions, list)
            or not self.geographic_regions
            or len(self.geographic_regions) > 16
            or any(
                not isinstance(region, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", region) is None
                for region in self.geographic_regions
            )
            or len(self.geographic_regions) != len(set(self.geographic_regions))
        ):
            errors["security_code"] = "Issuer-profile identifiers are invalid."
        if self.reservation_expires_at <= self.reserved_at:
            errors["reservation_expires_at"] = (
                "Issuer-profile reservation must have positive lifetime."
            )
        if self.status == SearchAttemptStatus.RESERVED:
            if self.network_started_at is not None or self.completed_at is not None:
                errors["status"] = "Reserved profile attempts have no network timestamps."
        elif self.status == SearchAttemptStatus.RUNNING:
            if self.network_started_at is None or self.completed_at is not None:
                errors["status"] = "Running profile attempts require only START."
        elif self.status == SearchAttemptStatus.SUCCEEDED:
            if (
                self.network_started_at is None
                or self.completed_at is None
                or not self.result_document
                or not self.result_hash
                or not self.provider_receipt_payload_hash
                or not self.provider_receipt_verified
                or canonical_sha256(self.result_document) != self.result_hash
            ):
                errors["status"] = "Successful profile attempts require a verified receipt."
        elif self.status in {
            SearchAttemptStatus.FAILED_RETRYABLE,
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.AMBIGUOUS,
            SearchAttemptStatus.CANCELLED,
        }:
            if self.completed_at is None or not self.error_code:
                errors["status"] = "Terminal profile failures require a reason and time."
        else:
            errors["status"] = "Issuer-profile status is invalid."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "Issuer-profile reads cannot write upstream."
        if errors:
            raise ValidationError(errors)


class JiangsuOfficialRegistryAttempt(LiveShadowLedgerModel):
    """Private preclaim/receipt ledger for one exact Jiangsu UCC lookup."""

    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="jiangsu_registry_attempts",
    )
    issuer_profile_attempt = models.ForeignKey(
        CninfoIssuerProfileAttempt,
        on_delete=models.PROTECT,
        related_name="jiangsu_registry_attempts",
    )
    identifier_lookup_attempt = models.ForeignKey(
        "JiangsuRegistryIdentifierDiscoveryAttempt",
        on_delete=models.PROTECT,
        related_name="exact_pair_registry_attempts",
        null=True,
        blank=True,
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    authority_ref = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    authority_document = models.JSONField()
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    provider_config_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    network_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    receipt_key_id = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    receipt_key_version = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    legal_name = models.CharField(max_length=200)
    registration_identifier = models.CharField(max_length=18)
    jurisdiction = models.CharField(max_length=16, default="CN-JS", editable=False)
    request_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    request_document = models.JSONField()
    request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField()
    network_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    registry_document_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_payload_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_verified = models.BooleanField(default=False)
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["candidate_observation", "registration_identifier"],
                name="market_research_jiangsu_registry_candidate_uscc_once",
            ),
            models.CheckConstraint(
                condition=Q(reservation_expires_at__gt=models.F("reserved_at")),
                name="market_research_jiangsu_registry_reservation_valid",
            ),
            models.CheckConstraint(
                condition=Q(jurisdiction="CN-JS"),
                name="market_research_jiangsu_registry_jurisdiction_exact",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False, customer_write_operations=False),
                name="market_research_jiangsu_registry_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "candidate_observation",
            self.candidate_observation,
        )
        errors.update(
            _related_scope_errors(
                self,
                "issuer_profile_attempt",
                self.issuer_profile_attempt,
            )
        )
        if self.identifier_lookup_attempt_id is not None:
            errors.update(
                _related_scope_errors(
                    self,
                    "identifier_lookup_attempt",
                    self.identifier_lookup_attempt,
                )
            )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "network_started_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "result_document",
                        "result_hash",
                        "registry_document_hash",
                        "provider_receipt_payload_hash",
                        "provider_receipt_verified",
                    }
                ),
            )
        )
        from providers.jiangsu_official_registry import (
            JiangsuOfficialRegistryRequestV1,
            JiangsuOfficialRegistryResultV1,
        )
        from providers.jiangsu_official_registry_authority import (
            JiangsuOfficialRegistryAuthorityV1,
        )

        authority = request = result = None
        try:
            authority = JiangsuOfficialRegistryAuthorityV1.model_validate_json(
                json.dumps(self.authority_document, ensure_ascii=False)
            )
            request = JiangsuOfficialRegistryRequestV1.model_validate_json(
                json.dumps(self.request_document, ensure_ascii=False)
            )
        except (TypeError, ValueError):
            errors["request_document"] = "Jiangsu registry authority/request is invalid."
        if authority is not None and (
            authority.model_dump(mode="json") != self.authority_document
            or authority.authority_ref != self.authority_ref
            or authority.authority_hash != self.authority_hash
            or authority.provider_id != self.provider_id
            or authority.provider_version != self.provider_version
            or authority.source_id != self.source_id
            or authority.provider_config_hash != self.provider_config_hash
            or authority.source_policy_hash != self.source_policy_hash
            or authority.network_policy_hash != self.network_policy_hash
            or authority.receipt_key_id != self.receipt_key_id
            or authority.receipt_key_version != self.receipt_key_version
            or authority.jurisdiction != self.jurisdiction
            or not authority.admitted_at <= self.reserved_at < authority.expires_at
            or self.reservation_expires_at > authority.expires_at
        ):
            errors["authority_hash"] = "Jiangsu registry authority lineage mismatch."
        if request is not None and (
            request.model_dump(mode="json") != self.request_document
            or canonical_sha256(self.request_document) != self.request_hash
            or request.registry_attempt_ref != str(self.id)
            or request.provider_binding_ref != self.authority_ref
            or request.legal_name != self.legal_name
            or request.registration_identifier != self.registration_identifier
            or request.jurisdiction != self.jurisdiction
            or request.request_nonce != self.request_nonce
        ):
            errors["request_hash"] = "Jiangsu registry request hash mismatch."
        profile = self.issuer_profile_attempt
        candidate = self.candidate_observation
        profile_result = None
        try:
            from market_research.cninfo_issuer_profile_exact_operation import (
                load_committed_cninfo_issuer_profile_evidence_v1,
            )

            profile_result = load_committed_cninfo_issuer_profile_evidence_v1(
                organization_id=self.organization_id,
                profile_attempt_id=profile.id,
                candidate_observation_id=candidate.id,
            ).result
        except Exception:
            errors["issuer_profile_attempt"] = (
                "Jiangsu registry must bind one committed issuer-profile Candidate."
            )
        if profile_result is not None and (
            profile_result.legal_name != self.legal_name
            or profile_result.geographic_region != self.jurisdiction
        ):
            errors["legal_name"] = "Registry target disagrees with issuer profile."
        if self.identifier_lookup_attempt_id is not None:
            try:
                from market_research.jiangsu_registry_identifier_exact_operation import (
                    load_committed_jiangsu_registry_identifier_v1,
                )

                identifier = load_committed_jiangsu_registry_identifier_v1(
                    organization_id=self.organization_id,
                    identifier_lookup_attempt_id=self.identifier_lookup_attempt_id,
                )
            except Exception:
                errors["identifier_lookup_attempt"] = (
                    "Registry exact-pair input must be one committed identifier receipt."
                )
            else:
                if (
                    identifier.target_candidate_observation_id != self.candidate_observation_id
                    or identifier.target_profile_attempt_id != self.issuer_profile_attempt_id
                    or identifier.result.legal_name != self.legal_name
                    or identifier.result.registration_identifier != self.registration_identifier
                    or identifier.result.jurisdiction != self.jurisdiction
                ):
                    errors["identifier_lookup_attempt"] = (
                        "Registry exact-pair input disagrees with its identifier receipt."
                    )
        if self.reservation_expires_at <= self.reserved_at:
            errors["reservation_expires_at"] = "Registry reservation must be positive."
        if self.status == SearchAttemptStatus.RESERVED:
            if self.network_started_at is not None or self.completed_at is not None:
                errors["status"] = "Reserved registry attempts have no network timestamps."
        elif self.status == SearchAttemptStatus.RUNNING:
            if self.network_started_at is None or self.completed_at is not None:
                errors["status"] = "Running registry attempts require only START."
        elif self.status == SearchAttemptStatus.SUCCEEDED:
            try:
                result = JiangsuOfficialRegistryResultV1.model_validate_json(
                    json.dumps(
                        {**self.result_document, "result_hash": self.result_hash},
                        ensure_ascii=False,
                    )
                )
            except (TypeError, ValueError):
                errors["result_document"] = "Registry result contract is invalid."
            if (
                result is None
                or self.network_started_at is None
                or self.completed_at is None
                or not self.provider_receipt_verified
                or canonical_sha256(self.result_document) != self.result_hash
                or result.registry_attempt_ref != str(self.id)
                or result.provider_binding_ref != self.authority_ref
                or result.request_hash != self.request_hash
                or result.legal_name != self.legal_name
                or result.registration_identifier != self.registration_identifier
                or result.jurisdiction != self.jurisdiction
                or result.registry_document_hash != self.registry_document_hash
                or result.provider_receipt_payload_hash != self.provider_receipt_payload_hash
                or result.receipt_key_id != self.receipt_key_id
                or result.receipt_key_version != self.receipt_key_version
                or result.evidence_level != "OFFICIAL_REGISTRY_RECORD"
                or result.semantic_grants != ()
                or result.official_domain is not None
            ):
                errors["status"] = "Registry success requires one exact verified receipt."
        elif self.status in {
            SearchAttemptStatus.FAILED_RETRYABLE,
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.AMBIGUOUS,
            SearchAttemptStatus.CANCELLED,
        }:
            if self.completed_at is None or not self.error_code:
                errors["status"] = "Registry failure requires reason and completion time."
        else:
            errors["status"] = "Jiangsu registry lifecycle status is invalid."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "Registry lookup is read-only."
        if errors:
            raise ValidationError(errors)


def persistent_source_locator_binding_document(
    locator: EncryptedSourceLocator,
) -> dict[str, str | int]:
    return {
        "schema_version": "showra.growth.persistent-source-locator-binding.v2",
        "organization_id": str(locator.organization_id),
        "runtime_binding_ref": str(locator.runtime_binding_id),
        "binding_epoch": locator.runtime_activation_epoch,
        "binding_generation": locator.runtime_generation,
        "study_ref": str(locator.study_id),
        "search_attempt_ref": str(locator.search_attempt_id),
        "search_result_ref": str(locator.search_result_id),
        "candidate_ref": str(locator.candidate_observation_id),
        "source_ref": locator.source_ref,
        "source_ref_document_hash": locator.source_document_hash,
        "provider_binding_ref": str(locator.search_provider_binding_id),
        "provider_id": locator.provider_id,
        "provider_version": locator.provider_version,
        "provider_config_hash": locator.provider_config_hash,
        "provider_registry_hash": locator.provider_registry_hash,
        "source_policy_set_hash": locator.source_policy_set_hash,
        "source_policy_hash": locator.source_policy_hash,
        "network_policy_hash": locator.network_policy_hash,
        "revocation_epoch": locator.revocation_epoch,
        "rotation_ordinal": locator.rotation_ordinal,
    }


def persistent_source_locator_object_hash(locator: EncryptedSourceLocator) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.persistent-source-locator.v2",
            "locator_ref": locator.locator_ref,
            "binding_hash": locator.binding_hash,
            "issued_at": locator.issued_at.isoformat().replace("+00:00", "Z"),
            "expires_at": locator.expires_at.isoformat().replace("+00:00", "Z"),
            "encryption_nonce_b64": base64.b64encode(bytes(locator.encryption_nonce)).decode(
                "ascii"
            ),
            "ciphertext_b64": base64.b64encode(bytes(locator.ciphertext)).decode("ascii"),
        }
    )


class EncryptedSourceLocator(LiveShadowLedgerModel):
    """Stage-A encrypted full URL, frozen to one accepted search result source ref."""

    runtime_binding = models.ForeignKey(
        "team_runtime.TeamRuntimeBinding",
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    runtime_activation_epoch = models.PositiveBigIntegerField()
    runtime_generation = models.PositiveBigIntegerField()
    study = models.ForeignKey(
        LiveShadowStudy,
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    search_attempt = models.ForeignKey(
        SearchAttempt,
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    search_result = models.ForeignKey(
        SearchPageReceipt,
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    search_provider_binding = models.ForeignKey(
        SearchProviderBinding,
        on_delete=models.PROTECT,
        related_name="encrypted_source_locators",
    )
    source_ref = models.CharField(max_length=255)
    source_document_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    provider_config_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_registry_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_set_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    network_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    revocation_epoch = models.PositiveBigIntegerField()
    rotation_ordinal = models.PositiveBigIntegerField()
    locator_ref = models.CharField(
        max_length=80,
        unique=True,
        validators=[source_locator_ref_validator],
    )
    locator_hash = models.CharField(max_length=71, validators=[sha256_validator])
    binding_hash = models.CharField(max_length=71, validators=[sha256_validator])
    encryption_nonce = models.BinaryField(max_length=12)
    ciphertext = models.BinaryField(max_length=12_288)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "candidate_observation",
                    "source_ref",
                    "source_document_hash",
                    "rotation_ordinal",
                ],
                name="market_research_unique_encrypted_source_locator",
            ),
            models.CheckConstraint(
                condition=(
                    Q(runtime_activation_epoch__gte=1)
                    & Q(runtime_generation__gte=1)
                    & Q(revocation_epoch__gte=1)
                    & Q(rotation_ordinal__gte=1)
                ),
                name="market_research_locator_fences_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__gt=models.F("issued_at"))
                    & Q(
                        expires_at__lte=(
                            models.F("issued_at") + models.Value(value=timedelta(days=7))
                        )
                    )
                ),
                name="market_research_locator_ttl_bounded",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "candidate_observation", "expires_at"],
                name="market_locator_candidate_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field_name, related in (
            ("runtime_binding", self.runtime_binding),
            ("study", self.study),
            ("search_attempt", self.search_attempt),
            ("search_result", self.search_result),
            ("candidate_observation", self.candidate_observation),
            ("search_provider_binding", self.search_provider_binding),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        run = self.candidate_observation.search_run
        study = self.study
        binding = self.search_provider_binding
        if (
            run.study_id != self.study_id
            or self.search_attempt.search_run_id != run.id
            or self.search_result.search_attempt_id != self.search_attempt_id
            or self.search_result.search_run_id != run.id
            or self.candidate_observation.page_receipt_id != self.search_result_id
            or run.provider_binding_id != self.search_provider_binding_id
            or self.search_attempt.status != SearchAttemptStatus.SUCCEEDED
        ):
            errors["candidate_observation"] = "Locator search-result lineage is inconsistent."
        if (
            study.runtime_binding_id != self.runtime_binding_id
            or study.runtime_activation_epoch != self.runtime_activation_epoch
            or study.runtime_generation != self.runtime_generation
            or self.runtime_binding.activation_epoch != self.runtime_activation_epoch
            or self.runtime_binding.generation != self.runtime_generation
        ):
            errors["runtime_binding"] = "Locator runtime fences do not match the frozen study."
        frozen = next(
            (
                item
                for item in self.candidate_observation.source_ref_documents
                if isinstance(item, dict) and item.get("source_ref") == self.source_ref
            ),
            None,
        )
        if frozen is None:
            errors["source_ref"] = "Locator source ref is not frozen on the candidate."
        else:
            expected_source_hash = canonical_sha256(
                {
                    "document_id": frozen.get("document_id"),
                    "source_id": frozen.get("source_id"),
                    "source_policy_hash": self.source_policy_hash,
                    "source_ref": frozen.get("source_ref"),
                    "source_uri": frozen.get("source_uri"),
                }
            )
            if self.source_document_hash != expected_source_hash:
                errors["source_document_hash"] = "Locator source document hash is inconsistent."
        expected_provider_values = {
            "provider_id": binding.provider_id,
            "provider_version": binding.provider_version,
            "provider_config_hash": binding.capability_hash,
            "provider_registry_hash": binding.registry_snapshot_hash,
            "source_policy_set_hash": binding.source_policy_set_hash,
            "source_policy_hash": binding.source_policy_hash,
            "network_policy_hash": binding.network_policy_hash,
        }
        if any(getattr(self, name) != value for name, value in expected_provider_values.items()):
            errors["search_provider_binding"] = "Locator provider/policy lineage is inconsistent."
        if (
            study.provider_registry_snapshot_hash != self.provider_registry_hash
            or study.provider_capability_hash != self.provider_config_hash
            or study.source_policy_set_hash != self.source_policy_set_hash
            or study.source_policy_hash != self.source_policy_hash
            or study.network_policy_hash != self.network_policy_hash
        ):
            errors["study"] = "Locator policy lineage does not match the frozen study."
        lineage = EncryptedSourceLocator._base_manager.filter(
            organization_id=self.organization_id,
            candidate_observation_id=self.candidate_observation_id,
            source_ref=self.source_ref,
            source_document_hash=self.source_document_hash,
        ).exclude(pk=self.pk)
        if self.rotation_ordinal == 1:
            if self.revocation_epoch != 1 or lineage.exists():
                errors["rotation_ordinal"] = (
                    "Initial locator rotation must be unique and start at epoch one."
                )
        elif self.rotation_ordinal > 1:
            previous = lineage.filter(rotation_ordinal=self.rotation_ordinal - 1).first()
            if previous is None:
                errors["rotation_ordinal"] = "Locator rotations cannot skip an ordinal."
            else:
                revocation = SourceLocatorRevocation._base_manager.filter(
                    source_locator=previous
                ).first()
                if revocation is not None:
                    if (
                        revocation.revoked_at > self.issued_at
                        or self.revocation_epoch != revocation.revocation_epoch
                    ):
                        errors["revocation_epoch"] = (
                            "A revoked locator rotation must use its committed next epoch."
                        )
                elif (
                    previous.expires_at > self.issued_at
                    or self.revocation_epoch != previous.revocation_epoch
                ):
                    errors["rotation_ordinal"] = (
                        "A locator may rotate only after expiry or revocation."
                    )
        else:
            errors["rotation_ordinal"] = "Locator rotation ordinal must be positive."
        if canonical_sha256(persistent_source_locator_binding_document(self)) != self.binding_hash:
            errors["binding_hash"] = "Locator binding hash is inconsistent."
        if persistent_source_locator_object_hash(self) != self.locator_hash:
            errors["locator_hash"] = "Encrypted locator object hash is inconsistent."
        if (
            self.expires_at <= self.issued_at
            or self.expires_at - self.issued_at > timedelta(days=7)
            or self.expires_at > study.expires_at
            or (binding.expires_at is not None and self.expires_at > binding.expires_at)
            or (
                binding.source_policy_expires_at is not None
                and self.expires_at > binding.source_policy_expires_at
            )
        ):
            errors["expires_at"] = "Locator lifetime exceeds its frozen authority."
        if len(bytes(self.encryption_nonce)) != 12 or not bytes(self.ciphertext):
            errors["ciphertext"] = "Locator ciphertext envelope is invalid."
        if errors:
            raise ValidationError(errors)


class SourceLocatorRevocation(LiveShadowLedgerModel):
    source_locator = models.OneToOneField(
        EncryptedSourceLocator,
        on_delete=models.PROTECT,
        related_name="revocation",
    )
    revocation_epoch = models.PositiveBigIntegerField()
    revoked_at = models.DateTimeField()
    reason_code = models.CharField(max_length=128, validators=[reason_code_validator])

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(revocation_epoch__gte=2),
                name="market_research_locator_revocation_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "source_locator", self.source_locator)
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if self.revocation_epoch != self.source_locator.revocation_epoch + 1:
            errors["revocation_epoch"] = "Revocation must advance the locator epoch once."
        if self.revoked_at < self.source_locator.issued_at:
            errors["revoked_at"] = "Locator cannot be revoked before it is issued."
        locator = self.source_locator
        if EncryptedSourceLocator._base_manager.filter(
            organization_id=locator.organization_id,
            candidate_observation_id=locator.candidate_observation_id,
            source_ref=locator.source_ref,
            source_document_hash=locator.source_document_hash,
            rotation_ordinal__gt=locator.rotation_ordinal,
        ).exists():
            errors["source_locator"] = "Only the latest locator rotation can be revoked."
        if errors:
            raise ValidationError(errors)


def source_locator_redemption_document(
    grant: SourceLocatorRedemptionGrant,
) -> dict[str, str | int]:
    locator = grant.source_locator
    attempt = grant.source_fetch_attempt
    return {
        "schema_version": "showra.growth.source-locator-redemption-capability.v2",
        "organization_id": str(grant.organization_id),
        "capability_ref": grant.capability_ref,
        "issuance_nonce": grant.issuance_nonce,
        "locator_ref": locator.locator_ref,
        "locator_hash": locator.locator_hash,
        "runtime_binding_ref": str(locator.runtime_binding_id),
        "binding_epoch": grant.runtime_activation_epoch,
        "binding_generation": grant.runtime_generation,
        "locator_revocation_epoch": grant.locator_revocation_epoch,
        "candidate_ref": str(locator.candidate_observation_id),
        "source_ref": locator.source_ref,
        "source_ref_document_hash": locator.source_document_hash,
        "fetch_attempt_ref": str(attempt.id),
        "fetch_attempt_reservation_hash": grant.fetch_attempt_reservation_hash,
        "fetch_execution_request_hash": grant.fetch_execution_request_hash,
        "fetch_provider_binding_ref": str(attempt.fetch_provider_binding_id),
        "audience": grant.audience,
        "issued_at": grant.issued_at.isoformat().replace("+00:00", "Z"),
        "expires_at": grant.expires_at.isoformat().replace("+00:00", "Z"),
    }


class SourceLocatorRedemptionGrant(LiveShadowLedgerModel):
    """Stage-B one-time authority for one reserved fetch attempt and audience."""

    source_locator = models.ForeignKey(
        EncryptedSourceLocator,
        on_delete=models.PROTECT,
        related_name="redemption_grants",
    )
    source_fetch_attempt = models.OneToOneField(
        SourceFetchAttempt,
        on_delete=models.PROTECT,
        related_name="source_locator_redemption_grant",
    )
    capability_ref = models.CharField(
        max_length=96,
        unique=True,
        validators=[source_locator_redemption_ref_validator],
    )
    capability_hash = models.CharField(max_length=71, validators=[sha256_validator])
    issuance_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    audience = models.CharField(max_length=128, validators=[ledger_identifier_validator])
    runtime_activation_epoch = models.PositiveBigIntegerField()
    runtime_generation = models.PositiveBigIntegerField()
    locator_revocation_epoch = models.PositiveBigIntegerField()
    fetch_attempt_reservation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    fetch_execution_request_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    terminal_at = models.DateTimeField(null=True, blank=True)
    terminal_reason = models.CharField(
        max_length=16,
        choices=SourceLocatorRedemptionTerminalReason,
        blank=True,
    )

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=(
                    Q(runtime_activation_epoch__gte=1)
                    & Q(runtime_generation__gte=1)
                    & Q(locator_revocation_epoch__gte=1)
                ),
                name="market_research_redemption_fences_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__gt=models.F("issued_at"))
                    & Q(
                        expires_at__lte=(
                            models.F("issued_at") + models.Value(value=timedelta(minutes=10))
                        )
                    )
                ),
                name="market_research_redemption_ttl_bounded",
            ),
            models.CheckConstraint(
                condition=(
                    Q(terminal_at__isnull=True, terminal_reason="")
                    | Q(
                        terminal_at__isnull=False,
                        terminal_reason__in=SourceLocatorRedemptionTerminalReason.values,
                    )
                ),
                name="market_research_redemption_terminal_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "source_locator", "expires_at"],
                name="market_locator_grant_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "source_locator", self.source_locator)
        errors.update(
            _related_scope_errors(self, "source_fetch_attempt", self.source_fetch_attempt)
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {"id", "created_at", "updated_at", "terminal_at", "terminal_reason"}
                ),
            )
        )
        locator = self.source_locator
        attempt = self.source_fetch_attempt
        if (
            locator.candidate_observation_id != attempt.candidate_observation_id
            or locator.study_id != attempt.search_run.study_id
            or locator.source_ref != attempt.source_ref
            or locator.source_document_hash != attempt.source_document_hash
            or locator.locator_ref != attempt.source_locator_capability_ref
            or locator.locator_hash != attempt.source_locator_capability_hash
        ):
            errors["source_fetch_attempt"] = "Redemption attempt does not match the locator."
        if (
            self.runtime_activation_epoch != locator.runtime_activation_epoch
            or self.runtime_generation != locator.runtime_generation
            or self.locator_revocation_epoch != locator.revocation_epoch
        ):
            errors["runtime_generation"] = "Redemption fences do not match the locator."
        if (
            self.fetch_attempt_reservation_hash != attempt.reservation_hash
            or self.fetch_execution_request_hash != attempt.execution_request_hash
        ):
            errors["fetch_attempt_reservation_hash"] = (
                "Redemption does not freeze the exact fetch attempt."
            )
        if canonical_sha256(source_locator_redemption_document(self)) != self.capability_hash:
            errors["capability_hash"] = "Redemption capability hash is inconsistent."
        if (
            self.expires_at <= self.issued_at
            or self.expires_at - self.issued_at > timedelta(minutes=10)
            or self.issued_at < attempt.reserved_at
            or self.expires_at > locator.expires_at
            or (
                attempt.reservation_expires_at is None
                or self.expires_at > attempt.reservation_expires_at
            )
        ):
            errors["expires_at"] = "Redemption lifetime exceeds locator/fetch authority."
        if (self.terminal_at is None) != (self.terminal_reason == ""):
            errors["terminal_reason"] = "Redemption terminal fields must transition together."
        if self.terminal_at is not None and self.terminal_at < self.issued_at:
            errors["terminal_at"] = "Redemption cannot terminate before issuance."
        if errors:
            raise ValidationError(errors)


class SourceEvidenceSnapshot(LiveShadowLedgerModel):
    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="source_evidence_snapshots",
    )
    source_fetch_attempt = models.OneToOneField(
        SourceFetchAttempt,
        on_delete=models.PROTECT,
        related_name="source_evidence_snapshot",
        null=True,
        blank=True,
    )
    official_registry_attempt = models.OneToOneField(
        JiangsuOfficialRegistryAttempt,
        on_delete=models.PROTECT,
        related_name="canonical_source_evidence_snapshot",
        null=True,
        blank=True,
    )
    receipt_lineage_kind = models.CharField(
        max_length=32,
        choices=EvidenceReceiptLineageKind,
        default=EvidenceReceiptLineageKind.NONE,
    )
    source_ref = models.CharField(max_length=255)
    source_ref_document_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    source_id = models.CharField(max_length=128)
    document_id = models.CharField(max_length=255)
    source_uri = models.CharField(max_length=2048, validators=[validate_https_uri])
    source_policy_version = models.CharField(max_length=128)
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    authorization_basis = models.CharField(max_length=32, choices=EvidenceAuthorizationBasis)
    access_method = models.CharField(max_length=32, choices=SourceAccessMethod)
    published_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    captured_at = models.DateTimeField()
    media_type = models.CharField(max_length=64)
    evidence_level = models.CharField(
        max_length=40,
        choices=EvidenceLevel,
        default=EvidenceLevel.UNVERIFIED_LEGACY,
    )
    source_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    sanitized_content = models.TextField()
    sanitized_content_hash = models.CharField(max_length=71, validators=[sha256_validator])
    text_span_documents = models.JSONField(default=list, blank=True)
    text_span_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    snapshot_document = models.JSONField(default=dict)
    source_document = models.JSONField(default=dict)
    source_document_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        default=EMPTY_SHA256,
    )
    personal_data_present = models.BooleanField(default=False, editable=False)
    fetch_receipt_verified = models.BooleanField(default=False, editable=False)
    removed_contact_count = models.PositiveIntegerField(default=0)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "candidate_observation", "source_ref"],
                name="market_research_unique_candidate_source_ref",
            ),
            models.CheckConstraint(
                condition=Q(personal_data_present=False),
                name="market_research_evidence_no_personal_data",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        fetch_receipt_verified=False,
                        source_fetch_attempt__isnull=True,
                        official_registry_attempt__isnull=True,
                        receipt_lineage_kind=EvidenceReceiptLineageKind.NONE,
                    )
                    | Q(
                        fetch_receipt_verified=True,
                        source_fetch_attempt__isnull=False,
                        official_registry_attempt__isnull=True,
                        receipt_lineage_kind=EvidenceReceiptLineageKind.SOURCE_FETCH,
                    )
                    | Q(
                        fetch_receipt_verified=True,
                        source_fetch_attempt__isnull=True,
                        official_registry_attempt__isnull=False,
                        receipt_lineage_kind=(EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY),
                    )
                ),
                name="market_research_evidence_fetch_receipt_lineage_valid",
            ),
            models.CheckConstraint(
                condition=Q(evidence_level__in=EvidenceLevel.values),
                name="market_research_evidence_level_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__isnull=True)
                    | Q(published_at__isnull=True)
                    | Q(expires_at__gt=models.F("published_at"))
                ),
                name="market_research_evidence_expiry_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "candidate_observation",
            self.candidate_observation,
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        run = self.candidate_observation.search_run
        fetch_attempt = self.source_fetch_attempt
        registry_attempt = self.official_registry_attempt
        registry_result = None
        if fetch_attempt is not None:
            errors.update(_related_scope_errors(self, "source_fetch_attempt", fetch_attempt))
            binding = fetch_attempt.fetch_provider_binding
            if (
                registry_attempt is not None
                or self.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
                or fetch_attempt.organization_id != self.organization_id
                or fetch_attempt.candidate_observation_id != self.candidate_observation_id
                or fetch_attempt.status != SearchAttemptStatus.SUCCEEDED
                or fetch_attempt.completed_at is None
                or fetch_attempt.source_ref != self.source_ref
                or self.source_id != binding.source_id
                or self.source_policy_version != binding.source_policy_version
                or self.source_policy_hash != binding.source_policy_hash
                or self.authorization_basis != binding.authorization_basis
                or self.access_method != binding.access_method
            ):
                errors["source_fetch_attempt"] = (
                    "Fetch-verified evidence must preserve its attempt and binding lineage."
                )
        elif registry_attempt is not None:
            errors.update(
                _related_scope_errors(
                    self,
                    "official_registry_attempt",
                    registry_attempt,
                )
            )
            try:
                from market_research.jiangsu_official_registry_exact_operation import (
                    load_committed_jiangsu_official_registry_evidence_v1,
                )

                registry_evidence = load_committed_jiangsu_official_registry_evidence_v1(
                    organization_id=self.organization_id,
                    registry_attempt_id=registry_attempt.id,
                )
                registry_result = registry_evidence.result
            except Exception:
                errors["official_registry_attempt"] = (
                    "Official-registry evidence requires one committed exact-operation result."
                )
            if registry_result is not None and (
                self.receipt_lineage_kind != EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY
                or registry_attempt.candidate_observation_id != self.candidate_observation_id
                or registry_evidence.candidate_observation_hash
                != self.candidate_observation.observation_hash
                or self.source_ref != f"jiangsu-registry-record:{registry_attempt.id}"
                or self.source_ref_document_hash != registry_attempt.request_hash
                or self.source_id != registry_attempt.source_id
                or self.document_id != f"jiangsu-registry-record:{registry_attempt.id}"
                or self.source_uri != registry_result.endpoint_origin
                or self.source_policy_version != "showra.jiangsu-registry-source-policy.v1"
                or self.source_policy_hash != registry_attempt.source_policy_hash
                or self.authorization_basis != EvidenceAuthorizationBasis.PUBLIC_CORPORATE
                or self.access_method != SourceAccessMethod.OFFICIAL_PUBLIC_API
                or self.captured_at != registry_result.captured_at
                or self.media_type != "application/vnd.showra.official-registry-record+json"
                or self.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
                or self.source_content_hash != registry_result.registry_document_hash
                or self.source_document_hash != registry_result.registry_document_hash
                or self.personal_data_present
                or self.removed_contact_count != 0
            ):
                errors["official_registry_attempt"] = (
                    "Registry snapshot indexes disagree with its exact-operation receipt."
                )
        else:
            if (
                self.receipt_lineage_kind != EvidenceReceiptLineageKind.NONE
                or self.source_id != self.candidate_observation.source_id
                or self.source_id != run.source_id
                or self.source_policy_version != run.source_policy_version
                or self.source_policy_hash != run.source_policy_hash
                or self.authorization_basis != run.authorization_basis
                or self.access_method != run.access_method
            ):
                errors["source_policy_hash"] = (
                    "Evidence source, authorization and policy must match the search run."
                )
        if text_sha256(self.sanitized_content) != self.sanitized_content_hash:
            errors["sanitized_content_hash"] = "Sanitized content hash does not match content."
        span_documents: list[dict[str, object]] = []
        if not isinstance(self.text_span_documents, list):
            errors["text_span_documents"] = "Evidence text spans must be a JSON list."
        elif self.text_span_documents:
            try:
                from providers.live_source_fetch_contracts import SourceTextSpanV2

                spans = tuple(
                    SourceTextSpanV2.model_validate_json(
                        json.dumps(
                            item,
                            ensure_ascii=False,
                            allow_nan=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )
                    for item in self.text_span_documents
                )
                span_documents = [span.model_dump(mode="json") for span in spans]
            except (TypeError, ValueError):
                errors["text_span_documents"] = (
                    "Evidence text spans do not satisfy the exact V2 contract."
                )
            else:
                previous_end = -1
                previous_page = 0
                seen_refs: set[str] = set()
                for index, span in enumerate(spans):
                    if (
                        span.span_ref in seen_refs
                        or span.start_char_offset < previous_end
                        or (index == 0 and span.start_char_offset != 0)
                        or (
                            index > 0
                            and self.sanitized_content[previous_end : span.start_char_offset]
                            != "\n"
                        )
                        or span.end_char_offset > len(self.sanitized_content)
                    ):
                        errors["text_span_documents"] = (
                            "Evidence text spans do not exactly cover the projection."
                        )
                        break
                    if span.page_number is not None:
                        if span.page_number <= previous_page:
                            errors["text_span_documents"] = (
                                "Evidence page spans must be strictly ordered."
                            )
                            break
                        previous_page = span.page_number
                    projection = self.sanitized_content[
                        span.start_char_offset : span.end_char_offset
                    ]
                    if text_sha256(projection) != span.text_hash:
                        errors["text_span_documents"] = (
                            "Evidence span hash does not match the projection."
                        )
                        break
                    previous_end = span.end_char_offset
                    seen_refs.add(span.span_ref)
                if spans and previous_end != len(self.sanitized_content):
                    errors["text_span_documents"] = (
                        "Evidence text spans must cover the complete projection."
                    )
        expected_span_hash = (
            canonical_sha256(
                {
                    "schema_version": "showra.source-evidence-text-spans.v1",
                    "text_spans": span_documents,
                }
            )
            if span_documents
            else EMPTY_SHA256
        )
        if self.text_span_set_hash != expected_span_hash:
            errors["text_span_set_hash"] = "Evidence text-span set hash mismatch."
        if self.personal_data_present:
            errors["personal_data_present"] = "Restricted personal data cannot enter Shadow."
        if self.fetch_receipt_verified:
            if (fetch_attempt is None) == (registry_attempt is None):
                errors["fetch_receipt_verified"] = (
                    "SOURCE_EVIDENCE_NO_EXACT_RECEIPT: verified evidence requires one lineage"
                )
            elif fetch_attempt is not None:
                expected_document_hash = canonical_sha256(
                    {
                        "document_id": self.document_id,
                        "source_id": self.source_id,
                        "source_policy_hash": self.source_policy_hash,
                        "source_ref": self.source_ref,
                        "source_uri": self.source_uri,
                    }
                )
                if fetch_attempt.source_document_hash != expected_document_hash:
                    errors["fetch_receipt_verified"] = (
                        "SOURCE_EVIDENCE_FETCH_RECEIPT_LINEAGE_MISMATCH"
                    )
            elif registry_result is None:
                errors["fetch_receipt_verified"] = (
                    "SOURCE_EVIDENCE_REGISTRY_RECEIPT_LINEAGE_MISMATCH"
                )
        elif fetch_attempt is not None or registry_attempt is not None:
            errors["fetch_receipt_verified"] = (
                "SOURCE_EVIDENCE_FETCH_RECEIPT_REQUIRED: fetched evidence must be verified"
            )
        if (
            self.expires_at is not None
            and self.published_at is not None
            and self.expires_at <= self.published_at
        ):
            errors["expires_at"] = "Evidence expiry must be after publication."
        snapshot_document = {
            "access_method": self.access_method,
            "authorization_basis": self.authorization_basis,
            "captured_at": self.captured_at.isoformat(),
            "document_id": self.document_id,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "fetch_receipt_verified": self.fetch_receipt_verified,
            "media_type": self.media_type,
            "personal_data_present": self.personal_data_present,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "removed_contact_count": self.removed_contact_count,
            "sanitized_content_hash": self.sanitized_content_hash,
            "source_content_hash": self.source_content_hash,
            "source_id": self.source_id,
            "source_policy_hash": self.source_policy_hash,
            "source_policy_version": self.source_policy_version,
            "source_ref": self.source_ref,
            "source_ref_document_hash": self.source_ref_document_hash,
            "source_uri": self.source_uri,
            "evidence_level": self.evidence_level,
            "source_document_hash": self.source_document_hash,
        }
        if span_documents:
            snapshot_document["text_span_set_hash"] = self.text_span_set_hash
            snapshot_document["text_spans"] = span_documents
        if registry_attempt is not None and registry_result is not None:
            snapshot_document.update(
                {
                    "receipt_lineage_kind": self.receipt_lineage_kind,
                    "official_registry_attempt_ref": str(registry_attempt.id),
                    "official_registry_result_hash": registry_attempt.result_hash,
                    "official_registry_document_hash": (registry_attempt.registry_document_hash),
                }
            )
        if canonical_sha256(snapshot_document) != self.snapshot_hash:
            errors["snapshot_hash"] = "Evidence snapshot hash does not match frozen metadata."
        if self.snapshot_document != snapshot_document:
            errors["snapshot_document"] = "Evidence snapshot document mismatch."
        if not isinstance(self.source_document, dict) or not self.source_document:
            errors["source_document"] = "Evidence must freeze the complete source document."
        elif canonical_sha256(self.source_document) != self.source_document_hash:
            errors["source_document_hash"] = "Source document hash does not match."
        elif registry_result is not None:
            expected_registry_document = {
                "schema_version": "showra.jiangsu-official-registry-allowlist.v1",
                "legal_name": registry_result.legal_name,
                "registration_identifier": registry_result.registration_identifier,
                "jurisdiction": registry_result.jurisdiction,
                "operating_status": registry_result.operating_status,
                "registry_status_label": registry_result.registry_status_label,
                "registered_on": (
                    registry_result.registered_on.isoformat()
                    if registry_result.registered_on is not None
                    else None
                ),
            }
            expected_registry_content = json.dumps(
                expected_registry_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            if (
                self.source_document != expected_registry_document
                or self.sanitized_content != expected_registry_content
                or self.source_document_hash != registry_result.registry_document_hash
                or self.sanitized_content_hash != registry_result.registry_document_hash
            ):
                errors["source_document"] = (
                    "Registry evidence must contain only its exact allowlisted projection."
                )
        if errors:
            raise ValidationError(errors)


class RelatedEntityObservationAttempt(LiveShadowLedgerModel):
    """Preclaimed deterministic observation over one canonical text span."""

    source_evidence_snapshot = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="related_entity_observation_attempts",
    )
    source_candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="related_entity_observation_attempts",
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    relation_type = models.CharField(
        max_length=32,
        choices=RelatedEntityRelationType,
        default=RelatedEntityRelationType.DIRECT_CUSTOMER,
    )
    span_ref = models.CharField(max_length=160, validators=[ledger_identifier_validator])
    source_snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_sanitized_content_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_text_span_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_mention_start_char_offset = models.PositiveIntegerField()
    target_mention_end_char_offset = models.PositiveIntegerField()
    relation_context_start_char_offset = models.PositiveIntegerField()
    relation_context_end_char_offset = models.PositiveIntegerField()
    selector_document = models.JSONField()
    selector_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    target_mention = models.CharField(max_length=500, blank=True)
    target_name_kind = models.CharField(
        max_length=24,
        choices=RelatedEntityNameKind,
        blank=True,
    )
    target_mention_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    relation_context_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "source_evidence_snapshot",
                    "span_ref",
                    "target_mention_start_char_offset",
                    "target_mention_end_char_offset",
                    "relation_type",
                ],
                name="market_research_related_entity_exact_target_once",
            ),
            models.CheckConstraint(
                condition=Q(
                    relation_type__in=RelatedEntityRelationType.values,
                    customer_side_effects=False,
                    customer_write_operations=False,
                ),
                name="market_research_related_entity_read_only",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=SearchAttemptStatus.RESERVED)
                    | Q(status=SearchAttemptStatus.RUNNING)
                    | Q(status=SearchAttemptStatus.SUCCEEDED)
                ),
                name="market_research_related_entity_status_valid",
            ),
        ]

    @staticmethod
    def _name_kind(target_mention: str) -> str:
        if re.search(r"(?:股份有限公司|有限责任公司|有限公司)$", target_mention):
            return RelatedEntityNameKind.FULL_LEGAL_NAME
        return RelatedEntityNameKind.DISCLOSED_NAME

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "source_evidence_snapshot",
            self.source_evidence_snapshot,
        )
        errors.update(
            _related_scope_errors(
                self,
                "source_candidate_observation",
                self.source_candidate_observation,
            )
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "started_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "target_mention",
                        "target_name_kind",
                        "target_mention_hash",
                        "relation_context_hash",
                        "result_document",
                        "result_hash",
                    }
                ),
            )
        )
        evidence = self.source_evidence_snapshot
        candidate = self.source_candidate_observation
        fetch_attempt = evidence.source_fetch_attempt
        if (
            evidence.candidate_observation_id != candidate.id
            or evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
            or not evidence.fetch_receipt_verified
            or fetch_attempt is None
            or fetch_attempt.status != SearchAttemptStatus.SUCCEEDED
            or self.source_snapshot_hash != evidence.snapshot_hash
            or self.source_sanitized_content_hash != evidence.sanitized_content_hash
            or self.source_text_span_set_hash != evidence.text_span_set_hash
        ):
            errors["source_evidence_snapshot"] = (
                "Related-entity observation requires one exact committed V2 origin snapshot."
            )
        span_matches = [
            item
            for item in evidence.text_span_documents
            if isinstance(item, dict) and item.get("span_ref") == self.span_ref
        ]
        span = span_matches[0] if len(span_matches) == 1 else None
        if span is None:
            errors["span_ref"] = "Related-entity selector must bind one exact source span."
            span_start = span_end = 0
            page_status = "UNKNOWN"
            page_number = None
        else:
            span_start = span.get("start_char_offset")
            span_end = span.get("end_char_offset")
            page_status = span.get("page_status")
            page_number = span.get("page_number")
            if not isinstance(span_start, int) or not isinstance(span_end, int):
                errors["span_ref"] = "Related-entity source span offsets are invalid."
                span_start = span_end = 0
        content = evidence.sanitized_content
        offsets_valid = (
            0
            <= span_start
            <= self.relation_context_start_char_offset
            <= self.target_mention_start_char_offset
            < self.target_mention_end_char_offset
            <= self.relation_context_end_char_offset
            <= span_end
            <= len(content)
            and self.relation_context_end_char_offset - self.relation_context_start_char_offset
            <= 2000
        )
        if not offsets_valid:
            errors["target_mention_start_char_offset"] = (
                "Related-entity target/context offsets must be bounded by one exact span."
            )
            target_mention = ""
            relation_context = ""
        else:
            target_mention = content[
                self.target_mention_start_char_offset : self.target_mention_end_char_offset
            ]
            relation_context = content[
                self.relation_context_start_char_offset : self.relation_context_end_char_offset
            ]
        if (
            not 2 <= len(target_mention) <= 500
            or target_mention != target_mention.strip()
            or any(marker in target_mention.lower() for marker in ("http", "@", "/", "\\"))
            or any(character in target_mention for character in ("\n", "\r", "\t"))
            or relation_context.count(target_mention) != 1
        ):
            errors["target_mention"] = (
                "Related-entity target must be one unique safe disclosed name in context."
            )
        if self.relation_type != RelatedEntityRelationType.DIRECT_CUSTOMER or not any(
            marker in relation_context for marker in ("主要客户", "客户")
        ):
            errors["relation_type"] = (
                "DIRECT_CUSTOMER requires an explicit customer marker in the exact context."
            )
        expected_selector = {
            "schema_version": "showra.related-entity-observation-selector.v1",
            "observation_attempt_ref": str(self.id),
            "source_evidence_snapshot_ref": str(evidence.id),
            "source_evidence_snapshot_hash": self.source_snapshot_hash,
            "source_candidate_observation_ref": str(candidate.id),
            "source_candidate_observation_hash": candidate.observation_hash,
            "source_sanitized_content_hash": self.source_sanitized_content_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "span_ref": self.span_ref,
            "page_status": page_status,
            "page_number": page_number,
            "target_mention_start_char_offset": self.target_mention_start_char_offset,
            "target_mention_end_char_offset": self.target_mention_end_char_offset,
            "relation_context_start_char_offset": self.relation_context_start_char_offset,
            "relation_context_end_char_offset": self.relation_context_end_char_offset,
            "relation_type": self.relation_type,
        }
        if (
            self.selector_document != expected_selector
            or canonical_sha256(expected_selector) != self.selector_hash
        ):
            errors["selector_hash"] = "Related-entity selector hash mismatch."
        expected_target_hash = text_sha256(target_mention) if target_mention else ""
        expected_context_hash = text_sha256(relation_context) if relation_context else ""
        expected_name_kind = self._name_kind(target_mention) if target_mention else ""
        if expected_name_kind == RelatedEntityNameKind.DISCLOSED_NAME:
            validation = (
                RelatedEntityShortNameValidationAttempt.objects.filter(
                    organization_id=self.organization_id,
                    predicted_observation_id=self.id,
                    source_evidence_snapshot_id=self.source_evidence_snapshot_id,
                    selector_hash=self.selector_hash,
                    predicted_observation_result_hash=(
                        canonical_sha256(
                            {
                                **expected_selector,
                                "schema_version": ("showra.related-entity-observation-result.v1"),
                                "target_mention": target_mention,
                                "target_name_kind": expected_name_kind,
                                "target_mention_hash": expected_target_hash,
                                "relation_context_hash": expected_context_hash,
                                "assertion_scope": ("SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION"),
                                "evidence_level": (EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT),
                                "qualification_grants": [],
                                "customer_side_effect_count": 0,
                                "external_write_count": 0,
                            }
                        )
                    ),
                    status__in=[
                        RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED,
                        RelatedEntityShortNameValidationStatus.SUCCEEDED,
                    ],
                )
                .select_related("target_profile_attempt")
                .first()
            )
            if (
                validation is None
                or validation.proposed_target_mention != target_mention
                or validation.proposed_target_mention_hash != expected_target_hash
                or validation.relation_context_hash != expected_context_hash
                or validation.target_profile_attempt is None
                or validation.target_profile_attempt.result_document.get("security_short_name")
                != target_mention
            ):
                errors["target_name_kind"] = (
                    "Disclosed-name observation requires one profile-verified V2 proposal."
                )
        expected_result = {
            **expected_selector,
            "schema_version": "showra.related-entity-observation-result.v1",
            "target_mention": target_mention,
            "target_name_kind": expected_name_kind,
            "target_mention_hash": expected_target_hash,
            "relation_context_hash": expected_context_hash,
            "assertion_scope": "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION",
            "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
            "qualification_grants": [],
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        if self.status == SearchAttemptStatus.RESERVED:
            if (
                self.started_at is not None
                or self.completed_at is not None
                or self.error_code
                or self.target_mention
                or self.target_name_kind
                or self.target_mention_hash
                or self.relation_context_hash
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = "Reserved related-entity attempts contain no result."
        elif self.status == SearchAttemptStatus.RUNNING:
            if (
                self.started_at is None
                or self.completed_at is not None
                or self.error_code
                or self.target_mention
                or self.target_name_kind
                or self.target_mention_hash
                or self.relation_context_hash
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = "Running related-entity attempts contain only START."
        elif self.status == SearchAttemptStatus.SUCCEEDED:
            if (
                self.started_at is None
                or self.completed_at is None
                or self.error_code
                or self.target_mention != target_mention
                or self.target_name_kind != expected_name_kind
                or self.target_mention_hash != expected_target_hash
                or self.relation_context_hash != expected_context_hash
                or self.result_document != expected_result
                or self.result_hash != canonical_sha256(expected_result)
            ):
                errors["status"] = "Committed related-entity result is not exact."
            else:
                try:
                    from market_research.related_entity_observation_contracts import (
                        RelatedEntityObservationResultV1,
                    )

                    parsed = RelatedEntityObservationResultV1.model_validate_json(
                        json.dumps(
                            {**self.result_document, "result_hash": self.result_hash},
                            ensure_ascii=False,
                            allow_nan=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )
                except (TypeError, ValueError):
                    errors["result_document"] = (
                        "Committed related-entity result violates its V1 contract."
                    )
                else:
                    if parsed.model_dump(mode="json", exclude={"result_hash"}) != expected_result:
                        errors["result_document"] = (
                            "Committed related-entity result projection is noncanonical."
                        )
        else:
            errors["status"] = "Related-entity exact operation has an invalid state."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = (
                "Related-entity observation cannot cause external side effects."
            )
        if errors:
            raise ValidationError(errors)


class RelatedTargetDiscoveryAttempt(LiveShadowLedgerModel):
    """Pre-I/O authority and immutable cross-run target-discovery receipt."""

    related_entity_observation = models.OneToOneField(
        RelatedEntityObservationAttempt,
        on_delete=models.PROTECT,
        related_name="target_discovery_attempt",
    )
    short_name_validation_attempt = models.OneToOneField(
        "RelatedEntityShortNameValidationAttempt",
        on_delete=models.PROTECT,
        related_name="target_discovery_attempt",
        null=True,
        blank=True,
    )
    study = models.ForeignKey(
        LiveShadowStudy,
        on_delete=models.PROTECT,
        related_name="related_target_discovery_attempts",
    )
    source_search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="source_related_target_discovery_attempts",
    )
    source_candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="source_related_target_discovery_attempts",
    )
    source_evidence_snapshot = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="related_target_discovery_attempts",
    )
    target_search_run = models.OneToOneField(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="related_target_discovery_attempt",
        null=True,
        blank=True,
    )
    target_candidate_observation = models.OneToOneField(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="related_target_discovery_attempt",
        null=True,
        blank=True,
    )
    target_profile_attempt = models.OneToOneField(
        CninfoIssuerProfileAttempt,
        on_delete=models.PROTECT,
        related_name="related_target_discovery_attempt",
        null=True,
        blank=True,
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    receipt_ref = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    lookup_mode = models.CharField(max_length=40, choices=RelatedTargetLookupMode)
    target_round_number = models.PositiveSmallIntegerField()
    target_run_key = models.CharField(
        max_length=160,
        validators=[ledger_identifier_validator],
    )
    target_query_document = models.JSONField()
    target_query_hash = models.CharField(max_length=71, validators=[sha256_validator])
    target_query_strategy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_iteration_input_document = models.JSONField()
    target_iteration_input_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_entity_observation_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_search_run_query_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_evidence_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_text_span_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    authority_document = models.JSONField()
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    target_candidate_observation_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    target_profile_result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    target_profile_allowlist_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    legal_name = models.CharField(max_length=500, blank=True)
    geographic_region = models.CharField(max_length=64, blank=True)
    official_domain_hint = models.CharField(max_length=253, blank=True)
    lineage_document = models.JSONField(default=dict, blank=True)
    lineage_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "target_run_key"],
                name="market_related_target_run_key_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    lookup_mode__in=RelatedTargetLookupMode.values,
                    target_round_number=2,
                    customer_side_effects=False,
                    customer_write_operations=False,
                ),
                name="market_related_target_read_only",
            ),
            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        SearchAttemptStatus.RESERVED,
                        SearchAttemptStatus.RUNNING,
                        SearchAttemptStatus.SUCCEEDED,
                        SearchAttemptStatus.FAILED_TERMINAL,
                        SearchAttemptStatus.AMBIGUOUS,
                        SearchAttemptStatus.CANCELLED,
                    ]
                ),
                name="market_related_target_status_valid",
            ),
        ]

    @staticmethod
    def _next_scheduled_for(study: LiveShadowStudy, round_number: int) -> str | None:
        rounds = study.schedule_document.get("rounds")
        if not isinstance(rounds, list):
            return None
        matches = [
            item.get("scheduled_for")
            for item in rounds
            if isinstance(item, dict) and item.get("round_number") == round_number
        ]
        if len(matches) != 1 or not isinstance(matches[0], str):
            return None
        return matches[0]

    def _expected_target_query(self) -> dict[str, object] | None:
        observation = self.related_entity_observation
        source_run = self.source_search_run
        study = self.study
        try:
            from providers.live_search_contracts import (
                LiveBuyerEvidenceSearchQueryV1,
                LiveRelatedTargetSearchQueryV1,
            )

            source_query = LiveBuyerEvidenceSearchQueryV1.model_validate_json(
                json.dumps(
                    source_run.query_document,
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            scope = study.research_scope_document
            target_query = LiveRelatedTargetSearchQueryV1(
                query_id=(f"live-search-query:{study.id}:round:{self.target_round_number}"),
                source_ids=(scope["source_id"],),
                geographic_regions=tuple(scope["geographic_regions"]),
                product_snapshot_ref=str(study.product_snapshot_id),
                product_terms=tuple(scope["product_terms"]),
                target_entity_terms=(observation.target_mention,),
                related_entity_observation_ref=str(observation.id),
                related_entity_observation_result_hash=observation.result_hash,
                published_after=source_query.published_after,
                published_before=source_query.published_before,
                page_size=source_query.page_size,
                cursor=None,
            )
        except (KeyError, TypeError, ValueError):
            return None
        if (target_query.published_before - target_query.published_after) > timedelta(days=1096):
            return None
        if len(
            tuple(dict.fromkeys((*target_query.product_terms, *target_query.target_entity_terms)))
        ) not in range(2, 9):
            return None
        return target_query.model_dump(mode="json")

    def _expected_strategy_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.related-target-query-strategy.v1",
            "related_target_discovery_attempt_ref": str(self.id),
            "related_entity_observation_ref": str(self.related_entity_observation_id),
            "related_entity_observation_result_hash": (self.related_entity_observation_result_hash),
            "source_search_run_ref": str(self.source_search_run_id),
            "source_search_run_query_hash": self.source_search_run_query_hash,
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": (self.source_candidate_observation_hash),
            "source_evidence_snapshot_ref": str(self.source_evidence_snapshot_id),
            "source_evidence_snapshot_hash": self.source_evidence_snapshot_hash,
            "target_round_number": self.target_round_number,
            "target_query_hash": self.target_query_hash,
            "target_run_key": self.target_run_key,
        }

    def _expected_iteration_input_document(self) -> dict[str, object]:
        return {
            "active_buyer_signal_count": 0,
            "duplicate_candidate_count": 0,
            "evidence_gap_count": 1,
            "new_candidate_count": self.source_search_run.candidate_count,
            "provider_has_more": self.source_search_run.output_cursor is not None,
            "query_strategy_hash": self.source_search_run.query_strategy_hash,
            "verified_direct_account_count": 0,
        }

    def _expected_authority_document(self) -> dict[str, object]:
        observation = self.related_entity_observation
        result = observation.result_document
        return {
            "schema_version": "showra.related-target-discovery-authority.v1",
            "related_target_discovery_attempt_ref": str(self.id),
            "receipt_ref": self.receipt_ref,
            "organization_ref": str(self.organization_id),
            "study_ref": str(self.study_id),
            "study_research_scope_hash": self.study.research_scope_hash,
            "study_multiround_authority_hash": (self.study.multiround_authority_hash),
            "related_entity_observation_ref": str(observation.id),
            "related_entity_observation_result_hash": (self.related_entity_observation_result_hash),
            "related_entity_selector_hash": observation.selector_hash,
            "source_search_run_ref": str(self.source_search_run_id),
            "source_search_run_query_hash": self.source_search_run_query_hash,
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": (self.source_candidate_observation_hash),
            "source_evidence_snapshot_ref": str(self.source_evidence_snapshot_id),
            "source_evidence_snapshot_hash": self.source_evidence_snapshot_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "source_span_ref": result.get("span_ref"),
            "source_span_page_number": result.get("page_number"),
            "target_mention": observation.target_mention,
            "target_mention_hash": observation.target_mention_hash,
            "target_name_kind": observation.target_name_kind,
            "lookup_mode": self.lookup_mode,
            "target_round_number": self.target_round_number,
            "target_run_key": self.target_run_key,
            "target_query_hash": self.target_query_hash,
            "target_query_strategy_hash": self.target_query_strategy_hash,
            "target_iteration_input_hash": self.target_iteration_input_hash,
        }

    def _expected_lineage_document(self) -> dict[str, object]:
        target_run = self.target_search_run
        target_candidate = self.target_candidate_observation
        target_profile = self.target_profile_attempt
        strategy_decision = self.source_search_run.strategy_decision
        return {
            "schema_version": "showra.related-target-discovery-lineage.v1",
            "authority_hash": self.authority_hash,
            "related_target_discovery_attempt_ref": str(self.id),
            "related_entity_observation_ref": str(self.related_entity_observation_id),
            "related_entity_observation_result_hash": (self.related_entity_observation_result_hash),
            "source_study_ref": str(self.study_id),
            "source_search_run_ref": str(self.source_search_run_id),
            "source_search_run_query_hash": self.source_search_run_query_hash,
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": (self.source_candidate_observation_hash),
            "source_evidence_snapshot_ref": str(self.source_evidence_snapshot_id),
            "source_evidence_snapshot_hash": self.source_evidence_snapshot_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "study_multiround_authority_hash": (self.study.multiround_authority_hash),
            "target_query_strategy_hash": self.target_query_strategy_hash,
            "target_iteration_input_hash": self.target_iteration_input_hash,
            "target_strategy_decision_ref": str(strategy_decision.id),
            "target_strategy_decision_hash": strategy_decision.decision_hash,
            "target_search_run_ref": str(target_run.id),
            "target_search_run_query_hash": target_run.query_hash,
            "target_candidate_observation_ref": str(target_candidate.id),
            "target_candidate_observation_hash": (self.target_candidate_observation_hash),
            "target_profile_attempt_ref": str(target_profile.id),
            "target_profile_result_hash": self.target_profile_result_hash,
            "target_profile_allowlist_hash": self.target_profile_allowlist_hash,
        }

    def _expected_result_document(self) -> dict[str, object]:
        span_ref = self.related_entity_observation.result_document.get("span_ref")
        spans = [
            item
            for item in self.source_evidence_snapshot.text_span_documents
            if isinstance(item, dict) and item.get("span_ref") == span_ref
        ]
        span = spans[0] if len(spans) == 1 else {}
        return {
            "schema_version": "showra.related-target-discovery-result.v1",
            "related_target_discovery_attempt_ref": str(self.id),
            "receipt_ref": self.receipt_ref,
            "receipt_lineage_kind": "RELATED_TARGET_DISCOVERY",
            "authority_hash": self.authority_hash,
            "lineage_hash": self.lineage_hash,
            "related_entity_observation_ref": str(self.related_entity_observation_id),
            "related_entity_observation_result_hash": (self.related_entity_observation_result_hash),
            "source_study_ref": str(self.study_id),
            "source_search_run_ref": str(self.source_search_run_id),
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": (self.source_candidate_observation_hash),
            "source_evidence_snapshot_ref": str(self.source_evidence_snapshot_id),
            "source_evidence_snapshot_hash": self.source_evidence_snapshot_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "study_multiround_authority_hash": (self.study.multiround_authority_hash),
            "target_query_strategy_hash": self.target_query_strategy_hash,
            "target_iteration_input_hash": self.target_iteration_input_hash,
            "target_strategy_decision_ref": str(self.source_search_run.strategy_decision.id),
            "target_strategy_decision_hash": (
                self.source_search_run.strategy_decision.decision_hash
            ),
            "source_span_ref": span_ref,
            "source_span_page_number": span.get("page_number"),
            "source_span_text_hash": span.get("text_hash"),
            "relation_context_hash": (self.related_entity_observation.relation_context_hash),
            "target_mention_hash": self.related_entity_observation.target_mention_hash,
            "target_search_run_ref": str(self.target_search_run_id),
            "target_search_run_query_hash": self.target_search_run.query_hash,
            "target_candidate_observation_ref": str(self.target_candidate_observation_id),
            "target_candidate_observation_hash": (self.target_candidate_observation_hash),
            "target_profile_attempt_ref": str(self.target_profile_attempt_id),
            "target_profile_result_hash": self.target_profile_result_hash,
            "target_profile_allowlist_hash": self.target_profile_allowlist_hash,
            "legal_name": self.legal_name,
            "geographic_region": self.geographic_region,
            "official_domain_hint": self.official_domain_hint,
            "evidence_level": "ISSUER_PROFILE_ORIGIN_ONLY",
            "qualification_grants": [],
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field_name, related in (
            ("related_entity_observation", self.related_entity_observation),
            ("study", self.study),
            ("source_search_run", self.source_search_run),
            ("source_candidate_observation", self.source_candidate_observation),
            ("source_evidence_snapshot", self.source_evidence_snapshot),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "target_search_run",
                        "target_candidate_observation",
                        "target_profile_attempt",
                        "started_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "target_candidate_observation_hash",
                        "target_profile_result_hash",
                        "target_profile_allowlist_hash",
                        "legal_name",
                        "geographic_region",
                        "official_domain_hint",
                        "lineage_document",
                        "lineage_hash",
                        "result_document",
                        "result_hash",
                    }
                ),
            )
        )
        observation = self.related_entity_observation
        short_name_validation = self.short_name_validation_attempt
        evidence = self.source_evidence_snapshot
        source_candidate = self.source_candidate_observation
        source_run = self.source_search_run
        study = self.study
        multiround_authority = study.multiround_authority_document
        study_schedule = (
            study.schedule_document if isinstance(study.schedule_document, dict) else {}
        )
        scheduled_rounds = [
            (
                parsed.isoformat().replace("+00:00", "Z")
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("scheduled_for"), str)
                    and (parsed := parse_datetime(item["scheduled_for"])) is not None
                )
                else None
            )
            for item in study_schedule.get("rounds", [])
        ]
        expected_lookup_mode = (
            RelatedTargetLookupMode.CNINFO_EXACT_LEGAL_NAME
            if observation.target_name_kind == RelatedEntityNameKind.FULL_LEGAL_NAME
            else RelatedTargetLookupMode.CNINFO_DISCLOSED_NAME_SEARCH
        )
        if expected_lookup_mode == RelatedTargetLookupMode.CNINFO_DISCLOSED_NAME_SEARCH and (
            short_name_validation is None
            or short_name_validation.status
            not in {
                RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED,
                RelatedEntityShortNameValidationStatus.SUCCEEDED,
            }
            or short_name_validation.predicted_observation_id != observation.id
            or short_name_validation.predicted_related_target_discovery_id != self.id
            or short_name_validation.predicted_observation_result_hash != observation.result_hash
            or short_name_validation.target_query_hash != self.target_query_hash
            or short_name_validation.target_query_strategy_hash != self.target_query_strategy_hash
            or short_name_validation.related_target_authority_hash != self.authority_hash
        ):
            errors["short_name_validation_attempt"] = (
                "Disclosed-name target discovery requires one exact verified V2 proposal."
            )
        elif (
            expected_lookup_mode == RelatedTargetLookupMode.CNINFO_EXACT_LEGAL_NAME
            and short_name_validation is not None
        ):
            errors["short_name_validation_attempt"] = (
                "Full legal-name target discovery cannot borrow short-name validation."
            )
        if (
            observation.status != SearchAttemptStatus.SUCCEEDED
            or observation.source_evidence_snapshot_id != evidence.id
            or observation.source_candidate_observation_id != source_candidate.id
            or evidence.candidate_observation_id != source_candidate.id
            or source_candidate.search_run_id != source_run.id
            or source_run.study_id != study.id
            or source_run.status != SearchRunStatus.COMPLETED
            or self.related_entity_observation_result_hash != observation.result_hash
            or self.source_search_run_query_hash != source_run.query_hash
            or self.source_candidate_observation_hash != source_candidate.observation_hash
            or self.source_evidence_snapshot_hash != evidence.snapshot_hash
            or self.source_text_span_set_hash != evidence.text_span_set_hash
            or self.lookup_mode != expected_lookup_mode
            or study.planned_round_count != 2
            or source_run.round_number != 1
            or self.target_round_number != 2
            or self.target_round_number != source_run.round_number + 1
            or len(scheduled_rounds) != 2
            or any(value is None for value in scheduled_rounds)
            or not isinstance(multiround_authority, dict)
            or canonical_sha256(multiround_authority) != study.multiround_authority_hash
            or multiround_authority.get("schema_version")
            != "showra.growth.live-research-study-schedule-extension.v2"
            or multiround_authority.get("planned_round_count") != study.planned_round_count
            or multiround_authority.get("scheduled_rounds") != scheduled_rounds
            or multiround_authority.get("followup_round_count") != 1
            or multiround_authority.get("followup_operation_kind")
            != "RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"
            or multiround_authority.get("followup_query_authority")
            != "DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"
            or multiround_authority.get("provider_binding_ref")
            != f"search-provider-binding:{study.search_provider_binding_id}"
            or multiround_authority.get("provider_binding_fingerprint")
            != study.search_provider_binding_hash
            or multiround_authority.get("source_policy_hash") != study.source_policy_hash
            or multiround_authority.get("network_policy_hash") != study.network_policy_hash
            or multiround_authority.get("geographic_regions")
            != study.research_scope_document.get("geographic_regions")
            or multiround_authority.get("product_snapshot_ref")
            != f"growth-product-snapshot:{study.product_snapshot_id}"
            or multiround_authority.get("product_snapshot_hash")
            != study.product_snapshot_hash.removeprefix("sha256:")
        ):
            errors["related_entity_observation"] = (
                "Target discovery must preserve one committed source observation and Study."
            )
        expected_query = self._expected_target_query()
        if (
            expected_query is None
            or self.target_query_document != expected_query
            or self.target_query_hash != canonical_sha256(expected_query)
        ):
            errors["target_query_hash"] = (
                "Target query must be derived only from the committed observation and Study."
            )
        strategy = self._expected_strategy_document()
        if canonical_sha256(strategy) != self.target_query_strategy_hash:
            errors["target_query_strategy_hash"] = "Target query strategy hash mismatch."
        iteration_input = self._expected_iteration_input_document()
        if (
            self.target_iteration_input_document != iteration_input
            or self.target_iteration_input_hash != canonical_sha256(iteration_input)
        ):
            errors["target_iteration_input_hash"] = (
                "Target ITERATE input must be an exact source-ledger projection."
            )
        expected_receipt_ref = f"related-target-discovery-attempt:{self.id}"
        if self.receipt_ref != expected_receipt_ref:
            errors["receipt_ref"] = "Target-discovery receipt ref is not canonical."
        authority = self._expected_authority_document()
        if (
            self.authority_document != authority
            or canonical_sha256(authority) != self.authority_hash
        ):
            errors["authority_hash"] = "Target-discovery authority hash mismatch."
        expected_run_key = f"live-search-run:{study.id}:round:{self.target_round_number}"
        if self.target_run_key != expected_run_key:
            errors["target_run_key"] = "Target Search run key is not canonical."
        scheduled_for = self._next_scheduled_for(study, self.target_round_number)
        if scheduled_for is None:
            errors["target_round_number"] = "Target Search round is not scheduled."

        target_run = self.target_search_run
        if target_run is not None:
            errors.update(_related_scope_errors(self, "target_search_run", target_run))
            try:
                strategy_decision = source_run.strategy_decision
            except LiveShadowStrategyDecision.DoesNotExist:
                strategy_decision = None
            if (
                target_run.study_id != study.id
                or target_run.id == source_run.id
                or target_run.round_number != self.target_round_number
                or target_run.run_key != self.target_run_key
                or target_run.query_document != self.target_query_document
                or target_run.query_hash != self.target_query_hash
                or target_run.query_strategy_hash != self.target_query_strategy_hash
                or target_run.provider_binding_id != source_run.provider_binding_id
                or target_run.scheduled_for.isoformat() != scheduled_for
                or strategy_decision is None
                or strategy_decision.action != LiveShadowStrategyAction.ITERATE
                or strategy_decision.next_query_strategy_hash != self.target_query_strategy_hash
                or strategy_decision.next_scheduled_for != target_run.scheduled_for
            ):
                errors["target_search_run"] = (
                    "Target Search run is outside the preclaimed cross-run authority."
                )

        target_candidate = self.target_candidate_observation
        target_profile = self.target_profile_attempt
        if target_candidate is not None:
            errors.update(
                _related_scope_errors(
                    self,
                    "target_candidate_observation",
                    target_candidate,
                )
            )
        if target_profile is not None:
            errors.update(
                _related_scope_errors(
                    self,
                    "target_profile_attempt",
                    target_profile,
                )
            )

        if self.status == SearchAttemptStatus.RESERVED:
            if any(
                (
                    target_run is not None,
                    target_candidate is not None,
                    target_profile is not None,
                    self.started_at is not None,
                    self.completed_at is not None,
                    bool(self.error_code),
                    bool(self.target_candidate_observation_hash),
                    bool(self.target_profile_result_hash),
                    bool(self.target_profile_allowlist_hash),
                    bool(self.legal_name),
                    bool(self.geographic_region),
                    bool(self.official_domain_hint),
                    bool(self.lineage_document),
                    bool(self.lineage_hash),
                    bool(self.result_document),
                    bool(self.result_hash),
                )
            ):
                errors["status"] = "Reserved target discovery contains no target result."
        elif self.status == SearchAttemptStatus.RUNNING:
            if (
                target_run is None
                or self.started_at is None
                or self.completed_at is not None
                or self.error_code
                or target_candidate is not None
                or target_profile is not None
                or self.lineage_document
                or self.result_document
            ):
                errors["status"] = "Running target discovery requires only its target Search START."
        elif self.status == SearchAttemptStatus.SUCCEEDED:
            if (
                target_run is None
                or target_candidate is None
                or target_profile is None
                or self.started_at is None
                or self.completed_at is None
                or self.error_code
            ):
                errors["status"] = "Committed target discovery requires complete target lineage."
            else:
                profile_result = target_profile.result_document
                exact_name_match = (
                    profile_result.get("legal_name") == observation.target_mention
                    if self.lookup_mode == RelatedTargetLookupMode.CNINFO_EXACT_LEGAL_NAME
                    else profile_result.get("security_short_name") == observation.target_mention
                )
                expected_region = study.research_scope_document.get("geographic_regions")
                if (
                    target_candidate.search_run_id != target_run.id
                    or target_candidate.id == source_candidate.id
                    or target_profile.parent_search_attempt.search_run_id != target_run.id
                    or target_profile.parent_search_attempt_id
                    != target_candidate.page_receipt.search_attempt_id
                    or target_profile.status != SearchAttemptStatus.SUCCEEDED
                    or not target_profile.provider_receipt_verified
                    or target_profile.canonical_candidate_ref
                    != target_candidate.provider_candidate_ref
                    or target_profile.result_hash != self.target_profile_result_hash
                    or profile_result.get("allowlisted_profile_hash")
                    != self.target_profile_allowlist_hash
                    or not exact_name_match
                    or expected_region != [profile_result.get("geographic_region")]
                    or target_candidate.legal_name_hint != profile_result.get("legal_name")
                    or target_candidate.jurisdiction_hint != profile_result.get("geographic_region")
                    or not profile_result.get("official_domain_hint")
                    or self.target_candidate_observation_hash != target_candidate.observation_hash
                    or self.legal_name != profile_result.get("legal_name")
                    or self.geographic_region != profile_result.get("geographic_region")
                    or self.official_domain_hint != profile_result.get("official_domain_hint")
                ):
                    errors["target_profile_attempt"] = (
                        "Target Candidate/Profile does not exactly resolve the disclosed entity."
                    )
                lineage = self._expected_lineage_document()
                if self.lineage_document != lineage or self.lineage_hash != canonical_sha256(
                    lineage
                ):
                    errors["lineage_hash"] = "Target-discovery lineage hash mismatch."
                result = self._expected_result_document()
                if self.result_document != result or self.result_hash != canonical_sha256(result):
                    errors["result_hash"] = "Target-discovery result hash mismatch."
                else:
                    try:
                        from market_research.related_target_discovery_contracts import (
                            RelatedTargetDiscoveryResultV1,
                        )

                        parsed = RelatedTargetDiscoveryResultV1.model_validate_json(
                            json.dumps(
                                {**result, "result_hash": self.result_hash},
                                ensure_ascii=False,
                                allow_nan=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                        )
                    except (TypeError, ValueError) as exc:
                        errors["result_document"] = (
                            f"Committed target discovery violates its V1 contract: {exc}"
                        )
                    else:
                        if parsed.model_dump(mode="json", exclude={"result_hash"}) != result:
                            errors["result_document"] = (
                                "Committed target discovery is noncanonical."
                            )
        elif self.status in {
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.AMBIGUOUS,
            SearchAttemptStatus.CANCELLED,
        }:
            cancelled = self.status == SearchAttemptStatus.CANCELLED
            if (
                self.completed_at is None
                or not self.error_code
                or (cancelled and self.started_at is not None)
                or (cancelled and target_run is not None)
                or (not cancelled and self.started_at is None)
                or (not cancelled and target_run is None)
                or target_candidate is not None
                or target_profile is not None
                or self.target_candidate_observation_hash
                or self.target_profile_result_hash
                or self.target_profile_allowlist_hash
                or self.legal_name
                or self.geographic_region
                or self.official_domain_hint
                or self.lineage_document
                or self.lineage_hash
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = (
                    "Terminal target-discovery failures preserve no target fact result."
                )
        else:
            errors["status"] = "Target-discovery exact operation has an invalid state."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = (
                "Related target discovery cannot cause customer-side effects."
            )
        if errors:
            raise ValidationError(errors)


class RelatedEntityShortNameValidationAttempt(LiveShadowLedgerModel):
    """Pre-I/O, no-fact proposal that must resolve one CNInfo security short name."""

    source_evidence_snapshot = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempts",
    )
    source_candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="source_short_name_validation_attempts",
    )
    source_search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempts",
    )
    study = models.ForeignKey(
        LiveShadowStudy,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempts",
    )
    target_search_run = models.OneToOneField(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempt",
        null=True,
        blank=True,
    )
    target_candidate_observation = models.OneToOneField(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempt",
        null=True,
        blank=True,
    )
    target_profile_attempt = models.OneToOneField(
        CninfoIssuerProfileAttempt,
        on_delete=models.PROTECT,
        related_name="short_name_validation_attempt",
        null=True,
        blank=True,
    )
    committed_observation = models.OneToOneField(
        RelatedEntityObservationAttempt,
        on_delete=models.PROTECT,
        related_name="short_name_validation_receipt",
        null=True,
        blank=True,
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    receipt_ref = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    predicted_observation_id = models.UUIDField(unique=True)
    predicted_related_target_discovery_id = models.UUIDField(unique=True)
    span_ref = models.CharField(max_length=160, validators=[ledger_identifier_validator])
    target_mention_start_char_offset = models.PositiveIntegerField()
    target_mention_end_char_offset = models.PositiveIntegerField()
    relation_context_start_char_offset = models.PositiveIntegerField()
    relation_context_end_char_offset = models.PositiveIntegerField()
    proposed_target_mention = models.CharField(max_length=500)
    proposed_target_mention_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    relation_context_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_snapshot_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_sanitized_content_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_text_span_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_search_run_query_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    selector_document = models.JSONField()
    selector_hash = models.CharField(max_length=71, validators=[sha256_validator])
    predicted_observation_result_document = models.JSONField()
    predicted_observation_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_round_number = models.PositiveSmallIntegerField(default=2)
    target_run_key = models.CharField(
        max_length=160,
        validators=[ledger_identifier_validator],
    )
    target_query_document = models.JSONField()
    target_query_hash = models.CharField(max_length=71, validators=[sha256_validator])
    target_query_strategy_document = models.JSONField()
    target_query_strategy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_iteration_input_document = models.JSONField()
    target_iteration_input_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_target_authority_document = models.JSONField()
    related_target_authority_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    authority_document = models.JSONField()
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    profile_verified_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=RelatedEntityShortNameValidationStatus,
        default=RelatedEntityShortNameValidationStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    target_candidate_observation_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    target_profile_result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    target_profile_allowlist_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    resolved_legal_name = models.CharField(max_length=500, blank=True)
    geographic_region = models.CharField(max_length=64, blank=True)
    official_domain_hint = models.CharField(max_length=253, blank=True)
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=[
                    "source_evidence_snapshot",
                    "span_ref",
                    "target_mention_start_char_offset",
                    "target_mention_end_char_offset",
                ],
                name="market_short_name_proposal_exact_once",
            ),
            models.CheckConstraint(
                condition=Q(
                    target_round_number=2,
                    customer_side_effects=False,
                    customer_write_operations=False,
                ),
                name="market_short_name_validation_read_only",
            ),
            models.CheckConstraint(
                condition=Q(status__in=RelatedEntityShortNameValidationStatus.values),
                name="market_short_name_validation_status_valid",
            ),
        ]

    def _expected_selector_document(self) -> dict[str, object] | None:
        evidence = self.source_evidence_snapshot
        candidate = self.source_candidate_observation
        matches = [
            item
            for item in evidence.text_span_documents
            if isinstance(item, dict) and item.get("span_ref") == self.span_ref
        ]
        if len(matches) != 1:
            return None
        span = matches[0]
        return {
            "schema_version": "showra.related-entity-observation-selector.v1",
            "observation_attempt_ref": str(self.predicted_observation_id),
            "source_evidence_snapshot_ref": str(evidence.id),
            "source_evidence_snapshot_hash": self.source_snapshot_hash,
            "source_candidate_observation_ref": str(candidate.id),
            "source_candidate_observation_hash": self.source_candidate_observation_hash,
            "source_sanitized_content_hash": self.source_sanitized_content_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "span_ref": self.span_ref,
            "page_status": span.get("page_status"),
            "page_number": span.get("page_number"),
            "target_mention_start_char_offset": self.target_mention_start_char_offset,
            "target_mention_end_char_offset": self.target_mention_end_char_offset,
            "relation_context_start_char_offset": self.relation_context_start_char_offset,
            "relation_context_end_char_offset": self.relation_context_end_char_offset,
            "relation_type": RelatedEntityRelationType.DIRECT_CUSTOMER,
        }

    def _expected_observation_result_document(self) -> dict[str, object] | None:
        selector = self._expected_selector_document()
        if selector is None:
            return None
        return {
            **selector,
            "schema_version": "showra.related-entity-observation-result.v1",
            "target_mention": self.proposed_target_mention,
            "target_name_kind": RelatedEntityNameKind.DISCLOSED_NAME,
            "target_mention_hash": self.proposed_target_mention_hash,
            "relation_context_hash": self.relation_context_hash,
            "assertion_scope": "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION",
            "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
            "qualification_grants": [],
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }

    def _target_probe(self) -> RelatedTargetDiscoveryAttempt:
        observation = RelatedEntityObservationAttempt(
            id=self.predicted_observation_id,
            organization_id=self.organization_id,
            source_evidence_snapshot=self.source_evidence_snapshot,
            source_candidate_observation=self.source_candidate_observation,
            selector_hash=self.selector_hash,
            target_mention=self.proposed_target_mention,
            target_name_kind=RelatedEntityNameKind.DISCLOSED_NAME,
            target_mention_hash=self.proposed_target_mention_hash,
            relation_context_hash=self.relation_context_hash,
            result_document=self.predicted_observation_result_document,
            result_hash=self.predicted_observation_result_hash,
            status=SearchAttemptStatus.SUCCEEDED,
        )
        return RelatedTargetDiscoveryAttempt(
            id=self.predicted_related_target_discovery_id,
            organization_id=self.organization_id,
            correlation_id=self.source_search_run.correlation_id,
            related_entity_observation=observation,
            short_name_validation_attempt=self,
            study=self.study,
            source_search_run=self.source_search_run,
            source_candidate_observation=self.source_candidate_observation,
            source_evidence_snapshot=self.source_evidence_snapshot,
            operation_key=(
                f"related-target-discovery:{self.predicted_related_target_discovery_id}"
            ),
            receipt_ref=(
                f"related-target-discovery-attempt:{self.predicted_related_target_discovery_id}"
            ),
            lookup_mode=RelatedTargetLookupMode.CNINFO_DISCLOSED_NAME_SEARCH,
            target_round_number=self.target_round_number,
            target_run_key=self.target_run_key,
            target_query_document=self.target_query_document,
            target_query_hash=self.target_query_hash,
            target_query_strategy_hash=self.target_query_strategy_hash,
            target_iteration_input_document=self.target_iteration_input_document,
            target_iteration_input_hash=self.target_iteration_input_hash,
            related_entity_observation_result_hash=(self.predicted_observation_result_hash),
            source_search_run_query_hash=self.source_search_run_query_hash,
            source_candidate_observation_hash=(self.source_candidate_observation_hash),
            source_evidence_snapshot_hash=self.source_snapshot_hash,
            source_text_span_set_hash=self.source_text_span_set_hash,
            authority_document=self.related_target_authority_document,
            authority_hash=self.related_target_authority_hash,
        )

    def _expected_authority_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.related-entity-short-name-validation-authority.v1",
            "validation_attempt_ref": str(self.id),
            "receipt_ref": self.receipt_ref,
            "organization_ref": str(self.organization_id),
            "study_ref": str(self.study_id),
            "study_multiround_authority_hash": self.study.multiround_authority_hash,
            "source_search_run_ref": str(self.source_search_run_id),
            "source_search_run_query_hash": self.source_search_run_query_hash,
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": self.source_candidate_observation_hash,
            "source_evidence_snapshot_ref": str(self.source_evidence_snapshot_id),
            "source_evidence_snapshot_hash": self.source_snapshot_hash,
            "source_sanitized_content_hash": self.source_sanitized_content_hash,
            "source_text_span_set_hash": self.source_text_span_set_hash,
            "span_ref": self.span_ref,
            "target_mention_start_char_offset": self.target_mention_start_char_offset,
            "target_mention_end_char_offset": self.target_mention_end_char_offset,
            "relation_context_start_char_offset": self.relation_context_start_char_offset,
            "relation_context_end_char_offset": self.relation_context_end_char_offset,
            "proposed_target_mention": self.proposed_target_mention,
            "proposed_target_mention_hash": self.proposed_target_mention_hash,
            "relation_context_hash": self.relation_context_hash,
            "selector_hash": self.selector_hash,
            "predicted_observation_ref": str(self.predicted_observation_id),
            "predicted_observation_result_hash": self.predicted_observation_result_hash,
            "predicted_related_target_discovery_ref": str(
                self.predicted_related_target_discovery_id
            ),
            "target_round_number": self.target_round_number,
            "target_run_key": self.target_run_key,
            "target_query_hash": self.target_query_hash,
            "target_query_strategy_hash": self.target_query_strategy_hash,
            "target_iteration_input_hash": self.target_iteration_input_hash,
            "related_target_authority_hash": self.related_target_authority_hash,
        }

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field_name, related in (
            ("source_evidence_snapshot", self.source_evidence_snapshot),
            ("source_candidate_observation", self.source_candidate_observation),
            ("source_search_run", self.source_search_run),
            ("study", self.study),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "target_search_run",
                        "target_candidate_observation",
                        "target_profile_attempt",
                        "committed_observation",
                        "started_at",
                        "profile_verified_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "target_candidate_observation_hash",
                        "target_profile_result_hash",
                        "target_profile_allowlist_hash",
                        "resolved_legal_name",
                        "geographic_region",
                        "official_domain_hint",
                        "result_document",
                        "result_hash",
                    }
                ),
            )
        )
        evidence = self.source_evidence_snapshot
        candidate = self.source_candidate_observation
        source_run = self.source_search_run
        study = self.study
        multiround_authority = (
            study.multiround_authority_document
            if isinstance(study.multiround_authority_document, dict)
            else {}
        )
        schedule_rounds = (
            study.schedule_document.get("rounds", [])
            if isinstance(study.schedule_document, dict)
            else []
        )
        content = evidence.sanitized_content
        offsets_valid = (
            0
            <= self.relation_context_start_char_offset
            <= self.target_mention_start_char_offset
            < self.target_mention_end_char_offset
            <= self.relation_context_end_char_offset
            <= len(content)
        )
        target = (
            content[self.target_mention_start_char_offset : self.target_mention_end_char_offset]
            if offsets_valid
            else ""
        )
        context = (
            content[self.relation_context_start_char_offset : self.relation_context_end_char_offset]
            if offsets_valid
            else ""
        )
        if (
            evidence.candidate_observation_id != candidate.id
            or candidate.search_run_id != source_run.id
            or source_run.study_id != study.id
            or evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
            or not evidence.fetch_receipt_verified
            or evidence.snapshot_hash != self.source_snapshot_hash
            or evidence.sanitized_content_hash != self.source_sanitized_content_hash
            or evidence.text_span_set_hash != self.source_text_span_set_hash
            or candidate.observation_hash != self.source_candidate_observation_hash
            or source_run.query_hash != self.source_search_run_query_hash
            or source_run.status != SearchRunStatus.COMPLETED
            or study.planned_round_count != 2
            or source_run.round_number != 1
            or self.target_round_number != 2
            or len(schedule_rounds) != 2
            or RelatedTargetDiscoveryAttempt._next_scheduled_for(study, 2) is None
            or canonical_sha256(multiround_authority) != study.multiround_authority_hash
            or multiround_authority.get("schema_version")
            != "showra.growth.live-research-study-schedule-extension.v2"
            or multiround_authority.get("planned_round_count") != 2
            or multiround_authority.get("followup_round_count") != 1
            or multiround_authority.get("followup_operation_kind")
            != "RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"
            or multiround_authority.get("followup_query_authority")
            != "DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"
            or multiround_authority.get("provider_binding_ref")
            != f"search-provider-binding:{study.search_provider_binding_id}"
            or multiround_authority.get("provider_binding_fingerprint")
            != study.search_provider_binding_hash
            or multiround_authority.get("source_policy_hash") != study.source_policy_hash
            or multiround_authority.get("network_policy_hash") != study.network_policy_hash
        ):
            errors["source_evidence_snapshot"] = (
                "Short-name proposal must preserve one exact two-round source lineage."
            )
        if (
            not offsets_valid
            or target != self.proposed_target_mention
            or RelatedEntityObservationAttempt._name_kind(target)
            != RelatedEntityNameKind.DISCLOSED_NAME
            or text_sha256(target) != self.proposed_target_mention_hash
            or text_sha256(context) != self.relation_context_hash
            or context.count(target) != 1
            or not any(marker in context for marker in ("主要客户", "客户"))
        ):
            errors["proposed_target_mention"] = (
                "Short-name proposal must be one exact unverified source-text mention."
            )
        selector = self._expected_selector_document()
        observation_result = self._expected_observation_result_document()
        if (
            selector is None
            or self.selector_document != selector
            or self.selector_hash != canonical_sha256(selector)
            or observation_result is None
            or self.predicted_observation_result_document != observation_result
            or self.predicted_observation_result_hash != canonical_sha256(observation_result)
        ):
            errors["predicted_observation_result_hash"] = (
                "Predicted observation result does not rebuild from the source span."
            )
        target_probe = self._target_probe()
        expected_query = target_probe._expected_target_query()
        expected_strategy = target_probe._expected_strategy_document()
        expected_iteration = target_probe._expected_iteration_input_document()
        expected_related_authority = target_probe._expected_authority_document()
        if (
            expected_query is None
            or self.target_query_document != expected_query
            or self.target_query_hash != canonical_sha256(expected_query)
            or self.target_query_strategy_document != expected_strategy
            or self.target_query_strategy_hash != canonical_sha256(expected_strategy)
            or self.target_iteration_input_document != expected_iteration
            or self.target_iteration_input_hash != canonical_sha256(expected_iteration)
            or self.related_target_authority_document != expected_related_authority
            or self.related_target_authority_hash != canonical_sha256(expected_related_authority)
        ):
            errors["target_query_hash"] = (
                "Short-name round-2 authority does not rebuild from the proposal."
            )
        authority = self._expected_authority_document()
        if (
            self.receipt_ref != f"related-short-name-validation-attempt:{self.id}"
            or self.operation_key != f"related-short-name-validation:{self.id}"
            or self.target_run_key != f"live-search-run:{study.id}:round:2"
            or self.authority_document != authority
            or self.authority_hash != canonical_sha256(authority)
        ):
            errors["authority_hash"] = "Short-name validation authority is noncanonical."

        target_run = self.target_search_run
        target_candidate = self.target_candidate_observation
        target_profile = self.target_profile_attempt
        if target_run is not None and (
            target_run.study_id != study.id
            or target_run.round_number != 2
            or target_run.run_key != self.target_run_key
            or target_run.query_document != self.target_query_document
            or target_run.query_hash != self.target_query_hash
            or target_run.query_strategy_hash != self.target_query_strategy_hash
        ):
            errors["target_search_run"] = "Short-name target SearchRun lineage mismatch."
        if self.status == RelatedEntityShortNameValidationStatus.RESERVED:
            if any(
                (
                    target_run is not None,
                    target_candidate is not None,
                    target_profile is not None,
                    self.committed_observation_id is not None,
                    self.started_at is not None,
                    self.profile_verified_at is not None,
                    self.completed_at is not None,
                    bool(self.error_code),
                    bool(self.result_document),
                    bool(self.result_hash),
                )
            ):
                errors["status"] = "Reserved short-name validation contains authority only."
        elif self.status == RelatedEntityShortNameValidationStatus.RUNNING:
            if (
                target_run is None
                or self.started_at is None
                or target_candidate is not None
                or target_profile is not None
                or self.committed_observation_id is not None
                or self.profile_verified_at is not None
                or self.completed_at is not None
                or self.error_code
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = "Running short-name validation contains only target START."
        elif self.status == RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED:
            if (
                target_run is None
                or target_candidate is None
                or target_profile is None
                or self.started_at is None
                or self.profile_verified_at is None
                or self.completed_at is not None
                or self.error_code
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = "Profile-verified proposal requires one exact target pair."
        elif self.status == RelatedEntityShortNameValidationStatus.SUCCEEDED:
            discovery = RelatedTargetDiscoveryAttempt.objects.filter(
                short_name_validation_attempt_id=self.id,
                organization_id=self.organization_id,
            ).first()
            expected_result = {
                "schema_version": "showra.related-entity-short-name-validation-result.v1",
                "authority_hash": self.authority_hash,
                "validation_attempt_ref": str(self.id),
                "receipt_ref": self.receipt_ref,
                "proposed_target_mention": self.proposed_target_mention,
                "proposed_target_mention_hash": self.proposed_target_mention_hash,
                "target_search_run_ref": str(self.target_search_run_id),
                "target_search_run_query_hash": self.target_query_hash,
                "target_candidate_observation_ref": str(self.target_candidate_observation_id),
                "target_candidate_observation_hash": (self.target_candidate_observation_hash),
                "target_profile_attempt_ref": str(self.target_profile_attempt_id),
                "target_profile_result_hash": self.target_profile_result_hash,
                "target_profile_allowlist_hash": self.target_profile_allowlist_hash,
                "resolved_legal_name": self.resolved_legal_name,
                "geographic_region": self.geographic_region,
                "official_domain_hint": self.official_domain_hint,
                "committed_observation_ref": str(self.committed_observation_id),
                "committed_observation_result_hash": (self.predicted_observation_result_hash),
                "related_target_discovery_ref": (
                    str(discovery.id) if discovery is not None else None
                ),
                "related_target_discovery_result_hash": (
                    discovery.result_hash if discovery is not None else None
                ),
                "qualification_grants": [],
                "customer_side_effect_count": 0,
                "external_write_count": 0,
            }
            if (
                target_run is None
                or target_candidate is None
                or target_profile is None
                or self.committed_observation_id != self.predicted_observation_id
                or discovery is None
                or discovery.id != self.predicted_related_target_discovery_id
                or discovery.status != SearchAttemptStatus.SUCCEEDED
                or self.started_at is None
                or self.profile_verified_at is None
                or self.completed_at is None
                or bool(self.error_code)
                or self.result_document != expected_result
                or self.result_hash != canonical_sha256(expected_result)
            ):
                errors["status"] = "Committed short-name validation receipt is incomplete."
        elif self.status in {
            RelatedEntityShortNameValidationStatus.FAILED_TERMINAL,
            RelatedEntityShortNameValidationStatus.AMBIGUOUS,
            RelatedEntityShortNameValidationStatus.CANCELLED,
        }:
            if (
                self.completed_at is None
                or not self.error_code
                or self.completed_at < self.reserved_at
                or (target_run is None and self.started_at is not None)
                or (
                    target_run is not None
                    and (
                        self.started_at is None
                        or self.completed_at < self.started_at
                        or target_run.status == SearchRunStatus.RUNNING
                    )
                )
                or self.profile_verified_at is not None
                or target_candidate is not None
                or target_profile is not None
                or self.committed_observation_id is not None
                or self.result_document
                or self.result_hash
            ):
                errors["status"] = "Terminal short-name validation preserves no fact result."
        else:
            errors["status"] = "Short-name validation status is invalid."

        if target_candidate is not None and target_profile is not None:
            profile_result = target_profile.result_document
            if (
                target_candidate.search_run_id != self.target_search_run_id
                or target_profile.parent_search_attempt.search_run_id != self.target_search_run_id
                or target_profile.parent_search_attempt_id
                != target_candidate.page_receipt.search_attempt_id
                or target_profile.status != SearchAttemptStatus.SUCCEEDED
                or not target_profile.provider_receipt_verified
                or target_profile.canonical_candidate_ref != target_candidate.provider_candidate_ref
                or profile_result.get("security_short_name") != self.proposed_target_mention
                or target_candidate.legal_name_hint != profile_result.get("legal_name")
                or target_candidate.jurisdiction_hint != profile_result.get("geographic_region")
                or self.target_candidate_observation_hash != target_candidate.observation_hash
                or self.target_profile_result_hash != target_profile.result_hash
                or self.target_profile_allowlist_hash
                != profile_result.get("allowlisted_profile_hash")
                or self.resolved_legal_name != profile_result.get("legal_name")
                or self.geographic_region != profile_result.get("geographic_region")
                or self.official_domain_hint != profile_result.get("official_domain_hint")
            ):
                errors["target_profile_attempt"] = (
                    "CNInfo Profile must exactly resolve the proposed security short name."
                )
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = (
                "Short-name validation cannot cause customer-side effects."
            )
        if errors:
            raise ValidationError(errors)


class JiangsuRegistryIdentifierDiscoveryAttempt(LiveShadowLedgerModel):
    """Observation-bound pre-I/O ledger for one name-only official lookup."""

    related_target_discovery = models.OneToOneField(
        RelatedTargetDiscoveryAttempt,
        on_delete=models.PROTECT,
        related_name="registry_identifier_discovery_attempt",
    )
    related_entity_observation = models.ForeignKey(
        RelatedEntityObservationAttempt,
        on_delete=models.PROTECT,
        related_name="registry_identifier_discovery_attempts",
    )
    target_candidate_observation = models.OneToOneField(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="registry_identifier_discovery_attempt",
    )
    target_profile_attempt = models.OneToOneField(
        CninfoIssuerProfileAttempt,
        on_delete=models.PROTECT,
        related_name="registry_identifier_discovery_attempt",
    )
    operation_key = models.CharField(
        max_length=180,
        unique=True,
        validators=[ledger_identifier_validator],
    )
    authority_ref = models.CharField(
        max_length=180,
        validators=[ledger_identifier_validator],
    )
    authority_document = models.JSONField()
    authority_hash = models.CharField(max_length=71, validators=[sha256_validator])
    provider_id = models.CharField(max_length=128)
    provider_version = models.CharField(max_length=128)
    source_id = models.CharField(max_length=128)
    provider_config_hash = models.CharField(max_length=71, validators=[sha256_validator])
    source_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    network_policy_hash = models.CharField(max_length=71, validators=[sha256_validator])
    receipt_key_id = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    receipt_key_version = models.CharField(
        max_length=128,
        validators=[ledger_identifier_validator],
    )
    related_target_discovery_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_entity_observation_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_profile_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    legal_name = models.CharField(max_length=200)
    jurisdiction = models.CharField(max_length=16, default="CN-JS", editable=False)
    request_nonce = models.CharField(max_length=71, validators=[sha256_validator])
    request_document = models.JSONField()
    request_hash = models.CharField(max_length=71, validators=[sha256_validator])
    reserved_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField()
    network_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=SearchAttemptStatus,
        default=SearchAttemptStatus.RESERVED,
    )
    error_code = models.CharField(
        max_length=128,
        blank=True,
        validators=[reason_code_validator],
    )
    result_document = models.JSONField(default=dict, blank=True)
    result_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    identifier_document_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_payload_hash = models.CharField(
        max_length=71,
        blank=True,
        validators=[sha256_validator],
    )
    provider_receipt_verified = models.BooleanField(default=False)
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(reservation_expires_at__gt=models.F("reserved_at")),
                name="market_jiangsu_identifier_reservation_valid",
            ),
            models.CheckConstraint(
                condition=Q(jurisdiction="CN-JS"),
                name="market_jiangsu_identifier_jurisdiction_exact",
            ),
            models.CheckConstraint(
                condition=Q(
                    customer_side_effects=False,
                    customer_write_operations=False,
                ),
                name="market_jiangsu_identifier_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field_name, related in (
            ("related_target_discovery", self.related_target_discovery),
            ("related_entity_observation", self.related_entity_observation),
            ("target_candidate_observation", self.target_candidate_observation),
            ("target_profile_attempt", self.target_profile_attempt),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name
                    not in {
                        "id",
                        "created_at",
                        "updated_at",
                        "network_started_at",
                        "completed_at",
                        "status",
                        "error_code",
                        "result_document",
                        "result_hash",
                        "identifier_document_hash",
                        "provider_receipt_payload_hash",
                        "provider_receipt_verified",
                    }
                ),
            )
        )
        from providers.jiangsu_registry_identifier_discovery import (
            JiangsuRegistryIdentifierDiscoveryRequestV1,
            JiangsuRegistryIdentifierDiscoveryResultV1,
        )
        from providers.jiangsu_registry_identifier_discovery_authority import (
            JiangsuRegistryIdentifierDiscoveryAuthorityV1,
        )

        authority = request = result = None
        try:
            authority = JiangsuRegistryIdentifierDiscoveryAuthorityV1.model_validate_json(
                json.dumps(self.authority_document, ensure_ascii=False)
            )
            request = JiangsuRegistryIdentifierDiscoveryRequestV1.model_validate_json(
                json.dumps(self.request_document, ensure_ascii=False)
            )
        except (TypeError, ValueError):
            errors["request_document"] = "Identifier authority/request is invalid."
        if authority is not None and (
            authority.model_dump(mode="json") != self.authority_document
            or authority.authority_ref != self.authority_ref
            or authority.authority_hash != self.authority_hash
            or authority.provider_id != self.provider_id
            or authority.provider_version != self.provider_version
            or authority.source_id != self.source_id
            or authority.provider_config_hash != self.provider_config_hash
            or authority.source_policy_hash != self.source_policy_hash
            or authority.network_policy_hash != self.network_policy_hash
            or authority.receipt_key_id != self.receipt_key_id
            or authority.receipt_key_version != self.receipt_key_version
            or authority.jurisdiction != self.jurisdiction
            or not authority.admitted_at <= self.reserved_at < authority.expires_at
            or self.reservation_expires_at > authority.expires_at
        ):
            errors["authority_hash"] = "Identifier authority lineage mismatch."
        discovery = self.related_target_discovery
        try:
            from market_research.related_target_discovery_exact_operation import (
                load_committed_related_target_discovery_v1,
            )

            committed = load_committed_related_target_discovery_v1(
                organization_id=self.organization_id,
                related_target_discovery_attempt_id=discovery.id,
                target_candidate_observation_id=self.target_candidate_observation_id,
            )
        except Exception:
            committed = None
            errors["related_target_discovery"] = (
                "Identifier lookup requires one committed related-target discovery."
            )
        if committed is not None and (
            committed.related_entity_observation_id != self.related_entity_observation_id
            or committed.target_profile_attempt_id != self.target_profile_attempt_id
            or committed.target_candidate_observation_hash != self.target_candidate_observation_hash
            or committed.target_profile_result_hash != self.target_profile_result_hash
            or committed.result_hash != self.related_target_discovery_result_hash
            or committed.related_entity_observation_result_hash
            != self.related_entity_observation_result_hash
            or committed.legal_name != self.legal_name
            or committed.geographic_region != self.jurisdiction
        ):
            errors["related_target_discovery"] = (
                "Identifier lookup lineage disagrees with target discovery."
            )
        if request is not None and (
            request.model_dump(mode="json") != self.request_document
            or canonical_sha256(self.request_document) != self.request_hash
            or request.identifier_lookup_attempt_ref != str(self.id)
            or request.provider_binding_ref != self.authority_ref
            or request.related_entity_observation_ref != str(self.related_entity_observation_id)
            or request.related_entity_observation_hash
            != self.related_entity_observation_result_hash
            or request.target_profile_attempt_ref != str(self.target_profile_attempt_id)
            or request.target_profile_result_hash != self.target_profile_result_hash
            or request.target_candidate_observation_ref != str(self.target_candidate_observation_id)
            or request.target_candidate_observation_hash != self.target_candidate_observation_hash
            or request.legal_name != self.legal_name
            or request.jurisdiction != self.jurisdiction
            or request.request_nonce != self.request_nonce
        ):
            errors["request_hash"] = "Identifier request hash mismatch."
        if self.reservation_expires_at <= self.reserved_at:
            errors["reservation_expires_at"] = "Identifier reservation must be positive."
        if self.status == SearchAttemptStatus.RESERVED:
            if (
                self.network_started_at is not None
                or self.completed_at is not None
                or self.error_code
                or self.result_document
                or self.result_hash
                or self.identifier_document_hash
                or self.provider_receipt_payload_hash
                or self.provider_receipt_verified
            ):
                errors["status"] = "Reserved identifier lookup contains no I/O/result."
        elif self.status == SearchAttemptStatus.RUNNING:
            if (
                self.network_started_at is None
                or self.completed_at is not None
                or self.error_code
                or self.result_document
                or self.result_hash
                or self.identifier_document_hash
                or self.provider_receipt_payload_hash
                or self.provider_receipt_verified
            ):
                errors["status"] = "Running identifier lookup contains only START."
        elif self.status == SearchAttemptStatus.SUCCEEDED:
            try:
                result = JiangsuRegistryIdentifierDiscoveryResultV1.model_validate_json(
                    json.dumps(
                        {**self.result_document, "result_hash": self.result_hash},
                        ensure_ascii=False,
                    )
                )
            except (TypeError, ValueError):
                errors["result_document"] = "Identifier result contract is invalid."
            if (
                result is None
                or self.network_started_at is None
                or self.completed_at is None
                or self.error_code
                or not self.provider_receipt_verified
                or canonical_sha256(self.result_document) != self.result_hash
                or result.identifier_lookup_attempt_ref != str(self.id)
                or result.provider_binding_ref != self.authority_ref
                or result.request_hash != self.request_hash
                or result.legal_name != self.legal_name
                or result.jurisdiction != self.jurisdiction
                or result.identifier_document_hash != self.identifier_document_hash
                or result.provider_receipt_payload_hash != self.provider_receipt_payload_hash
                or result.receipt_key_id != self.receipt_key_id
                or result.receipt_key_version != self.receipt_key_version
                or result.evidence_level != "OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"
                or result.semantic_grants != ()
                or result.official_domain is not None
            ):
                errors["status"] = "Identifier success requires one exact receipt."
        elif self.status in {
            SearchAttemptStatus.FAILED_RETRYABLE,
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.AMBIGUOUS,
            SearchAttemptStatus.CANCELLED,
        }:
            if (
                self.completed_at is None
                or not self.error_code
                or self.result_document
                or self.result_hash
                or self.identifier_document_hash
                or self.provider_receipt_payload_hash
                or self.provider_receipt_verified
            ):
                errors["status"] = "Identifier failure preserves no result."
        else:
            errors["status"] = "Identifier lookup lifecycle is invalid."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "Identifier lookup is read-only."
        if errors:
            raise ValidationError(errors)


class LegalEntityIdentity(LiveShadowLedgerModel):
    legal_name = models.CharField(max_length=500)
    normalized_legal_name = models.CharField(max_length=500)
    jurisdiction = models.CharField(max_length=64)
    registration_identifier = models.CharField(max_length=128, null=True, blank=True)
    official_domain = models.CharField(max_length=253, null=True, blank=True)
    operating_status = models.CharField(
        max_length=16,
        choices=LegalEntityOperatingStatus,
        default=LegalEntityOperatingStatus.UNKNOWN,
    )
    verification_evidence = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="verified_legal_entities",
    )
    verified_at = models.DateTimeField()
    identity_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "jurisdiction", "registration_identifier"],
                condition=Q(registration_identifier__isnull=False),
                name="market_research_unique_registration_identity",
            ),
            models.UniqueConstraint(
                fields=["organization", "official_domain"],
                condition=Q(official_domain__isnull=False),
                name="market_research_unique_official_domain",
            ),
            models.CheckConstraint(
                condition=(
                    Q(registration_identifier__isnull=False) | Q(official_domain__isnull=False)
                ),
                name="market_research_entity_has_stable_key",
            ),
            models.CheckConstraint(
                condition=Q(operating_status__in=LegalEntityOperatingStatus.values),
                name="market_research_entity_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "jurisdiction", "normalized_legal_name"],
                name="market_entity_name_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(
            self,
            "verification_evidence",
            self.verification_evidence,
        )
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if not self.registration_identifier and not self.official_domain:
            errors["registration_identifier"] = "A registration ID or official domain is required."
        if self.verification_evidence.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD:
            errors["verification_evidence"] = (
                "Legal entity verification requires an official registry record."
            )
        registry_attempt = self.verification_evidence.official_registry_attempt
        if registry_attempt is not None:
            registry_result = profile_result = None
            try:
                from market_research.cninfo_issuer_profile_exact_operation import (
                    load_committed_cninfo_issuer_profile_evidence_v1,
                )
                from market_research.jiangsu_official_registry_exact_operation import (
                    load_committed_jiangsu_official_registry_evidence_v1,
                )

                registry_evidence = load_committed_jiangsu_official_registry_evidence_v1(
                    organization_id=self.organization_id,
                    registry_attempt_id=registry_attempt.id,
                )
                registry_result = registry_evidence.result
                profile_result = load_committed_cninfo_issuer_profile_evidence_v1(
                    organization_id=self.organization_id,
                    profile_attempt_id=registry_evidence.profile_attempt_id,
                    candidate_observation_id=(registry_evidence.candidate_observation_id),
                ).result
            except Exception:
                errors["verification_evidence"] = (
                    "Identity registry/profile exact-operation lineage is incomplete."
                )
            if (
                registry_result is not None
                and profile_result is not None
                and (
                    self.verification_evidence.receipt_lineage_kind
                    != EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY
                    or self.legal_name != registry_result.legal_name
                    or self.registration_identifier != registry_result.registration_identifier
                    or self.jurisdiction != registry_result.jurisdiction
                    or self.operating_status != registry_result.operating_status
                    or self.official_domain != profile_result.official_domain_hint
                    or self.verified_at < registry_result.captured_at
                    or self.verified_at < profile_result.captured_at
                )
            ):
                errors["verification_evidence"] = (
                    "Identity fields do not match distinct registry/profile sources."
                )
        identity_document = {
            "jurisdiction": self.jurisdiction,
            "legal_name": self.legal_name,
            "normalized_legal_name": self.normalized_legal_name,
            "official_domain": self.official_domain,
            "operating_status": self.operating_status,
            "registration_identifier": self.registration_identifier,
            "verification_evidence_id": str(self.verification_evidence_id),
            "verified_at": self.verified_at.isoformat(),
        }
        if canonical_sha256(identity_document) != self.identity_hash:
            errors["identity_hash"] = "Identity hash does not match frozen identity fields."
        if errors:
            raise ValidationError(errors)


class LegalEntityIdentityEvidenceBundle(LiveShadowLedgerModel):
    """Explicit two-source application receipt for one legal entity identity."""

    candidate_observation = models.OneToOneField(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="identity_evidence_bundle",
    )
    legal_entity = models.OneToOneField(
        LegalEntityIdentity,
        on_delete=models.PROTECT,
        related_name="identity_evidence_bundle",
    )
    registry_snapshot = models.OneToOneField(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="identity_evidence_bundle",
    )
    registry_attempt = models.OneToOneField(
        JiangsuOfficialRegistryAttempt,
        on_delete=models.PROTECT,
        related_name="identity_evidence_bundle",
    )
    issuer_profile_attempt = models.OneToOneField(
        CninfoIssuerProfileAttempt,
        on_delete=models.PROTECT,
        related_name="identity_evidence_bundle",
    )
    candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    registry_result_hash = models.CharField(max_length=71, validators=[sha256_validator])
    registry_document_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    issuer_profile_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    issuer_profile_allowlist_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    registry_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    legal_entity_hash = models.CharField(max_length=71, validators=[sha256_validator])
    application_document = models.JSONField()
    application_hash = models.CharField(max_length=71, validators=[sha256_validator])
    applied_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(customer_side_effects=False, customer_write_operations=False),
                name="market_research_identity_evidence_bundle_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = {}
        for field_name, related in (
            ("candidate_observation", self.candidate_observation),
            ("legal_entity", self.legal_entity),
            ("registry_snapshot", self.registry_snapshot),
            ("registry_attempt", self.registry_attempt),
            ("issuer_profile_attempt", self.issuer_profile_attempt),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        registry = profile = None
        try:
            from market_research.cninfo_issuer_profile_exact_operation import (
                load_committed_cninfo_issuer_profile_evidence_v1,
            )
            from market_research.jiangsu_official_registry_exact_operation import (
                load_committed_jiangsu_official_registry_evidence_v1,
            )

            registry = load_committed_jiangsu_official_registry_evidence_v1(
                organization_id=self.organization_id,
                registry_attempt_id=self.registry_attempt_id,
            )
            profile = load_committed_cninfo_issuer_profile_evidence_v1(
                organization_id=self.organization_id,
                profile_attempt_id=self.issuer_profile_attempt_id,
                candidate_observation_id=self.candidate_observation_id,
            )
        except Exception:
            errors["registry_attempt"] = "Identity bundle sources are not committed."
        if registry is not None and profile is not None:
            result = registry.result
            profile_result = profile.result
            if (
                registry.candidate_observation_id != self.candidate_observation_id
                or registry.profile_attempt_id != self.issuer_profile_attempt_id
                or registry.registry_result_hash != self.registry_result_hash
                or registry.registry_document_hash != self.registry_document_hash
                or profile.profile_result_hash != self.issuer_profile_result_hash
                or profile_result.allowlisted_profile_hash != self.issuer_profile_allowlist_hash
                or self.candidate_observation.observation_hash != self.candidate_observation_hash
                or self.registry_snapshot.official_registry_attempt_id != self.registry_attempt_id
                or self.registry_snapshot.snapshot_hash != self.registry_snapshot_hash
                or self.registry_snapshot.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
                or not self.registry_snapshot.fetch_receipt_verified
                or self.legal_entity.verification_evidence_id != self.registry_snapshot_id
                or self.legal_entity.identity_hash != self.legal_entity_hash
                or self.candidate_observation.resolved_identity_id != self.legal_entity_id
                or self.legal_entity.legal_name != result.legal_name
                or self.legal_entity.registration_identifier != result.registration_identifier
                or self.legal_entity.jurisdiction != result.jurisdiction
                or self.legal_entity.operating_status != result.operating_status
                or self.legal_entity.official_domain != profile_result.official_domain_hint
                or self.applied_at < result.captured_at
                or self.applied_at < profile_result.captured_at
            ):
                errors["application_hash"] = "Identity bundle exact lineage mismatch."
        expected_document = {
            "schema_version": "showra.jiangsu-registry-identity-application.v1",
            "candidate_observation_ref": str(self.candidate_observation_id),
            "candidate_observation_hash": self.candidate_observation_hash,
            "registry_attempt_ref": str(self.registry_attempt_id),
            "registry_result_hash": self.registry_result_hash,
            "registry_document_hash": self.registry_document_hash,
            "issuer_profile_attempt_ref": str(self.issuer_profile_attempt_id),
            "issuer_profile_result_hash": self.issuer_profile_result_hash,
            "issuer_profile_allowlist_hash": self.issuer_profile_allowlist_hash,
            "registry_snapshot_ref": str(self.registry_snapshot_id),
            "registry_snapshot_hash": self.registry_snapshot_hash,
            "legal_entity_ref": str(self.legal_entity_id),
            "legal_entity_hash": self.legal_entity_hash,
            "receipt_lineage_kind": "JIANGSU_OFFICIAL_REGISTRY",
            "registry_fact_scope": [
                "JURISDICTION",
                "LEGAL_NAME",
                "OPERATING_STATUS",
                "REGISTRATION_IDENTIFIER",
            ],
            "issuer_profile_fact_scope": ["GEOGRAPHIC_REGION", "OFFICIAL_DOMAIN_HINT"],
            "applied_at": self.applied_at.isoformat(),
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        if (
            self.application_document != expected_document
            or canonical_sha256(expected_document) != self.application_hash
        ):
            errors["application_hash"] = "Identity application hash mismatch."
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = "Identity application is read-only."
        if errors:
            raise ValidationError(errors)


class LegalEntityAlias(LiveShadowLedgerModel):
    legal_entity = models.ForeignKey(
        LegalEntityIdentity,
        on_delete=models.PROTECT,
        related_name="aliases",
    )
    jurisdiction = models.CharField(max_length=64)
    alias_type = models.CharField(max_length=32, choices=LegalEntityAliasType)
    alias_value = models.CharField(max_length=500)
    normalized_alias = models.CharField(max_length=500)
    source_evidence = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="legal_entity_aliases",
    )
    alias_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "jurisdiction", "alias_type", "normalized_alias"],
                name="market_research_unique_legal_entity_alias",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "jurisdiction", "normalized_alias"],
                name="market_entity_alias_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "legal_entity", self.legal_entity)
        errors.update(_related_scope_errors(self, "source_evidence", self.source_evidence))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if self.jurisdiction != self.legal_entity.jurisdiction:
            errors["jurisdiction"] = "Alias jurisdiction must match the legal entity."
        alias_document = {
            "alias_type": self.alias_type,
            "alias_value": self.alias_value,
            "jurisdiction": self.jurisdiction,
            "legal_entity_id": str(self.legal_entity_id),
            "normalized_alias": self.normalized_alias,
            "source_evidence_id": str(self.source_evidence_id),
        }
        if canonical_sha256(alias_document) != self.alias_hash:
            errors["alias_hash"] = "Alias hash does not match frozen alias fields."
        if errors:
            raise ValidationError(errors)


class BuyerSignalObservation(LiveShadowLedgerModel):
    legal_entity = models.ForeignKey(
        LegalEntityIdentity,
        on_delete=models.PROTECT,
        related_name="buyer_signal_observations",
    )
    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="buyer_signal_observations",
    )
    source_evidence = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="buyer_signal_observations",
    )
    signal_type = models.CharField(max_length=32, choices=BuyerSignalType)
    signal_identifier = models.CharField(max_length=255)
    published_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    captured_at = models.DateTimeField()
    observation_document = models.JSONField()
    observation_hash = models.CharField(max_length=71, validators=[sha256_validator])

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "legal_entity", "signal_type", "signal_identifier"],
                name="market_research_unique_buyer_signal",
            ),
            models.CheckConstraint(
                condition=Q(signal_type__in=BuyerSignalType.values),
                name="market_research_buyer_signal_type_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__isnull=True)
                    | Q(published_at__isnull=True)
                    | Q(expires_at__gt=models.F("published_at"))
                ),
                name="market_research_buyer_signal_expiry_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "legal_entity", self.legal_entity)
        errors.update(
            _related_scope_errors(self, "candidate_observation", self.candidate_observation)
        )
        errors.update(_related_scope_errors(self, "source_evidence", self.source_evidence))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if self.candidate_observation.resolved_identity_id != self.legal_entity_id:
            errors["candidate_observation"] = "Buyer signal candidate must resolve to this entity."
        if self.source_evidence.candidate_observation_id != self.candidate_observation_id:
            errors["source_evidence"] = "Buyer signal evidence must belong to its candidate."
        if self.source_evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT:
            errors["source_evidence"] = "Buyer signals require a fetched origin snapshot."
        if not isinstance(self.observation_document, dict) or not self.observation_document:
            errors["observation_document"] = "Buyer signal observation must be a JSON object."
        elif canonical_sha256(self.observation_document) != self.observation_hash:
            errors["observation_hash"] = "Buyer signal hash does not match its document."
        if (
            self.expires_at is not None
            and self.published_at is not None
            and self.expires_at <= self.published_at
        ):
            errors["expires_at"] = "Buyer signal expiry must be after publication."
        if errors:
            raise ValidationError(errors)


class ShadowQualificationDecision(LiveShadowLedgerModel):
    search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="qualification_decisions",
    )
    legal_entity = models.ForeignKey(
        LegalEntityIdentity,
        on_delete=models.PROTECT,
        related_name="qualification_decisions",
    )
    buyer_signal = models.ForeignKey(
        BuyerSignalObservation,
        on_delete=models.PROTECT,
        related_name="qualification_decisions",
        null=True,
        blank=True,
    )
    decision_version = models.PositiveBigIntegerField(default=1)
    rule_version = models.CharField(max_length=128)
    legal_entity_status_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    registration_identity_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    official_domain_ownership_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    direct_account_role_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    one_hop_downstream_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    make_or_buy_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    active_buyer_signal_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    signal_freshness_predicate = models.CharField(max_length=8, choices=PredicateOutcome)
    qualification_level = models.CharField(max_length=32, choices=QualificationLevel)
    recommendation = models.CharField(max_length=16, choices=ShadowRecommendation)
    reason_codes = models.JSONField(default=list)
    evaluated_at = models.DateTimeField()
    decision_input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    decision_hash = models.CharField(max_length=71, validators=[sha256_validator])
    shadow_only = models.BooleanField(default=True, editable=False)
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "search_run", "legal_entity", "decision_version"],
                name="market_research_unique_qualification_version",
            ),
            models.CheckConstraint(
                condition=Q(qualification_level__in=QualificationLevel.values),
                name="market_research_qualification_level_valid",
            ),
            models.CheckConstraint(
                condition=Q(recommendation__in=ShadowRecommendation.values),
                name="market_research_recommendation_valid",
            ),
            models.CheckConstraint(
                condition=Q(shadow_only=True, customer_side_effects=False),
                name="market_research_decision_shadow_only",
            ),
        ]
        ordering = ("-decision_version", "-created_at", "-id")

    @property
    def predicate_outcomes(self) -> dict[str, str]:
        return {
            code: getattr(self, field_name) for code, field_name in PREDICATE_FIELD_NAMES.items()
        }

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "search_run", self.search_run)
        errors.update(_related_scope_errors(self, "legal_entity", self.legal_entity))
        if self.buyer_signal_id:
            errors.update(_related_scope_errors(self, "buyer_signal", self.buyer_signal))
            if self.buyer_signal.legal_entity_id != self.legal_entity_id:
                errors["buyer_signal"] = "Buyer signal must belong to the qualified entity."
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        expected_level, expected_recommendation = derive_qualification(self.predicate_outcomes)
        if self.qualification_level != expected_level:
            errors["qualification_level"] = "Qualification level does not match predicates."
        if self.recommendation != expected_recommendation:
            errors["recommendation"] = "Shadow recommendation does not match predicates."
        if (
            self.recommendation == ShadowRecommendation.CANARY_CANDIDATE
            and not self.buyer_signal_id
        ):
            errors["buyer_signal"] = "CANARY_CANDIDATE requires an active buyer signal."
        if self.shadow_only is not True or self.customer_side_effects:
            errors["shadow_only"] = "Qualification decisions are read-only Shadow advice."
        if not isinstance(self.reason_codes, list) or any(
            not isinstance(code, str) or not code for code in self.reason_codes
        ):
            errors["reason_codes"] = "Reason codes must be a JSON array of non-empty strings."
        decision_document = {
            "decision_input_hash": self.decision_input_hash,
            "decision_version": self.decision_version,
            "qualification_level": self.qualification_level,
            "reason_codes": self.reason_codes,
            "recommendation": self.recommendation,
            "shadow_only": self.shadow_only,
        }
        if canonical_sha256(decision_document) != self.decision_hash:
            errors["decision_hash"] = "Decision hash does not match frozen decision fields."
        if errors:
            raise ValidationError(errors)


class LiveShadowStrategyDecision(LiveShadowLedgerModel):
    study = models.ForeignKey(
        LiveShadowStudy,
        on_delete=models.PROTECT,
        related_name="strategy_decisions",
    )
    search_run = models.OneToOneField(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="strategy_decision",
    )
    round_number = models.PositiveSmallIntegerField()
    action = models.CharField(max_length=16, choices=LiveShadowStrategyAction)
    reason_codes = models.JSONField(default=list)
    decision_input_document = models.JSONField()
    decision_input_hash = models.CharField(max_length=71, validators=[sha256_validator])
    decision_document = models.JSONField(default=dict)
    decision_hash = models.CharField(max_length=71, validators=[sha256_validator])
    next_query_strategy_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
        null=True,
        blank=True,
    )
    next_scheduled_for = models.DateTimeField(null=True, blank=True)
    evaluated_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(action__in=LiveShadowStrategyAction.values),
                name="market_research_strategy_action_valid",
            ),
            models.CheckConstraint(
                condition=Q(round_number__gte=1),
                name="market_research_strategy_round_positive",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_strategy_read_only",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action=LiveShadowStrategyAction.ITERATE,
                        next_query_strategy_hash__isnull=False,
                        next_scheduled_for__isnull=False,
                    )
                    | Q(
                        action__in=[
                            LiveShadowStrategyAction.STOP,
                            LiveShadowStrategyAction.INCONCLUSIVE,
                        ],
                        next_query_strategy_hash__isnull=True,
                        next_scheduled_for__isnull=True,
                    )
                ),
                name="market_research_strategy_next_step_valid",
            ),
        ]
        ordering = ("study_id", "round_number", "id")

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "study", self.study)
        errors.update(_related_scope_errors(self, "search_run", self.search_run))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        if (
            self.search_run.study_id != self.study_id
            or self.search_run.round_number != self.round_number
        ):
            errors["search_run"] = "Strategy decision must preserve study/round lineage."
        if self.search_run.status == SearchRunStatus.RUNNING:
            errors["search_run"] = "Strategy decisions require a terminal search run."
        if not isinstance(self.reason_codes, list) or self.reason_codes != sorted(
            set(self.reason_codes)
        ):
            errors["reason_codes"] = "Strategy reason codes must be sorted and unique."
        if not isinstance(self.decision_input_document, dict):
            errors["decision_input_document"] = "Strategy input must be a JSON object."
        elif canonical_sha256(self.decision_input_document) != self.decision_input_hash:
            errors["decision_input_hash"] = "Strategy input hash mismatch."
        decision_document = {
            "action": self.action,
            "decision_input_hash": self.decision_input_hash,
            "evaluated_at": self.evaluated_at.isoformat(),
            "next_query_strategy_hash": self.next_query_strategy_hash,
            "next_scheduled_for": (
                self.next_scheduled_for.isoformat() if self.next_scheduled_for else None
            ),
            "reason_codes": self.reason_codes,
            "round_number": self.round_number,
            "search_run_id": str(self.search_run_id),
            "study_id": str(self.study_id),
        }
        if self.decision_document != decision_document:
            errors["decision_document"] = "Strategy decision document mismatch."
        if canonical_sha256(decision_document) != self.decision_hash:
            errors["decision_hash"] = "Strategy decision hash mismatch."
        if self.action == LiveShadowStrategyAction.ITERATE:
            if self.round_number >= self.study.planned_round_count:
                errors["action"] = "The final planned round cannot ITERATE."
            if self.next_query_strategy_hash is None or self.next_scheduled_for is None:
                errors["next_query_strategy_hash"] = "ITERATE requires the next frozen plan."
        elif self.next_query_strategy_hash is not None or self.next_scheduled_for is not None:
            errors["next_query_strategy_hash"] = "Terminal decisions cannot schedule a next round."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Strategy decisions cannot authorize a send."
        if errors:
            raise ValidationError(errors)


class QualificationEvidenceLink(LiveShadowLedgerModel):
    decision = models.ForeignKey(
        ShadowQualificationDecision,
        on_delete=models.PROTECT,
        related_name="evidence_links",
    )
    predicate_code = models.CharField(max_length=40, choices=QualificationPredicate)
    evidence_snapshot = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="qualification_links",
    )

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "decision", "predicate_code", "evidence_snapshot"],
                name="market_research_unique_predicate_evidence",
            ),
            models.CheckConstraint(
                condition=Q(predicate_code__in=QualificationPredicate.values),
                name="market_research_predicate_code_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors = _related_scope_errors(self, "decision", self.decision)
        errors.update(_related_scope_errors(self, "evidence_snapshot", self.evidence_snapshot))
        errors.update(
            _immutable_errors(
                self,
                ("decision_id", "predicate_code", "evidence_snapshot_id"),
            )
        )
        if (
            self.evidence_snapshot.evidence_level
            not in PREDICATE_EVIDENCE_LEVELS[self.predicate_code]
        ):
            errors["evidence_snapshot"] = (
                "Evidence level is not permitted for this qualification predicate."
            )
        if errors:
            raise ValidationError(errors)


class QualificationRelatedEntityEvidenceLink(LiveShadowLedgerModel):
    """Immutable cross-candidate evidence for the three direct-account predicates.

    The origin snapshot belongs to the disclosed source issuer.  A separately
    committed related-entity observation maps one exact source span to the
    qualification target, whose identity remains closed by its own registry /
    issuer-profile bundle.  Keeping this separate from
    ``QualificationEvidenceLink`` preserves the latter's same-entity invariant.
    """

    decision = models.ForeignKey(
        ShadowQualificationDecision,
        on_delete=models.PROTECT,
        related_name="related_entity_evidence_links",
    )
    predicate_code = models.CharField(max_length=40, choices=QualificationPredicate)
    source_search_run = models.ForeignKey(
        SearchRun,
        on_delete=models.PROTECT,
        related_name="qualification_related_entity_evidence_links",
    )
    source_candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="qualification_related_entity_source_links",
    )
    target_candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="qualification_related_entity_target_links",
    )
    evidence_snapshot = models.ForeignKey(
        SourceEvidenceSnapshot,
        on_delete=models.PROTECT,
        related_name="qualification_related_entity_links",
    )
    related_entity_observation = models.ForeignKey(
        RelatedEntityObservationAttempt,
        on_delete=models.PROTECT,
        related_name="qualification_evidence_links",
    )
    target_identity_bundle = models.ForeignKey(
        LegalEntityIdentityEvidenceBundle,
        on_delete=models.PROTECT,
        related_name="qualification_related_entity_links",
    )
    source_search_run_query_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_search_run_study_scope_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    source_candidate_ref_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_candidate_observation_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_identity_bundle_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    evidence_snapshot_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    evidence_content_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    evidence_text_span_set_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_entity_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_entity_target_mention_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_target_discovery_attempt = models.ForeignKey(
        "RelatedTargetDiscoveryAttempt",
        on_delete=models.PROTECT,
        related_name="qualification_evidence_links",
    )
    related_target_discovery_result_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_target_discovery_authority_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    related_target_discovery_lineage_hash = models.CharField(
        max_length=71,
        validators=[sha256_validator],
    )
    target_discovery_receipt_lineage_kind = models.CharField(
        max_length=32,
        default="RELATED_TARGET_DISCOVERY",
        editable=False,
    )
    application_document = models.JSONField()
    application_hash = models.CharField(max_length=71, validators=[sha256_validator])
    customer_side_effects = models.BooleanField(default=False, editable=False)
    customer_write_operations = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "decision", "predicate_code"],
                name="market_research_unique_related_predicate_evidence",
            ),
            models.CheckConstraint(
                condition=Q(
                    predicate_code__in=[
                        QualificationPredicate.DIRECT_ACCOUNT_ROLE,
                        QualificationPredicate.ONE_HOP_DOWNSTREAM,
                        QualificationPredicate.MAKE_OR_BUY,
                    ]
                ),
                name="market_research_related_predicate_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    customer_side_effects=False,
                    customer_write_operations=False,
                    target_discovery_receipt_lineage_kind=("RELATED_TARGET_DISCOVERY"),
                ),
                name="market_research_related_evidence_read_only",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        for field_name, related in (
            ("decision", self.decision),
            ("source_search_run", self.source_search_run),
            ("source_candidate_observation", self.source_candidate_observation),
            ("target_candidate_observation", self.target_candidate_observation),
            ("evidence_snapshot", self.evidence_snapshot),
            ("related_entity_observation", self.related_entity_observation),
            (
                "related_target_discovery_attempt",
                self.related_target_discovery_attempt,
            ),
            ("target_identity_bundle", self.target_identity_bundle),
        ):
            errors.update(_related_scope_errors(self, field_name, related))
        errors.update(
            _immutable_errors(
                self,
                tuple(
                    field.name
                    for field in self._meta.concrete_fields
                    if field.name not in {"id", "created_at", "updated_at"}
                ),
            )
        )
        direct_predicates = {
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        }
        source_run = self.source_search_run
        target_run = self.decision.search_run
        source_candidate = self.source_candidate_observation
        target_candidate = self.target_candidate_observation
        evidence = self.evidence_snapshot
        related_observation = self.related_entity_observation
        target_discovery = self.related_target_discovery_attempt
        identity_bundle = self.target_identity_bundle
        if self.predicate_code not in direct_predicates:
            errors["predicate_code"] = "Cross-candidate evidence is direct-predicate only."
        if (
            source_candidate.search_run_id != source_run.id
            or evidence.candidate_observation_id != source_candidate.id
            or related_observation.source_candidate_observation_id != source_candidate.id
            or related_observation.source_evidence_snapshot_id != evidence.id
        ):
            errors["source_candidate_observation"] = (
                "Origin snapshot and related observation must share the source candidate."
            )
        if source_candidate.id == target_candidate.id:
            errors["target_candidate_observation"] = (
                "Related-entity evidence requires distinct source and target candidates."
            )
        if (
            target_candidate.search_run_id != target_run.id
            or target_candidate.resolved_identity_id != self.decision.legal_entity_id
            or identity_bundle.candidate_observation_id != target_candidate.id
            or identity_bundle.legal_entity_id != self.decision.legal_entity_id
        ):
            errors["target_candidate_observation"] = (
                "Target candidate and identity bundle must close the decision entity."
            )
        if (
            source_run.study_id != target_run.study_id
            or source_run.mandate_id != target_run.mandate_id
            or source_run.mandate_version != target_run.mandate_version
            or source_run.runtime_binding_id != target_run.runtime_binding_id
            or source_run.runtime_activation_epoch != target_run.runtime_activation_epoch
            or source_run.runtime_generation != target_run.runtime_generation
        ):
            errors["source_search_run"] = (
                "Source and target runs must share one exact Study/runtime lineage."
            )
        if (
            source_run.query_hash != self.source_search_run_query_hash
            or source_run.study.research_scope_hash != self.source_search_run_study_scope_hash
            or source_candidate.observation_hash != self.source_candidate_observation_hash
            or source_candidate.source_ref_set_hash != self.source_candidate_ref_set_hash
            or target_candidate.observation_hash != self.target_candidate_observation_hash
            or identity_bundle.application_hash != self.target_identity_bundle_hash
            or evidence.snapshot_hash != self.evidence_snapshot_hash
            or evidence.source_content_hash != self.evidence_content_hash
            or evidence.text_span_set_hash != self.evidence_text_span_set_hash
            or related_observation.result_hash != self.related_entity_result_hash
            or related_observation.target_mention_hash != self.related_entity_target_mention_hash
        ):
            errors["application_hash"] = "Cross-candidate frozen hashes have drifted."
        disclosed_name = identity_bundle.issuer_profile_attempt.result_document.get(
            "security_short_name"
        )
        target_name_matches = (
            related_observation.target_name_kind == RelatedEntityNameKind.FULL_LEGAL_NAME
            and related_observation.target_mention == self.decision.legal_entity.legal_name
        ) or (
            related_observation.target_name_kind == RelatedEntityNameKind.DISCLOSED_NAME
            and isinstance(disclosed_name, str)
            and bool(disclosed_name)
            and related_observation.target_mention == disclosed_name
        )
        if (
            evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
            or evidence.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
            or not evidence.fetch_receipt_verified
            or evidence.personal_data_present
            or related_observation.status != SearchAttemptStatus.SUCCEEDED
            or related_observation.relation_type != RelatedEntityRelationType.DIRECT_CUSTOMER
            or not target_name_matches
        ):
            errors["related_entity_observation"] = (
                "Only a committed direct-customer origin span may support this link."
            )
        if (
            self.target_discovery_receipt_lineage_kind != "RELATED_TARGET_DISCOVERY"
            or target_discovery.status != SearchAttemptStatus.SUCCEEDED
            or target_discovery.completed_at is None
            or target_discovery.completed_at > self.decision.evaluated_at
            or target_discovery.related_entity_observation_id != related_observation.id
            or target_discovery.related_entity_observation_result_hash
            != related_observation.result_hash
            or target_discovery.study_id != source_run.study_id
            or target_discovery.source_search_run_id != source_run.id
            or target_discovery.source_search_run_query_hash != source_run.query_hash
            or target_discovery.source_candidate_observation_id != source_candidate.id
            or target_discovery.source_candidate_observation_hash
            != source_candidate.observation_hash
            or target_discovery.source_evidence_snapshot_id != evidence.id
            or target_discovery.source_evidence_snapshot_hash != evidence.snapshot_hash
            or target_discovery.source_text_span_set_hash != evidence.text_span_set_hash
            or target_discovery.target_search_run_id != target_run.id
            or target_discovery.target_candidate_observation_id != target_candidate.id
            or target_discovery.target_candidate_observation_hash
            != target_candidate.observation_hash
            or target_discovery.target_profile_attempt_id
            != identity_bundle.issuer_profile_attempt_id
            or target_discovery.target_profile_result_hash
            != identity_bundle.issuer_profile_result_hash
            or target_discovery.target_profile_allowlist_hash
            != identity_bundle.issuer_profile_allowlist_hash
            or target_discovery.legal_name != self.decision.legal_entity.legal_name
            or target_discovery.geographic_region != self.decision.legal_entity.jurisdiction
            or target_discovery.official_domain_hint != self.decision.legal_entity.official_domain
            or target_discovery.result_hash != self.related_target_discovery_result_hash
            or target_discovery.authority_hash != self.related_target_discovery_authority_hash
            or target_discovery.lineage_hash != self.related_target_discovery_lineage_hash
            or target_discovery.customer_side_effects
            or target_discovery.customer_write_operations
        ):
            errors["related_target_discovery_attempt"] = (
                "Target discovery receipt does not close this source-to-target link."
            )
        expected_document = {
            "schema_version": ("showra.growth.qualification-related-entity-evidence-link.v1"),
            "decision_ref": str(self.decision_id),
            "decision_hash": self.decision.decision_hash,
            "predicate_code": self.predicate_code,
            "source_search_run_ref": str(self.source_search_run_id),
            "source_search_run_query_hash": self.source_search_run_query_hash,
            "source_search_run_study_scope_hash": (self.source_search_run_study_scope_hash),
            "source_candidate_observation_ref": str(self.source_candidate_observation_id),
            "source_candidate_observation_hash": (self.source_candidate_observation_hash),
            "source_candidate_ref_set_hash": self.source_candidate_ref_set_hash,
            "target_candidate_observation_ref": str(self.target_candidate_observation_id),
            "target_candidate_observation_hash": (self.target_candidate_observation_hash),
            "target_identity_bundle_ref": str(self.target_identity_bundle_id),
            "target_identity_bundle_hash": self.target_identity_bundle_hash,
            "evidence_snapshot_ref": str(self.evidence_snapshot_id),
            "evidence_snapshot_hash": self.evidence_snapshot_hash,
            "evidence_content_hash": self.evidence_content_hash,
            "evidence_text_span_set_hash": self.evidence_text_span_set_hash,
            "related_entity_observation_ref": str(self.related_entity_observation_id),
            "related_entity_result_hash": self.related_entity_result_hash,
            "related_entity_target_mention_hash": (self.related_entity_target_mention_hash),
            "related_target_discovery_attempt_ref": str(self.related_target_discovery_attempt_id),
            "related_target_discovery_result_hash": (self.related_target_discovery_result_hash),
            "related_target_discovery_authority_hash": (
                self.related_target_discovery_authority_hash
            ),
            "related_target_discovery_lineage_hash": (self.related_target_discovery_lineage_hash),
            "target_discovery_receipt_lineage_kind": (self.target_discovery_receipt_lineage_kind),
            "qualification_grant": False,
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        if self.application_document != expected_document:
            errors["application_document"] = (
                "Cross-candidate application document is not the exact projection."
            )
        elif canonical_sha256(expected_document) != self.application_hash:
            errors["application_hash"] = (
                "Cross-candidate application hash does not match its document."
            )
        if self.customer_side_effects or self.customer_write_operations:
            errors["customer_side_effects"] = (
                "Qualification evidence cannot authorize customer-side effects."
            )
        if errors:
            raise ValidationError(errors)


class DownstreamVerdict(models.TextChoices):
    DOWNSTREAM = "DOWNSTREAM", "Downstream"
    UPSTREAM = "UPSTREAM", "Upstream"
    PEER = "PEER", "Peer"
    UNRELATED = "UNRELATED", "Unrelated"
    UNKNOWN = "UNKNOWN", "Unknown"


class DownstreamMatchReceipt(LiveShadowLedgerModel):
    """Model-judged downstream classification for one candidate.

    The verdict is evidence (a receipt), never a fact: the deterministic
    target-account gate derives from it.  Read-only discovery, zero customer
    side effects.
    """

    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="downstream_match_receipts",
    )
    verdict = models.CharField(max_length=16, choices=DownstreamVerdict)
    rationale = models.TextField()
    model = models.CharField(max_length=128)
    model_version = models.CharField(max_length=128)
    prompt_version = models.CharField(max_length=128)
    input_refs = models.JSONField(default=list)
    produced_at = models.DateTimeField()
    receipt_hash = models.CharField(max_length=71, validators=[sha256_validator])
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(verdict__in=DownstreamVerdict.values),
                name="market_research_downstream_verdict_valid",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_downstream_zero_side_effects",
            ),
            models.UniqueConstraint(
                fields=["organization", "candidate_observation"],
                name="market_research_unique_downstream_match",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.verdict not in DownstreamVerdict.values:
            errors["verdict"] = "Invalid downstream verdict."
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Downstream match is read-only."
        if errors:
            raise ValidationError(errors)


class B2bDirectoryPlatform(models.TextChoices):
    GONGCHANG = "GONGCHANG", "世界工厂网"
    MADE_IN_CHINA = "MADE_IN_CHINA", "中国制造网"


class WebsiteAttributionBasis(models.TextChoices):
    ICP_ENTITY = "ICP_ENTITY", "ICP 备案主体"
    SITE_SELF_DECLARATION = "SITE_SELF_DECLARATION", "官网主体声明"


class B2bDirectoryEvidence(LiveShadowLedgerModel):
    """公开 B2B 黄页复取证据（世界工厂网 / 中国制造网）。

    只保留公开企业渠道（企业座机/地址/官网）；手机/QQ/个人邮箱等受限制个人信息必须脱敏，
    以 removed_contact_count 记录，personal_data_present 恒为 False（fail-closed）。
    """

    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="b2b_directory_evidence",
    )
    platform = models.CharField(max_length=32, choices=B2bDirectoryPlatform)
    company_name = models.CharField(max_length=500)
    industry_tags = models.JSONField(default=list)
    public_contact = models.JSONField(default=list)
    profile_url = models.CharField(max_length=2048, validators=[validate_https_uri])
    fetched_at = models.DateTimeField()
    source_hash = models.CharField(max_length=71, validators=[sha256_validator])
    personal_data_present = models.BooleanField(default=False, editable=False)
    removed_contact_count = models.PositiveIntegerField(default=0)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(platform__in=B2bDirectoryPlatform.values),
                name="market_research_b2b_platform_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.platform not in B2bDirectoryPlatform.values:
            errors["platform"] = "Invalid B2B directory platform."
        if self.personal_data_present:
            errors["personal_data_present"] = "B2B evidence must be redacted of personal data."
        if errors:
            raise ValidationError(errors)


class WebsiteAttributionEvidence(LiveShadowLedgerModel):
    """官网归属复取证据：官网正文含企业全称 + 公开企业渠道（脱敏后）。"""

    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="website_attribution_evidence",
    )
    official_domain = models.CharField(max_length=253)
    attribution_basis = models.CharField(max_length=40, choices=WebsiteAttributionBasis)
    product_lines = models.JSONField(default=list)
    public_channels = models.JSONField(default=list)
    fetched_at = models.DateTimeField()
    source_hash = models.CharField(max_length=71, validators=[sha256_validator])
    personal_data_present = models.BooleanField(default=False, editable=False)
    removed_contact_count = models.PositiveIntegerField(default=0)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(attribution_basis__in=WebsiteAttributionBasis.values),
                name="market_research_website_attribution_basis_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.attribution_basis not in WebsiteAttributionBasis.values:
            errors["attribution_basis"] = "Invalid website attribution basis."
        if self.personal_data_present:
            errors["personal_data_present"] = "Website evidence must be redacted of personal data."
        if errors:
            raise ValidationError(errors)


class DownstreamTargetDispatchStatus(models.TextChoices):
    PENDING = "PENDING", "Pending dispatch"
    DISPATCHED = "DISPATCHED", "Dispatched to Temporal"
    FAILED = "FAILED", "Dispatch failed"


class DownstreamTargetDispatchIntent(LiveShadowLedgerModel):
    """Durable outbox for one deterministic downstream-target evaluation.

    The upstream discovery chain (fetch + match) stages a fully-frozen
    ``DownstreamTargetRunInputV1`` here before Temporal owns the deterministic
    evaluate Activity.  Celery only drains this outbox into Temporal and
    reconciles lost publishes; it never runs the Agent or the chain itself.
    One stable Workflow ID is frozen per candidate; the run input is write-once.
    """

    candidate_observation = models.ForeignKey(
        SearchCandidateObservation,
        on_delete=models.PROTECT,
        related_name="downstream_target_dispatch_intents",
    )
    workflow_id = models.CharField(max_length=255, unique=True)
    run_input = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16,
        choices=DownstreamTargetDispatchStatus,
        default=DownstreamTargetDispatchStatus.PENDING,
    )
    first_execution_run_id = models.CharField(max_length=255, blank=True, default="")
    attempt_count = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    dispatched_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=120, blank=True, default="")

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(status__in=DownstreamTargetDispatchStatus.values),
                name="market_research_downstream_dispatch_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(attempt_count__lte=100),
                name="market_research_downstream_dispatch_attempts",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "next_attempt_at"],
                name="mrk_dstrm_dispatch_due_idx",
            )
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        errors.update(
            _related_scope_errors(self, "candidate_observation", self.candidate_observation)
        )
        if not self.workflow_id or self.workflow_id != self.workflow_id.strip():
            errors["workflow_id"] = "Dispatch workflow ID must be non-empty and canonical."
        if self.status not in DownstreamTargetDispatchStatus.values:
            errors["status"] = "Invalid downstream-target dispatch status."
        if not isinstance(self.run_input, dict) or not self.run_input:
            errors["run_input"] = "Dispatch run input must be a non-empty JSON object."
        if self.status == DownstreamTargetDispatchStatus.DISPATCHED and self.dispatched_at is None:
            errors["dispatched_at"] = "Dispatched intent must record its dispatch time."
        if (
            self.status != DownstreamTargetDispatchStatus.DISPATCHED
            and self.dispatched_at is not None
        ):
            errors["dispatched_at"] = "Only dispatched intents may record a dispatch time."
        errors.update(
            _immutable_errors(
                self,
                ("candidate_observation_id", "workflow_id", "run_input"),
            )
        )
        if errors:
            raise ValidationError(errors)


class ResearchSourceAdmission(LiveShadowLedgerModel):
    """持久化 Agent 提出并经确定性准入的研究来源提案（发掘/维护）。

    ResearchSourceProposalV1 通过 admit_research_source_proposal 确定性准入后落成
    一条不可变记录，是「源池」运行时扩展的持久化真源（冻结基础目录 + 已准入提案）。
    只读、客户侧副作用为 0。
    """

    proposed_source_id = models.CharField(
        max_length=160,
        validators=[ledger_identifier_validator],
    )
    display_name = models.CharField(max_length=200)
    source_type = models.CharField(max_length=64)
    source_types = models.JSONField(default=list)
    access_method = models.CharField(max_length=64)
    provider_id = models.CharField(max_length=160, blank=True, default="")
    industries = models.JSONField(default=list)
    regions = models.JSONField(default=list)
    terms_uri = models.CharField(max_length=2048, validators=[validate_https_uri])
    justification = models.CharField(max_length=1000)
    admission_hash = models.CharField(max_length=71, validators=[sha256_validator])
    admitted_at = models.DateTimeField()
    customer_side_effects = models.BooleanField(default=False, editable=False)

    class Meta(LiveShadowLedgerModel.Meta):
        constraints = [
            *LiveShadowLedgerModel.Meta.constraints,
            models.UniqueConstraint(
                fields=["organization", "proposed_source_id"],
                name="market_research_unique_research_source_admission",
            ),
            models.CheckConstraint(
                condition=Q(customer_side_effects=False),
                name="market_research_research_source_zero_side_effects",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.customer_side_effects:
            errors["customer_side_effects"] = "Research source admission is read-only."
        if not isinstance(self.industries, list) or not self.industries:
            errors["industries"] = "Research source admission must declare specific industries."
        if not isinstance(self.regions, list) or not self.regions:
            errors["regions"] = "Research source admission regions must be a non-empty list."
        if self.source_type not in {
            "OFFICIAL_REGISTRY",
            "OFFICIAL_WEBSITE",
            "REGULATORY_DISCLOSURE",
            "PUBLIC_PROCUREMENT",
            "INDUSTRY_STANDARD",
        }:
            errors["source_type"] = "Invalid research source type."
        if self.access_method not in {
            "OFFICIAL_PUBLIC_API",
            "AUTHORIZED_COMMERCIAL_API",
            "PUBLIC_WEB",
        }:
            errors["access_method"] = "Invalid research source access method."
        if not isinstance(self.source_types, list) or not self.source_types:
            errors["source_types"] = "Research source admission must declare source types."
        elif any(
            value
            not in {
                "OFFICIAL_REGISTRY",
                "OFFICIAL_WEBSITE",
                "REGULATORY_DISCLOSURE",
                "PUBLIC_PROCUREMENT",
                "INDUSTRY_STANDARD",
            }
            for value in self.source_types
        ):
            errors["source_types"] = "Research source admission contains an invalid source type."
        if self.provider_id and not self.provider_id.strip():
            errors["provider_id"] = "Provider id must be empty or non-blank canonical text."
        errors.update(
            _immutable_errors(
                self,
                ("proposed_source_id", "admission_hash", "admitted_at"),
            )
        )
        if errors:
            raise ValidationError(errors)
