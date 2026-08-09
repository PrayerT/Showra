from __future__ import annotations

import hashlib
import json
import uuid
from urllib.parse import urlsplit

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.core.validators import RegexValidator
from django.db import connection, models
from django.db.models import Q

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
            or self.source_policy_document.get("official_or_authorized_interface") is not True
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
    """Independent platform permission for one search-only Provider binding."""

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
                condition=Q(operation_scope="SEARCH_ONLY", max_source_fetches=0),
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
        if self.operation_scope != "SEARCH_ONLY" or self.max_source_fetches != 0:
            errors["operation_scope"] = "Production admission is search-only."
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
        if (
            not isinstance(hypothesis_gates, list)
            or not hypothesis_gates
            or any(
                not isinstance(gate, dict)
                or not isinstance(gate.get("gate_code"), str)
                or not gate["gate_code"]
                or gate.get("outcome") != "PASS"
                or gate.get("reason_codes") != []
                for gate in hypothesis_gates
            )
            or len({gate["gate_code"] for gate in hypothesis_gates}) != len(hypothesis_gates)
        ):
            errors["product_market_hypothesis"] = (
                "Every unique frozen product-market gate must PASS."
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
        required_scope_keys = {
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
        scope = self.research_scope_document
        if (
            not isinstance(scope, dict)
            or set(scope) != required_scope_keys
            or scope.get("schema_version") != "live-shadow-research-scope-v1"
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
            or scope.get("product_terms") != [self.product_snapshot.product_name]
            or scope.get("application_terms") != [hypothesis.application_scenario]
        ):
            errors["research_scope_document"] = (
                "Research scope must freeze the selected hypothesis, product, account, "
                "regions, source, and purpose."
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
        if not isinstance(self.query_document, dict) or not self.query_document:
            errors["query_document"] = "Query must be a non-empty JSON object."
        elif canonical_sha256(self.query_document) != self.query_hash:
            errors["query_hash"] = "Query hash does not match its frozen document."
        if self.query_document.get("execution_mode") != ExecutionMode.LIVE:
            errors["query_document"] = "Frozen query must explicitly use LIVE mode."
        if self.query_document.get("scenario_id") is not None:
            errors["query_document"] = "LIVE Shadow queries cannot reference simulation scenarios."
        if self.query_document.get("source_ids") != [self.source_id]:
            errors["query_document"] = "Query must use exactly the bound source."
        if self.query_document.get("product_snapshot_ref") != str(self.product_snapshot_id):
            errors["query_document"] = "Query must pin the study ProductSnapshot."
        if self.query_document.get("cursor") != self.initial_cursor:
            errors["initial_cursor"] = "Run cursor must match the frozen query."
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
                LiveAccountDiscoveryExecutionRequestV1,
            )
            from providers.live_search_contracts import LiveSearchExecutionRequestV1

            request_model = (
                LiveAccountDiscoveryExecutionRequestV1
                if self.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
                else LiveSearchExecutionRequestV1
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
                "Execution request does not satisfy the frozen V1 DTO."
            )
        else:
            binding = run.provider_binding
            if (
                execution_request.search_attempt_ref != str(self.id)
                or execution_request.provider_binding_ref != str(binding.id)
                or execution_request.request_nonce != self.request_nonce
                or execution_request.provider_capabilities_hash != binding.capability_hash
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
            )

            receipt_document["contract_version"] = LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
        if canonical_sha256(receipt_document) != self.receipt_hash:
            errors["receipt_hash"] = "Page receipt hash does not match frozen receipt fields."
        if self.receipt_document != receipt_document:
            errors["receipt_document"] = "Page receipt document mismatch."
        try:
            if attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
                from providers.live_account_discovery_contracts import (
                    LiveAccountDiscoveryResultPageV1,
                )

                result_page = LiveAccountDiscoveryResultPageV1.model_validate_json(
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
            errors["result_page_document"] = "Result page does not satisfy the frozen V1 DTO."
        else:
            if (
                result_page.query_id != run.query_document.get("query_id")
                or result_page.provider_id != self.provider_id
                or result_page.search_attempt_ref != str(attempt.id)
                or result_page.provider_binding_ref != str(run.provider_binding_id)
                or result_page.request_nonce != attempt.request_nonce
                or result_page.provider_capabilities_hash != run.provider_binding.capability_hash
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
            ):
                errors["result_page_document"] = (
                    "Result page indexes do not match the frozen V1 DTO."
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
                from providers.live_search_contracts import LiveSearchSourceRefV1

                parsed_ref = LiveSearchSourceRefV1.model_validate_json(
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
                    (Q(fetch_receipt_verified=False) & Q(source_fetch_attempt__isnull=True))
                    | Q(
                        fetch_receipt_verified=True,
                        source_fetch_attempt__isnull=False,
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
        if fetch_attempt is not None:
            binding = fetch_attempt.fetch_provider_binding
            if (
                fetch_attempt.organization_id != self.organization_id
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
        else:
            if (
                self.source_id != self.candidate_observation.source_id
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
        if self.personal_data_present:
            errors["personal_data_present"] = "Restricted personal data cannot enter Shadow."
        if self.fetch_receipt_verified:
            if fetch_attempt is None:
                errors["fetch_receipt_verified"] = (
                    "SOURCE_EVIDENCE_NO_FETCH_RECEIPT: verified evidence requires an attempt"
                )
            else:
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
        elif fetch_attempt is not None:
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
        if canonical_sha256(snapshot_document) != self.snapshot_hash:
            errors["snapshot_hash"] = "Evidence snapshot hash does not match frozen metadata."
        if self.snapshot_document != snapshot_document:
            errors["snapshot_document"] = "Evidence snapshot document mismatch."
        if not isinstance(self.source_document, dict) or not self.source_document:
            errors["source_document"] = "Evidence must freeze the complete source document."
        elif canonical_sha256(self.source_document) != self.source_document_hash:
            errors["source_document_hash"] = "Source document hash does not match."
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
