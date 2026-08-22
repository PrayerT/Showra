from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import secrets
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Max, OuterRef, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from pydantic import ValidationError as PydanticValidationError

from providers.contracts import DataAuthorizationBasis, ProviderKind
from providers.contracts import canonical_sha256 as provider_canonical_sha256
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryProviderV1,
    LiveAccountDiscoveryProviderV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceRefV1,
)
from providers.live_search_contracts import (
    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    LIVE_SEARCH_CONTRACT_VERSION,
    LiveBuyerEvidenceSearchQueryV1,
    LiveEvidenceLevel,
    LiveRelatedTargetSearchQueryV1,
    LiveSearchCandidateObservationV1,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchProviderV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)
from providers.live_source_fetch_contracts import (
    ORIGIN_FETCH_RECEIPT,
    REGISTRY_RECORD,
    LiveSourceFetchProviderV1,
    SourceFetchProviderConfigV1,
    SourceFetchProviderConfigV2,
    SourceFetchRequestV1,
    SourceFetchSnapshotV1,
)
from providers.pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
)
from providers.registry import (
    ProviderRegistrationRecord,
    ProviderRegistrySnapshot,
    RegistryPurpose,
)
from teams.models import ExecutionMode

from .b2b_directory_parse import parse_b2b_directory_page
from .downstream_target_qualification import (
    GateOutcome,
    TargetAccountDecision,
    derive_target_decision,
    downstream_outcome_from_verdict,
    parse_downstream_verdict,
)
from .models import (
    LIVE_SHADOW_LEDGER_DB_ROLE,
    LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
    PREDICATE_EVIDENCE_LEVELS,
    PREDICATE_FIELD_NAMES,
    B2bDirectoryEvidence,
    B2bDirectoryPlatform,
    BuyerSignalObservation,
    BuyerSignalType,
    DownstreamMatchReceipt,
    EvidenceAuthorizationBasis,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityAlias,
    LegalEntityAliasType,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    LegalEntityOperatingStatus,
    LiveProviderQuotaWindow,
    LiveShadowLineageState,
    LiveShadowOperationPhase,
    LiveShadowStrategyAction,
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    LiveShadowTenantAccessLease,
    LiveShadowTenantAccessRevocation,
    LiveShadowTenantScopeAudit,
    PredicateOutcome,
    QualificationEvidenceLink,
    QualificationPredicate,
    QualificationRelatedEntityEvidenceLink,
    RelatedEntityObservationAttempt,
    ResearchSourceAdmission,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchExecutionGrant,
    SearchExecutionGrantStatus,
    SearchOperationKind,
    SearchPageReceipt,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    SearchRunStatus,
    ShadowQualificationDecision,
    SourceAccessMethod,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    WebsiteAttributionBasis,
    WebsiteAttributionEvidence,
    canonical_sha256,
    derive_qualification,
    live_shadow_assessment_gates_pass,
    policy_covers_region,
    search_provider_binding_fingerprint,
)
from .selectors import find_legal_entities_by_stable_keys

logger = logging.getLogger(__name__)


class MarketResearchLedgerError(RuntimeError):
    pass


class MarketResearchScopeError(MarketResearchLedgerError):
    pass


class MarketResearchConflict(MarketResearchLedgerError):
    pass


class MarketResearchQualificationError(MarketResearchLedgerError):
    pass


FETCHED_EVIDENCE_LEVEL_BY_SNAPSHOT_LEVEL = {
    ORIGIN_FETCH_RECEIPT: EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
    REGISTRY_RECORD: EvidenceLevel.OFFICIAL_REGISTRY_RECORD,
}

SOURCE_VERIFICATION_QUALIFICATION_APPLICATION = "SOURCE_VERIFICATION_QUALIFICATION"
SOURCE_VERIFICATION_QUALIFICATION_TARGET = "ShadowQualificationDecision"
SOURCE_VERIFICATION_QUALIFICATION_SERVICE_VERSION = "source-verification-qualification-service-v1"
SOURCE_VERIFICATION_QUALIFICATION_POLICY_VERSION = "source-verification-qualification-policy-v1"
SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3 = "showra.growth.source-verification-artifact.v3"
_SOURCE_VERIFIER_LINEAGE_REQUIRED_PREDICATES = frozenset(
    {
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP,
        QualificationPredicate.DIRECT_ACCOUNT_ROLE,
        QualificationPredicate.ONE_HOP_DOWNSTREAM,
        QualificationPredicate.MAKE_OR_BUY,
    }
)
_SOURCE_VERIFIER_RELATED_ENTITY_PREDICATES = frozenset(
    {
        QualificationPredicate.DIRECT_ACCOUNT_ROLE,
        QualificationPredicate.ONE_HOP_DOWNSTREAM,
        QualificationPredicate.MAKE_OR_BUY,
    }
)


_LEDGER_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_CANONICAL_SEARCH_OPERATION_KEY_PATTERN = re.compile(
    r"^live-search:"
    r"(?P<run_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":page:(?P<page_ordinal>[1-9][0-9]*)"
    r":attempt:(?P<attempt_ordinal>[1-9][0-9]*)$"
)
_CANONICAL_ACCOUNT_DISCOVERY_OPERATION_KEY_PATTERN = re.compile(
    r"^live-account-discovery:"
    r"(?P<run_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":page:(?P<page_ordinal>[1-9][0-9]*)"
    r":attempt:(?P<attempt_ordinal>[1-9][0-9]*)$"
)
_CANONICAL_SOURCE_FETCH_OPERATION_KEY_PATTERN = re.compile(
    r"^live-source-fetch:"
    r"(?P<run_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":intent:(?P<intent_digest>[0-9a-f]{24})"
    r":attempt:(?P<attempt_ordinal>[1-9][0-9]*)$"
)
_CANONICAL_PRODUCTION_SEARCH_RUN_KEY_PATTERN = re.compile(
    r"^live-search-run:"
    r"(?P<study_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":round:(?P<round_number>[1-9][0-9]*)$"
)
_CANONICAL_PRODUCTION_SEARCH_QUERY_ID_PATTERN = re.compile(
    r"^live-search-query:"
    r"(?P<study_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":round:(?P<round_number>[1-9][0-9]*)$"
)
_TENANT_CAPABILITY_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_TRANSFER_OBJECT_REF_PATTERN = re.compile(r"^transfer-object:[0-9a-f]{64}$")
_ED25519_SIGNATURE_PATTERN = re.compile(r"^[A-Za-z0-9+/]{86}==$")
_LIVE_SHADOW_MIN_OPERATION_WINDOW = timedelta(seconds=5)
_LIVE_SHADOW_MIN_DISPATCH_ISSUANCE_HEADROOM = timedelta(seconds=10)
_LIVE_SHADOW_WORKER_DB_ROLES = {
    LIVE_SHADOW_LEDGER_DB_ROLE,
    "showra_growth_live_shadow_network",
}


@dataclass(frozen=True, slots=True)
class IssuedLiveShadowTenantAccessLease:
    lease_id: UUID
    organization_id: UUID
    worker_identity: str
    purpose: str
    operation_ref: str
    operation_phase: str
    study_id: UUID
    search_run_id: UUID
    search_attempt_id: UUID
    expires_at: datetime
    revocation_epoch: int
    raw_token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ReservedProductionSearchDispatch:
    """Committed control-plane reservation plus its exact initial dispatch lease."""

    attempt: SearchAttempt
    execution_grant: SearchExecutionGrant
    dispatch_lease: IssuedLiveShadowTenantAccessLease | None
    state: str


def _validated_ledger_identifier(
    value: str,
    *,
    error_code: str,
    max_length: int = 160,
) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= max_length
        or _LEDGER_IDENTIFIER_PATTERN.fullmatch(value) is None
        or contains_personal_data_in_identifier(value)
    ):
        raise MarketResearchConflict(error_code)
    return value


def _validated_sha256(value: str, *, error_code: str) -> str:
    if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
        raise MarketResearchConflict(error_code)
    return value


def _validated_transfer_object_ref(value: str) -> str:
    if not isinstance(value, str) or _TRANSFER_OBJECT_REF_PATTERN.fullmatch(value) is None:
        raise MarketResearchConflict("SEARCH_NETWORK_REQUEST_OBJECT_REF_INVALID")
    return value


def _validated_ed25519_signature(value: str) -> str:
    if not isinstance(value, str) or _ED25519_SIGNATURE_PATTERN.fullmatch(value) is None:
        raise MarketResearchConflict("SEARCH_NETWORK_ENVELOPE_SIGNATURE_INVALID")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise MarketResearchConflict("SEARCH_NETWORK_ENVELOPE_SIGNATURE_INVALID") from error
    if len(decoded) != 64:
        raise MarketResearchConflict("SEARCH_NETWORK_ENVELOPE_SIGNATURE_INVALID")
    return value


def _canonical_production_search_identifier(
    *,
    prefix: str,
    study_id: UUID | str,
    round_number: int,
    error_code: str,
) -> str:
    try:
        normalized_study_id = UUID(str(study_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict(error_code) from error
    if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
        raise MarketResearchConflict(error_code)
    return f"{prefix}:{normalized_study_id}:round:{round_number}"


def canonical_production_search_run_key(*, study_id: UUID | str, round_number: int) -> str:
    """Build the server-owned production run key without treating UUID digits as PII."""

    return _canonical_production_search_identifier(
        prefix="live-search-run",
        study_id=study_id,
        round_number=round_number,
        error_code="SEARCH_RUN_KEY_INVALID",
    )


def canonical_production_search_query_id(*, study_id: UUID | str, round_number: int) -> str:
    """Build the server-owned production query ID paired with the run key."""

    return _canonical_production_search_identifier(
        prefix="live-search-query",
        study_id=study_id,
        round_number=round_number,
        error_code="SEARCH_QUERY_ID_INVALID",
    )


def _validated_canonical_production_search_identifier(
    value: str,
    *,
    pattern: re.Pattern[str],
    prefix: str,
    expected_study_id: UUID | str | None,
    expected_round_number: int | None,
    error_code: str,
) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 180:
        raise MarketResearchConflict(error_code)
    match = pattern.fullmatch(value)
    if match is None:
        raise MarketResearchConflict(error_code)
    try:
        parsed_study_id = UUID(match.group("study_id"))
        parsed_round_number = int(match.group("round_number"))
        canonical = _canonical_production_search_identifier(
            prefix=prefix,
            study_id=parsed_study_id,
            round_number=parsed_round_number,
            error_code=error_code,
        )
    except (MarketResearchConflict, TypeError, ValueError) as error:
        raise MarketResearchConflict(error_code) from error
    if canonical != value:
        raise MarketResearchConflict(error_code)
    if expected_study_id is not None:
        try:
            normalized_expected_study_id = UUID(str(expected_study_id))
        except (TypeError, ValueError) as error:
            raise MarketResearchConflict(error_code) from error
        if parsed_study_id != normalized_expected_study_id:
            raise MarketResearchConflict(error_code)
    if expected_round_number is not None and parsed_round_number != expected_round_number:
        raise MarketResearchConflict(error_code)
    return canonical


def _validated_canonical_production_search_run_key(
    value: str,
    *,
    expected_study_id: UUID | str | None = None,
    expected_round_number: int | None = None,
) -> str:
    return _validated_canonical_production_search_identifier(
        value,
        pattern=_CANONICAL_PRODUCTION_SEARCH_RUN_KEY_PATTERN,
        prefix="live-search-run",
        expected_study_id=expected_study_id,
        expected_round_number=expected_round_number,
        error_code="SEARCH_RUN_KEY_INVALID",
    )


def _validated_canonical_production_search_query_id(
    value: str,
    *,
    expected_study_id: UUID | str | None = None,
    expected_round_number: int | None = None,
) -> str:
    return _validated_canonical_production_search_identifier(
        value,
        pattern=_CANONICAL_PRODUCTION_SEARCH_QUERY_ID_PATTERN,
        prefix="live-search-query",
        expected_study_id=expected_study_id,
        expected_round_number=expected_round_number,
        error_code="SEARCH_QUERY_ID_INVALID",
    )


def _validated_production_search_identifier_pair(
    *, run_key: str, query_id: object
) -> tuple[str, str] | None:
    production_run_key = isinstance(run_key, str) and run_key.startswith("live-search-run:")
    production_query_id = isinstance(query_id, str) and query_id.startswith("live-search-query:")
    if production_run_key != production_query_id:
        raise MarketResearchConflict("SEARCH_PRODUCTION_IDENTIFIER_PAIR_INVALID")
    if not production_run_key:
        return None
    return (
        _validated_canonical_production_search_run_key(run_key),
        _validated_canonical_production_search_query_id(query_id),
    )


def _validated_reason_code(value: str, *, error_code: str) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 80
        or _REASON_CODE_PATTERN.fullmatch(value) is None
        or contains_personal_data_in_identifier(value)
    ):
        raise MarketResearchConflict(error_code)
    return value


def _normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _normalize_registration_identifier(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", value).strip().upper()
    return normalized or None


def _normalize_domain(value: str | None) -> str | None:
    if value is None:
        return None
    candidate = unicodedata.normalize("NFKC", value).strip().lower().rstrip(".")
    if not candidate:
        return None
    if "://" in candidate:
        parsed = urlsplit(candidate)
        if (
            parsed.scheme != "https"
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise MarketResearchConflict("OFFICIAL_DOMAIN_MUST_BE_AN_HTTPS_ORIGIN")
        candidate = parsed.hostname or ""
    try:
        ascii_domain = candidate.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise MarketResearchConflict("INVALID_OFFICIAL_DOMAIN") from error
    if not ascii_domain or "." not in ascii_domain or len(ascii_domain) > 253:
        raise MarketResearchConflict("INVALID_OFFICIAL_DOMAIN")
    return ascii_domain


def _reject_direct_contact_data(*values: str) -> None:
    if any(contains_personal_data(value) for value in values):
        raise MarketResearchConflict("RESTRICTED_DIRECT_CONTACT_DATA")


def _clean_save(instance):
    instance.full_clean()
    instance.save()
    return instance


def _set_live_shadow_organization_context(organization_id: UUID | str) -> UUID:
    try:
        normalized = UUID(str(organization_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchScopeError("INVALID_LIVE_SHADOW_ORGANIZATION_CONTEXT") from error
    if connection.vendor == "postgresql":
        if not connection.in_atomic_block:
            raise MarketResearchScopeError("LIVE_SHADOW_ORGANIZATION_CONTEXT_REQUIRES_TRANSACTION")
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user, session_user")
            current_user, _session_user = cursor.fetchone()
            if current_user == LIVE_SHADOW_LEDGER_DB_ROLE:
                cursor.execute("SELECT public.growth_live_shadow_organization_id()")
                row = cursor.fetchone()
                scoped_organization_id = row[0] if row else None
                if scoped_organization_id != normalized:
                    raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_SCOPE_MISMATCH")
            elif current_user in _LIVE_SHADOW_WORKER_DB_ROLES:
                raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REQUIRED")
            else:
                cursor.execute(
                    "SELECT set_config('showra.organization_id', %s, true)",
                    [str(normalized)],
                )
    return normalized


def _database_now() -> datetime:
    """Use frozen Ledger scope time or the private control-plane clock."""

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            current_user = cursor.fetchone()[0]
            if current_user == LIVE_SHADOW_LEDGER_DB_ROLE:
                cursor.execute(
                    "SELECT context.scoped_logical_now "
                    "FROM public.growth_live_shadow_operation_context() AS context "
                    "LIMIT 1"
                )
            else:
                cursor.execute("SELECT public.growth_live_shadow_monotonic_now()")
            row = cursor.fetchone()
        if not row or row[0] is None:  # pragma: no cover - defensive database contract
            raise MarketResearchConflict("LIVE_SHADOW_DATABASE_CLOCK_UNAVAILABLE")
        return row[0].astimezone(UTC)
    return timezone.now().astimezone(UTC)


def _assert_tenant_capability_control_plane_identity() -> None:
    if connection.vendor != "postgresql":
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REQUIRES_POSTGRESQL")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user, session_user")
        row = cursor.fetchone()
    if row is None:
        raise MarketResearchScopeError("LIVE_SHADOW_CONTROL_PLANE_IDENTITY_UNAVAILABLE")
    current_user, session_user = row
    allowed_role = getattr(settings, "GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE", "")
    # Exact positive authority only. Ownership, superuser flags and role
    # membership never infer broker identity; SET ROLE is rejected as well.
    if not allowed_role or current_user != allowed_role or session_user != allowed_role:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_ISSUER_FORBIDDEN")


@transaction.atomic
def issue_live_shadow_tenant_access_lease(
    *,
    organization_id: UUID | str,
    worker_identity: str,
    purpose: str,
    operation_ref: str,
    operation_phase: str,
    search_attempt_id: UUID | str,
    ttl_seconds: int = 30,
    _rotate_active_unconsumed: bool = False,
) -> IssuedLiveShadowTenantAccessLease:
    """Mint one 256-bit capability; PostgreSQL stores only its SHA-256 digest."""

    _assert_tenant_capability_control_plane_identity()
    try:
        normalized_organization_id = UUID(str(organization_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchScopeError("INVALID_LIVE_SHADOW_ORGANIZATION_CONTEXT") from error
    worker_identity = _validated_ledger_identifier(
        worker_identity,
        error_code="LIVE_SHADOW_TENANT_WORKER_IDENTITY_INVALID",
        max_length=128,
    )
    operation_ref = _validated_tenant_operation_ref(operation_ref)
    if purpose != LIVE_SHADOW_TENANT_SCOPE_PURPOSE:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_PURPOSE_NOT_ADMITTED")
    if operation_phase not in LiveShadowOperationPhase.values:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_PHASE_INVALID")
    if operation_phase == LiveShadowOperationPhase.ATTEMPT_RESULT_INGEST:
        raise MarketResearchConflict("LIVE_SHADOW_RESULT_INGEST_DISABLED_USE_EXACT_COMMIT")
    if _rotate_active_unconsumed and (operation_phase != LiveShadowOperationPhase.ATTEMPT_DISPATCH):
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_ROTATION_PHASE_INVALID")
    if (
        not isinstance(ttl_seconds, int)
        or isinstance(ttl_seconds, bool)
        or not 5 <= ttl_seconds <= 300
    ):
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_TTL_INVALID")
    try:
        normalized_attempt_id = UUID(str(search_attempt_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_SEARCH_ATTEMPT_INVALID") from error
    try:
        preliminary_attempt = SearchAttempt.objects.get(
            id=normalized_attempt_id,
            organization_id=normalized_organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_key__isnull=False,
            provider_admission_id__isnull=False,
            reservation_expires_at__isnull=False,
        )
        _lock_production_search_associations(
            organization_id=normalized_organization_id,
            search_run_id=preliminary_attempt.search_run_id,
            provider_admission_id=preliminary_attempt.provider_admission_id,
        )
        LiveProviderQuotaWindow.objects.select_for_update().get(
            id=preliminary_attempt.quota_window_id
        )
        attempt = (
            SearchAttempt.objects.select_for_update(of=("self",))
            .select_related("search_run__study")
            .get(
                id=normalized_attempt_id,
                organization_id=normalized_organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                operation_key__isnull=False,
                provider_admission_id__isnull=False,
                reservation_expires_at__isnull=False,
            )
        )
    except SearchAttempt.DoesNotExist as error:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_SEARCH_ATTEMPT_INVALID") from error
    run = attempt.search_run
    study = run.study
    if (
        operation_ref != attempt.operation_key
        or run.organization_id != normalized_organization_id
        or run.execution_mode != ExecutionMode.LIVE
        or run.simulation
        or study.organization_id != normalized_organization_id
        or study.execution_mode != ExecutionMode.LIVE
        or study.simulation
        or study.lineage_state != LiveShadowLineageState.BOUND
    ):
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_LINEAGE_INVALID")
    phase_statuses = {
        LiveShadowOperationPhase.ATTEMPT_DISPATCH: {SearchAttemptStatus.RESERVED},
        LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE: {SearchAttemptStatus.RUNNING},
        LiveShadowOperationPhase.ATTEMPT_RESULT_INGEST: set(),
        LiveShadowOperationPhase.ATTEMPT_RECONCILE: set(SearchAttemptStatus.values),
        LiveShadowOperationPhase.ROUND_FINALIZE: {
            SearchAttemptStatus.SUCCEEDED,
            SearchAttemptStatus.FAILED_RETRYABLE,
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.AMBIGUOUS,
            SearchAttemptStatus.CANCELLED,
        },
    }
    if attempt.status not in phase_statuses[operation_phase]:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_PHASE_STATE_INVALID")
    previous = (
        LiveShadowTenantAccessLease.objects.select_for_update()
        .filter(
            organization_id=normalized_organization_id,
            operation_ref=operation_ref,
            operation_phase=operation_phase,
        )
        .order_by("-revocation_epoch", "-issued_at", "-id")
        .first()
    )
    # Expiry/revocation decisions must observe time only after a concurrent
    # lease rotation has released the exact-operation row lock.
    issued_at = _database_now()
    revocation_epoch = 1
    if previous is not None:
        consumed = LiveShadowTenantScopeAudit.objects.filter(lease=previous).exists()
        if consumed and operation_phase != LiveShadowOperationPhase.ATTEMPT_RECONCILE:
            raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_PHASE_ALREADY_CONSUMED")
        revoked = LiveShadowTenantAccessRevocation.objects.filter(
            lease=previous,
            revocation_epoch=previous.revocation_epoch,
            revoked_at__lte=issued_at,
        ).exists()
        if not consumed and previous.expires_at > issued_at and not revoked:
            if not _rotate_active_unconsumed:
                raise MarketResearchConflict("LIVE_SHADOW_TENANT_ACTIVE_LEASE_EXISTS")
            _clean_save(
                LiveShadowTenantAccessRevocation(
                    lease=previous,
                    organization_id=previous.organization_id,
                    revocation_epoch=previous.revocation_epoch,
                    reason_code="DISPATCH_LEASE_ROTATED_AFTER_RESPONSE_LOSS",
                    revoked_at=issued_at,
                )
            )
        revocation_epoch = previous.revocation_epoch + 1
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    if operation_phase == LiveShadowOperationPhase.ATTEMPT_DISPATCH:
        expires_at = min(expires_at, attempt.reservation_expires_at)
    if expires_at - issued_at < _LIVE_SHADOW_MIN_OPERATION_WINDOW:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_WINDOW_UNAVAILABLE")
    raw_token = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    token_sha256 = f"sha256:{hashlib.sha256(raw_token.encode('ascii')).hexdigest()}"
    lease = _clean_save(
        LiveShadowTenantAccessLease(
            organization_id=normalized_organization_id,
            token_sha256=token_sha256,
            allowed_db_role=LIVE_SHADOW_LEDGER_DB_ROLE,
            worker_identity=worker_identity,
            purpose=purpose,
            operation_ref=operation_ref,
            operation_phase=operation_phase,
            study=study,
            search_run=run,
            search_attempt=attempt,
            issued_at=issued_at,
            expires_at=expires_at,
            revocation_epoch=revocation_epoch,
        )
    )
    return IssuedLiveShadowTenantAccessLease(
        lease_id=lease.id,
        organization_id=lease.organization_id,
        worker_identity=lease.worker_identity,
        purpose=lease.purpose,
        operation_ref=lease.operation_ref,
        operation_phase=lease.operation_phase,
        study_id=lease.study_id,
        search_run_id=lease.search_run_id,
        search_attempt_id=lease.search_attempt_id,
        expires_at=lease.expires_at,
        revocation_epoch=lease.revocation_epoch,
        raw_token=raw_token,
    )


@transaction.atomic
def revoke_live_shadow_tenant_access_lease(
    *,
    lease_id: UUID | str,
    reason_code: str,
) -> LiveShadowTenantAccessRevocation:
    """Append an exact-epoch revocation serialized against capability consumption."""

    _assert_tenant_capability_control_plane_identity()
    reason_code = _validated_reason_code(
        reason_code,
        error_code="LIVE_SHADOW_TENANT_REVOCATION_REASON_INVALID",
    )
    lease = LiveShadowTenantAccessLease.objects.select_for_update().get(id=lease_id)
    existing = LiveShadowTenantAccessRevocation.objects.filter(lease=lease).first()
    if existing is not None:
        if existing.reason_code == reason_code:
            return existing
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_REVOCATION_CONFLICT")
    return _clean_save(
        LiveShadowTenantAccessRevocation(
            lease=lease,
            organization_id=lease.organization_id,
            revocation_epoch=lease.revocation_epoch,
            reason_code=reason_code,
            revoked_at=_database_now(),
        )
    )


def begin_live_shadow_tenant_scope(
    *,
    raw_token: str,
    worker_identity: str,
    purpose: str,
    operation_ref: str,
    operation_phase: str,
) -> UUID:
    """Consume a capability inside the caller's current PostgreSQL transaction."""

    if connection.vendor != "postgresql":
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REQUIRES_POSTGRESQL")
    if not connection.in_atomic_block:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_SCOPE_REQUIRES_TRANSACTION")
    if (
        not isinstance(raw_token, str)
        or _TENANT_CAPABILITY_TOKEN_PATTERN.fullmatch(raw_token) is None
    ):
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REJECTED")
    worker_identity = _validated_ledger_identifier(
        worker_identity,
        error_code="LIVE_SHADOW_TENANT_WORKER_IDENTITY_INVALID",
        max_length=128,
    )
    operation_ref = _validated_tenant_operation_ref(operation_ref)
    if purpose != LIVE_SHADOW_TENANT_SCOPE_PURPOSE:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REJECTED")
    if operation_phase not in LiveShadowOperationPhase.values:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REJECTED")
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.growth_live_shadow_begin_scope(%s, %s, %s, %s, %s)",
                [raw_token, worker_identity, purpose, operation_ref, operation_phase],
            )
            row = cursor.fetchone()
    except DatabaseError as error:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REJECTED") from error
    if not row or row[0] is None:
        raise MarketResearchScopeError("LIVE_SHADOW_TENANT_CAPABILITY_REJECTED")
    return UUID(str(row[0]))


@contextmanager
def live_shadow_organization_scope(organization_id: UUID | str):
    """Open the trusted transaction-local tenant context required by LIVE RLS."""

    with transaction.atomic():
        yield _set_live_shadow_organization_context(organization_id)


def _get_scoped(model, *, organization_id: UUID | str, object_id: UUID | str):
    organization_id = _set_live_shadow_organization_context(organization_id)
    try:
        return model.objects.get(
            id=object_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except model.DoesNotExist as error:
        raise MarketResearchScopeError(
            f"{model.__name__} is outside LIVE organization scope"
        ) from error


def _validated_live_query_document(
    query_document: Mapping[str, Any],
) -> tuple[LiveBuyerEvidenceSearchQueryV1, dict[str, Any]]:
    if not isinstance(query_document, Mapping):
        raise MarketResearchConflict("LIVE_SEARCH_QUERY_INVALID")
    semantic_fields = (
        "geographic_regions",
        "product_terms",
        "application_terms",
        "target_account_type_hypothesis",
    )
    semantic_values: list[str] = []
    for field_name in semantic_fields:
        value = query_document.get(field_name)
        if isinstance(value, str):
            semantic_values.append(value)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            semantic_values.extend(item for item in value if isinstance(item, str))
    _reject_direct_contact_data(*semantic_values)
    try:
        encoded = json.dumps(
            dict(query_document),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        query = LiveBuyerEvidenceSearchQueryV1.model_validate_json(encoded)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SEARCH_QUERY_INVALID") from error
    return query, query.model_dump(mode="json")


def _validated_buyer_evidence_execution_query(
    *,
    query_document: Mapping[str, Any],
    query_contract_version: str,
) -> LiveBuyerEvidenceSearchQueryV1 | LiveRelatedTargetSearchQueryV1:
    if query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
        query_model = LiveBuyerEvidenceSearchQueryV1
    elif query_contract_version == LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1:
        query_model = LiveRelatedTargetSearchQueryV1
    else:
        raise MarketResearchConflict("SEARCH_RUN_CONTRACT_UNSUPPORTED")
    try:
        encoded = json.dumps(
            dict(query_document),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        query = query_model.model_validate_json(encoded)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SEARCH_QUERY_INVALID") from error
    if query.model_dump(mode="json") != dict(query_document):
        raise MarketResearchConflict("LIVE_SEARCH_QUERY_NONCANONICAL")
    return query


def _validated_account_discovery_v2_query_document(
    query_document: Mapping[str, Any],
) -> tuple[LiveAccountDiscoveryQueryV2, dict[str, Any]]:
    """Freeze one complete Agent-owned V2 variant without V1 projection loss."""

    if not isinstance(query_document, Mapping):
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_V2_QUERY_INVALID")
    try:
        encoded = json.dumps(
            dict(query_document),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        query = LiveAccountDiscoveryQueryV2.model_validate_json(encoded)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_V2_QUERY_INVALID") from error
    return query, query.model_dump(mode="json")


def _validated_account_discovery_v2_capabilities(
    *,
    capabilities: LiveAccountDiscoveryCapabilitiesV2,
    binding: SearchProviderBinding,
    query: LiveAccountDiscoveryQueryV2,
) -> tuple[LiveAccountDiscoveryCapabilitiesV2, str]:
    """Pin the V2 call capability while preserving the existing V1 binding identity.

    The registry intentionally keeps V1 and V2 capability hashes separate.  The
    V1 SearchProviderBinding remains the provider/source/key authority, while
    this exact V2 hash is frozen on the immutable execution request.
    """

    try:
        frozen = LiveAccountDiscoveryCapabilitiesV2.model_validate_json(
            capabilities.model_dump_json()
        )
    except (AttributeError, PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITIES_INVALID") from error
    descriptor = frozen.descriptor
    policies = tuple(
        policy for policy in frozen.source_policies if policy.source_id == binding.source_id
    )
    if len(policies) != 1:
        raise MarketResearchScopeError("ACCOUNT_DISCOVERY_V2_CAPABILITY_BINDING_MISMATCH")
    policy = policies[0]
    binding_policy = binding.source_policy_document
    policy_identity_exclusions = {"policy_version", "allowed_purposes"}
    policy_identity = policy.model_dump(
        mode="json",
        exclude=policy_identity_exclusions,
    )
    frozen_binding_identity = {
        key: value for key, value in binding_policy.items() if key not in policy_identity_exclusions
    }
    if (
        descriptor.provider_id != binding.provider_id
        or descriptor.provider_version != binding.provider_version
        or frozen.response_receipt_key_id != binding.response_receipt_key_id
        or frozen.response_receipt_key_version != binding.response_receipt_key_version
        or policy_identity != frozen_binding_identity
    ):
        raise MarketResearchScopeError("ACCOUNT_DISCOVERY_V2_CAPABILITY_BINDING_MISMATCH")
    if (
        query.source_ids != (binding.source_id,)
        or query.language not in frozen.supported_languages
        or not set(query.source_types).issubset(frozen.supported_source_types)
        or query.page_size > frozen.max_page_size
        or query.max_pages > frozen.max_pages_per_execution
        or query.max_calls > frozen.max_calls_per_execution
        or query.max_cost_micros > frozen.max_cost_micros_per_execution
        or any(not policy_covers_region(region, list(policy.regions)) for region in query.regions)
    ):
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_V2_QUERY_OUTSIDE_CAPABILITY")
    return frozen, provider_canonical_sha256(frozen)


def _validated_schedule(
    schedule_document: Mapping[str, Any],
    *,
    planned_round_count: int,
) -> tuple[dict[str, Any], dict[int, datetime]]:
    if not isinstance(schedule_document, Mapping):
        raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_INVALID")
    frozen = json.loads(
        json.dumps(
            dict(schedule_document),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    rounds = frozen.get("rounds")
    if not isinstance(rounds, list) or len(rounds) != planned_round_count:
        raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_INVALID")
    parsed: dict[int, datetime] = {}
    expected_keys = {"round_number", "scheduled_for"}
    for item in rounds:
        if not isinstance(item, dict) or set(item) != expected_keys:
            raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_INVALID")
        number = item.get("round_number")
        raw_time = item.get("scheduled_for")
        scheduled_for = parse_datetime(raw_time) if isinstance(raw_time, str) else None
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or scheduled_for is None
            or scheduled_for.tzinfo is None
            or number in parsed
        ):
            raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_INVALID")
        parsed[number] = scheduled_for.astimezone(UTC)
        item["scheduled_for"] = parsed[number].isoformat()
    if sorted(parsed) != list(range(1, planned_round_count + 1)):
        raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_INVALID")
    if list(parsed.values()) != sorted(parsed.values()):
        raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_NOT_MONOTONIC")
    return frozen, parsed


def _strict_text_set(value: object, *, error_code: str) -> frozenset[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise MarketResearchConflict(error_code)
    return frozenset(item.strip() for item in value)


def _assert_all_assessment_gates_pass(assessment) -> None:
    if not live_shadow_assessment_gates_pass(assessment):
        raise MarketResearchConflict("LIVE_SHADOW_ASSESSMENT_GATES_NOT_ALL_PASS")


def _assert_hypothesis_gates_pass(hypothesis) -> None:
    gates = hypothesis.product_market_gates
    if not isinstance(gates, list) or not gates:
        raise MarketResearchConflict("LIVE_SHADOW_HYPOTHESIS_GATES_INVALID")
    rationale = (
        hypothesis.selection_rationale if isinstance(hypothesis.selection_rationale, dict) else {}
    )
    research_only = (
        hypothesis.preferred_channel == "NO_OUTBOUND_CHANNEL"
        and rationale.get("research_only") is True
        and rationale.get("delivery_authorization") == "NONE"
    )
    gate_codes: list[str] = []
    for gate in gates:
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
            or not isinstance(gate.get("reason_codes"), list)
            or (
                not unresolved_direct_account
                and (gate.get("outcome") != "PASS" or gate["reason_codes"])
            )
        ):
            raise MarketResearchConflict("LIVE_SHADOW_HYPOTHESIS_GATES_NOT_ALL_PASS")
        gate_codes.append(gate["gate_code"])
    if len(gate_codes) != len(set(gate_codes)):
        raise MarketResearchConflict("LIVE_SHADOW_HYPOTHESIS_GATES_INVALID")


def _assert_strict_product_readiness(*, product, mandate, checked_at: datetime) -> None:
    from portfolio.contracts import CatalogProductSnapshotV1
    from portfolio.readiness import (
        PromotionReadinessStatus,
        ReadinessContext,
        ReadinessRuleBundle,
        evaluate_full_readiness,
    )

    try:
        catalog_snapshot = CatalogProductSnapshotV1.model_validate(product.catalog_source_document)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_SNAPSHOT_INVALID") from error
    excluded_products = _strict_text_set(
        mandate.excluded_product_ids,
        error_code="LIVE_MANDATE_PRODUCT_SCOPE_INVALID",
    )
    allowed_regions = _strict_text_set(
        mandate.allowed_regions,
        error_code="LIVE_MANDATE_REGION_SCOPE_INVALID",
    )
    decision = evaluate_full_readiness(
        catalog_snapshot,
        context=ReadinessContext(
            excluded_product_ids=excluded_products,
            allowed_regions=allowed_regions,
            has_simulation_override=False,
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
            evaluated_at=checked_at,
        ),
    )
    if decision.status is not PromotionReadinessStatus.READY:
        raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_NOT_STRICTLY_READY")


def _assert_mandate_hypothesis_scope(*, mandate, hypothesis, product) -> None:
    from portfolio.live_hypothesis_services import NO_OUTBOUND_CHANNEL

    allowed_products = mandate.allowed_product_ids
    if allowed_products is not None:
        normalized_allowed_products = _strict_text_set(
            allowed_products,
            error_code="LIVE_MANDATE_PRODUCT_SCOPE_INVALID",
        )
        if str(product.catalog_product_id) not in normalized_allowed_products:
            raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_OUTSIDE_MANDATE")
    excluded_products = _strict_text_set(
        mandate.excluded_product_ids,
        error_code="LIVE_MANDATE_PRODUCT_SCOPE_INVALID",
    )
    if str(product.catalog_product_id) in excluded_products:
        raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_OUTSIDE_MANDATE")

    scopes = (
        (
            mandate.allowed_regions,
            hypothesis.geographic_region,
            "LIVE_SHADOW_REGION_OUTSIDE_MANDATE",
        ),
        (
            mandate.allowed_account_types,
            hypothesis.target_account_type,
            "LIVE_SHADOW_ACCOUNT_TYPE_OUTSIDE_MANDATE",
        ),
    )
    for raw_values, expected, error_code in scopes:
        allowed = _strict_text_set(raw_values, error_code=f"{error_code}_SCOPE_INVALID")
        # Empty region/account allow-lists grant nothing.
        if expected not in allowed:
            raise MarketResearchConflict(error_code)
    allowed_channels = _strict_text_set(
        mandate.allowed_channels,
        error_code="LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE_SCOPE_INVALID",
    )
    # A research-only Mandate grants no outbound channel.  Its sole admissible
    # hypothesis value is an explicit non-channel sentinel; a real channel never
    # inherits authority from the empty allow-list.
    if allowed_channels:
        if hypothesis.preferred_channel not in allowed_channels:
            raise MarketResearchConflict("LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE")
    elif hypothesis.preferred_channel != NO_OUTBOUND_CHANNEL:
        raise MarketResearchConflict("LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE")
    blocked_regions = _strict_text_set(
        mandate.blocked_regions,
        error_code="LIVE_MANDATE_BLOCKED_REGION_SCOPE_INVALID",
    )
    blocked_industries = _strict_text_set(
        mandate.blocked_industries,
        error_code="LIVE_MANDATE_BLOCKED_INDUSTRY_SCOPE_INVALID",
    )
    if hypothesis.geographic_region in blocked_regions:
        raise MarketResearchConflict("LIVE_SHADOW_REGION_BLOCKED_BY_MANDATE")
    if hypothesis.downstream_industry in blocked_industries:
        raise MarketResearchConflict("LIVE_SHADOW_INDUSTRY_BLOCKED_BY_MANDATE")
    product_regions = _strict_text_set(
        product.commercial_constraints.get("allowed_regions"),
        error_code="LIVE_SHADOW_PRODUCT_REGION_SCOPE_INVALID",
    )
    if hypothesis.geographic_region not in product_regions:
        raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_NOT_DELIVERABLE_TO_MARKET")


def _validated_query_plan_scope_document(
    document: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the semantic QueryPlan slice frozen by a V3 canonical Study."""

    expected_keys = {
        "query_plan_ref",
        "query_plan_hash",
        "product_terms",
        "application_terms",
        "published_after",
        "published_before",
    }
    if not isinstance(document, Mapping) or set(document) != expected_keys:
        raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_SCOPE_INVALID")
    query_plan_ref = document.get("query_plan_ref")
    query_plan_hash = document.get("query_plan_hash")
    if (
        not isinstance(query_plan_ref, str)
        or not query_plan_ref.strip()
        or len(query_plan_ref) > 256
        or not isinstance(query_plan_hash, str)
        or re.fullmatch(r"[a-f0-9]{64}", query_plan_hash) is None
    ):
        raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_SCOPE_INVALID")

    frozen_terms: dict[str, list[str]] = {}
    for field_name in ("product_terms", "application_terms"):
        raw_terms = document.get(field_name)
        if (
            not isinstance(raw_terms, Sequence)
            or isinstance(raw_terms, (str, bytes))
            or not 1 <= len(raw_terms) <= 8
            or any(
                not isinstance(term, str) or not term.strip() or term != term.strip()
                for term in raw_terms
            )
            or len(raw_terms) != len(set(raw_terms))
        ):
            raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_SCOPE_INVALID")
        frozen_terms[field_name] = list(raw_terms)

    published_after = parse_datetime(document.get("published_after", ""))
    published_before = parse_datetime(document.get("published_before", ""))
    if (
        published_after is None
        or published_after.tzinfo is None
        or published_before is None
        or published_before.tzinfo is None
        or published_after >= published_before
    ):
        raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_WINDOW_INVALID")
    return {
        "query_plan_ref": query_plan_ref,
        "query_plan_hash": query_plan_hash,
        **frozen_terms,
        "published_after": published_after.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "published_before": published_before.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }


def _build_research_scope(
    *,
    hypothesis,
    product,
    provider_binding,
    approved_query_plan_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    purpose = "buyer-evidence-research"
    allowed_purposes = provider_binding.source_policy_document.get("allowed_purposes")
    prohibited_purposes = provider_binding.source_policy_document.get("prohibited_purposes")
    if (
        not isinstance(allowed_purposes, list)
        or purpose not in allowed_purposes
        or not isinstance(prohibited_purposes, list)
        or purpose in prohibited_purposes
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RESEARCH_PURPOSE_NOT_ADMITTED")
    provider_regions = provider_binding.source_policy_document.get("regions")
    if not isinstance(provider_regions, list) or not policy_covers_region(
        hypothesis.geographic_region, provider_regions
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RESEARCH_REGION_NOT_ADMITTED")
    scope = {
        "schema_version": "live-shadow-research-scope-v1",
        "hypothesis_ref": str(hypothesis.id),
        "product_snapshot_ref": str(product.id),
        "application_scenario": hypothesis.application_scenario,
        "target_account_type": hypothesis.target_account_type,
        "geographic_regions": [hypothesis.geographic_region],
        "source_id": provider_binding.source_id,
        "research_purpose": purpose,
        "product_terms": [product.product_name],
        "application_terms": [hypothesis.application_scenario],
    }
    if approved_query_plan_scope is None:
        return scope
    query_scope = _validated_query_plan_scope_document(approved_query_plan_scope)
    scope.update(
        {
            "schema_version": "live-shadow-research-scope-v2",
            "query_plan_ref": query_scope["query_plan_ref"],
            "query_plan_hash": query_scope["query_plan_hash"],
            "product_terms": query_scope["product_terms"],
            "application_terms": query_scope["application_terms"],
            "published_after": query_scope["published_after"],
            "published_before": query_scope["published_before"],
        }
    )
    return scope


def _assert_research_scope(study: LiveShadowStudy) -> None:
    scope = study.research_scope_document
    if scope.get("schema_version") == "live-shadow-research-scope-v2":
        expected = _build_research_scope(
            hypothesis=study.product_market_hypothesis,
            product=study.product_snapshot,
            provider_binding=study.search_provider_binding,
            approved_query_plan_scope={
                field_name: scope[field_name]
                for field_name in (
                    "query_plan_ref",
                    "query_plan_hash",
                    "product_terms",
                    "application_terms",
                    "published_after",
                    "published_before",
                )
            },
        )
        authority = study.multiround_authority_document
        frozen_projection = {
            field_name: scope[field_name]
            for field_name in (
                "query_plan_ref",
                "query_plan_hash",
                "product_terms",
                "application_terms",
                "published_after",
                "published_before",
            )
        }
        if authority.get(
            "approved_query_plan_scope_document"
        ) != frozen_projection or authority.get(
            "approved_query_plan_scope_hash"
        ) != canonical_sha256(frozen_projection):
            raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_SCOPE_DRIFTED")
    else:
        expected = _build_research_scope(
            hypothesis=study.product_market_hypothesis,
            product=study.product_snapshot,
            provider_binding=study.search_provider_binding,
        )
    if scope != expected or canonical_sha256(scope) != study.research_scope_hash:
        raise MarketResearchConflict("LIVE_SHADOW_RESEARCH_SCOPE_DRIFTED")


def _assert_live_shadow_preflight(study: LiveShadowStudy, *, checked_at: datetime) -> None:
    from portfolio.models import ProductMarketHypothesisStatus, ProductPromotionStatus
    from portfolio.readiness import ReadinessRuleBundle
    from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
    from teams.models import MandateStatus

    if checked_at.tzinfo is None:
        raise MarketResearchConflict("LIVE_SHADOW_PREFLIGHT_TIMESTAMP_MUST_BE_AWARE")
    checked_at = checked_at.astimezone(UTC)
    if study.lineage_state != LiveShadowLineageState.BOUND:
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_LINEAGE_NOT_BOUND")
    required_relations = (
        study.portfolio_snapshot_id,
        study.product_promotion_assessment_id,
        study.product_market_hypothesis_id,
        study.search_provider_binding_id,
    )
    if any(value is None for value in required_relations):
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_LINEAGE_INCOMPLETE")
    if checked_at < study.admitted_at or checked_at >= study.expires_at:
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_NOT_ADMITTED")

    portfolio = study.portfolio_snapshot
    product = study.product_snapshot
    assessment = study.product_promotion_assessment
    hypothesis = study.product_market_hypothesis
    mandate = study.mandate
    runtime = study.runtime_binding
    provider = study.search_provider_binding
    if (
        portfolio.organization_id != study.organization_id
        or product.organization_id != study.organization_id
        or assessment.organization_id != study.organization_id
        or hypothesis.organization_id != study.organization_id
        or provider.organization_id != study.organization_id
        or any(
            related.execution_mode != ExecutionMode.LIVE or getattr(related, "simulation", False)
            for related in (portfolio, product, assessment, hypothesis, provider)
        )
    ):
        raise MarketResearchScopeError("LIVE_SHADOW_BOUND_LINEAGE_SCOPE_MISMATCH")
    if (
        portfolio.content_hash != study.portfolio_snapshot_hash
        or product.portfolio_snapshot_id != portfolio.id
        or product.content_hash != study.product_snapshot_hash
    ):
        raise MarketResearchConflict("LIVE_SHADOW_PRODUCT_LINEAGE_DRIFTED")
    if (
        assessment.status != ProductPromotionStatus.READY
        or assessment.rule_bundle_version != ReadinessRuleBundle.STRICT_V2.value
        or assessment.content_hash != study.product_promotion_assessment_hash
        or assessment.rule_bundle_version != study.readiness_rule_bundle_version
        or assessment.portfolio_snapshot_id != portfolio.id
        or assessment.product_snapshot_id != product.id
        or assessment.mandate_id != mandate.id
        or assessment.mandate_version != study.mandate_version
        or assessment.team_run_id != portfolio.team_run_id
    ):
        raise MarketResearchConflict("LIVE_SHADOW_ASSESSMENT_LINEAGE_DRIFTED")
    _assert_all_assessment_gates_pass(assessment)
    _assert_strict_product_readiness(
        product=product,
        mandate=mandate,
        checked_at=checked_at,
    )
    if (
        hypothesis.status != ProductMarketHypothesisStatus.SELECTED
        or hypothesis.stale_reason_codes
        or hypothesis.content_hash != study.product_market_hypothesis_hash
        or hypothesis.version != study.product_market_hypothesis_version
        or hypothesis.portfolio_snapshot_id != portfolio.id
        or hypothesis.product_snapshot_id != product.id
        or hypothesis.product_promotion_assessment_id != assessment.id
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != study.mandate_version
        or hypothesis.team_id != runtime.team_id
    ):
        raise MarketResearchConflict("LIVE_SHADOW_HYPOTHESIS_LINEAGE_DRIFTED")
    _assert_hypothesis_gates_pass(hypothesis)
    _assert_mandate_hypothesis_scope(mandate=mandate, hypothesis=hypothesis, product=product)
    if (
        mandate.organization_id != study.organization_id
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.version != study.mandate_version
        or mandate.status != MandateStatus.ACTIVE
        or mandate.activated_at is None
        or mandate.effective_from > checked_at
        or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
    ):
        raise MarketResearchConflict("LIVE_MANDATE_NOT_ACTIVE")
    if (
        runtime.organization_id != study.organization_id
        or runtime.execution_mode != ExecutionMode.LIVE
        or runtime.simulation
        or runtime.mandate_id != mandate.id
        or runtime.mandate_version != study.mandate_version
        or runtime.execution_profile != "LIVE_SHADOW"
        or runtime.desired_state != RuntimeDesiredState.RUNNING
        # DEGRADED is a RUNNING-desired transient; post-hoc canonical replay
        # must be allowed to create its Study while the live Supervisor is
        # degraded after one bounded child failure.
        or runtime.observed_state not in {
            RuntimeObservedState.RUNNING,
            RuntimeObservedState.DEGRADED,
        }
        or runtime.activation_epoch != study.runtime_activation_epoch
        or runtime.generation != study.runtime_generation
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RUNTIME_FENCE_CHANGED")
    if (
        search_provider_binding_fingerprint(provider) != study.search_provider_binding_hash
        or provider.registry_snapshot_hash != study.provider_registry_snapshot_hash
        or provider.capability_hash != study.provider_capability_hash
        or provider.source_policy_set_hash != study.source_policy_set_hash
        or provider.source_policy_hash != study.source_policy_hash
        or provider.network_policy_hash != study.network_policy_hash
        or provider.customer_side_effects
        or provider.customer_write_operations
        or provider.persisted_personal_data
        or checked_at < provider.admitted_at
        or (provider.expires_at is not None and provider.expires_at <= checked_at)
        or (
            provider.source_policy_expires_at is not None
            and provider.source_policy_expires_at <= checked_at
        )
    ):
        raise MarketResearchConflict("LIVE_SHADOW_PROVIDER_BINDING_DRIFTED")
    _assert_research_scope(study)


def _bound_study_queryset():
    return LiveShadowStudy.objects.select_related(
        "portfolio_snapshot",
        "product_snapshot",
        "product_promotion_assessment",
        "product_market_hypothesis",
        "search_provider_binding",
        "mandate",
        "runtime_binding",
    )


@transaction.atomic
def create_search_provider_binding(
    *,
    organization_id: UUID | str,
    registry_snapshot: ProviderRegistrySnapshot,
    registration: ProviderRegistrationRecord,
    capabilities: LiveSearchCapabilitiesV1,
    source_policy: LiveSourcePolicyV1,
    binding_version: str,
    admitted_at: datetime,
    expires_at: datetime | None = None,
    correlation_id: UUID | None = None,
) -> SearchProviderBinding:
    if (
        not registry_snapshot.sealed
        or registry_snapshot.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
        or registry_snapshot.execution_mode.value != ExecutionMode.LIVE
        or registry_snapshot.live_send_enabled
        or registry_snapshot.network_policy_hash is None
        or registry_snapshot.source_policy_set_hash is None
    ):
        raise MarketResearchConflict("SEALED_LIVE_SHADOW_REGISTRY_REQUIRED")
    registry_document = {
        "execution_mode": registry_snapshot.execution_mode.value,
        "live_send_enabled": registry_snapshot.live_send_enabled,
        "sealed": registry_snapshot.sealed,
        "registrations": [item.model_dump(mode="json") for item in registry_snapshot.registrations],
        "registry_purpose": registry_snapshot.registry_purpose.value,
        "source_policy_set_hash": registry_snapshot.source_policy_set_hash,
        "source_fetch_policy_set_hash": registry_snapshot.source_fetch_policy_set_hash,
        "source_fetch_admission_set_hash": (registry_snapshot.source_fetch_admission_set_hash),
        "network_policy_hash": registry_snapshot.network_policy_hash,
    }
    if provider_canonical_sha256(registry_document) != registry_snapshot.content_hash:
        raise MarketResearchConflict("REGISTRY_SNAPSHOT_HASH_MISMATCH")
    if registration not in registry_snapshot.registrations:
        raise MarketResearchConflict("REGISTRATION_NOT_IN_REGISTRY_SNAPSHOT")
    descriptor = capabilities.descriptor
    capability_hash = provider_canonical_sha256(capabilities)
    if (
        registration.provider_id != descriptor.provider_id
        or registration.provider_version != descriptor.provider_version
        or registration.provider_kind != descriptor.provider_kind
        or registration.capabilities_hash != capability_hash
    ):
        raise MarketResearchConflict("REGISTRATION_CAPABILITIES_MISMATCH")
    source_policy_documents = [
        item.model_dump(mode="json") for item in capabilities.source_policies
    ]
    source_policy_set_hash = provider_canonical_sha256(source_policy_documents)
    if source_policy_set_hash != registry_snapshot.source_policy_set_hash:
        raise MarketResearchConflict("SOURCE_POLICY_SET_HASH_MISMATCH")
    if source_policy not in capabilities.source_policies:
        raise MarketResearchConflict("SOURCE_POLICY_NOT_IN_CAPABILITIES")
    source_policy_document = source_policy.model_dump(mode="json")
    source_policy_hash = canonical_sha256(source_policy_document)
    provider_id = descriptor.provider_id
    provider_version = descriptor.provider_version
    existing = SearchProviderBinding.objects.filter(
        organization_id=organization_id,
        provider_id=provider_id,
        binding_version=binding_version,
    ).first()
    if existing is not None:
        if (
            existing.provider_version == provider_version
            and existing.source_policy_hash == source_policy_hash
            and existing.capability_hash == capability_hash
            and existing.network_policy_hash == registry_snapshot.network_policy_hash
            and existing.registry_snapshot_hash == registry_snapshot.content_hash
            and existing.source_policy_set_hash == source_policy_set_hash
            and existing.response_receipt_key_id == capabilities.response_receipt_key_id
            and existing.response_receipt_key_version == capabilities.response_receipt_key_version
        ):
            return existing
        raise MarketResearchConflict("PROVIDER_BINDING_VERSION_CONFLICT")
    return _clean_save(
        SearchProviderBinding(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=correlation_id or uuid.uuid4(),
            provider_id=provider_id,
            provider_version=provider_version,
            provider_contract_version=capabilities.contract_version,
            binding_version=binding_version,
            source_id=source_policy.source_id,
            source_policy_id=f"{source_policy.source_id}:{source_policy.policy_version}",
            source_policy_version=source_policy.policy_version,
            source_policy_document=source_policy_document,
            source_policy_hash=source_policy_hash,
            source_policy_set_hash=source_policy_set_hash,
            source_policy_expires_at=None,
            network_policy_hash=registry_snapshot.network_policy_hash,
            capability_hash=capability_hash,
            response_receipt_key_id=capabilities.response_receipt_key_id,
            response_receipt_key_version=capabilities.response_receipt_key_version,
            registry_snapshot_hash=registry_snapshot.content_hash,
            supports_fetch=capabilities.supports_fetch,
            persisted_personal_data=source_policy.persisted_personal_data,
            redaction_policy_version=source_policy.redaction_policy_version,
            authorization_basis=source_policy.authorization_basis,
            access_method=source_policy.access_method,
            admitted_at=admitted_at,
            expires_at=expires_at,
            customer_side_effects=False,
            customer_write_operations=False,
        )
    )


@transaction.atomic
def create_source_fetch_provider_binding(
    *,
    organization_id: UUID | str,
    registry_snapshot: ProviderRegistrySnapshot,
    registration: ProviderRegistrationRecord,
    capabilities: SourceFetchProviderConfigV2,
    source_policy_document: dict[str, Any],
    binding_version: str,
    admitted_at: datetime,
    expires_at: datetime | None = None,
    correlation_id: UUID | None = None,
) -> SearchProviderBinding:
    """Persist a canonical V2 fetch-only binding without inventing a new ledger.

    ``SearchProviderBinding`` is the existing immutable read-provider binding
    used by ``SourceFetchAttempt``.  This constructor freezes a SOURCE_FETCH
    registry/config into that row while keeping search admission independent.
    """

    if (
        not registry_snapshot.sealed
        or registry_snapshot.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
        or registry_snapshot.execution_mode.value != ExecutionMode.LIVE
        or registry_snapshot.live_send_enabled
        or registry_snapshot.network_policy_hash is None
        or registry_snapshot.source_fetch_policy_set_hash is None
        or registry_snapshot.source_fetch_admission_set_hash is None
        or registry_snapshot.source_policy_set_hash is not None
    ):
        raise MarketResearchConflict("SEALED_LIVE_SOURCE_FETCH_REGISTRY_REQUIRED")
    registry_document = {
        "execution_mode": registry_snapshot.execution_mode.value,
        "live_send_enabled": registry_snapshot.live_send_enabled,
        "sealed": registry_snapshot.sealed,
        "registrations": [item.model_dump(mode="json") for item in registry_snapshot.registrations],
        "registry_purpose": registry_snapshot.registry_purpose.value,
        "source_policy_set_hash": registry_snapshot.source_policy_set_hash,
        "source_fetch_policy_set_hash": registry_snapshot.source_fetch_policy_set_hash,
        "source_fetch_admission_set_hash": registry_snapshot.source_fetch_admission_set_hash,
        "network_policy_hash": registry_snapshot.network_policy_hash,
    }
    if provider_canonical_sha256(registry_document) != registry_snapshot.content_hash:
        raise MarketResearchConflict("REGISTRY_SNAPSHOT_HASH_MISMATCH")
    if registration not in registry_snapshot.registrations:
        raise MarketResearchConflict("REGISTRATION_NOT_IN_REGISTRY_SNAPSHOT")
    capability_hash = provider_canonical_sha256(capabilities)
    if (
        registration.provider_kind is not ProviderKind.SOURCE_FETCH
        or registration.provider_id != capabilities.provider_id
        or registration.provider_version != capabilities.provider_version
        or registration.capabilities_hash != capability_hash
        or capabilities.network_policy_hash != registry_snapshot.network_policy_hash
        or capabilities.source_policy_hash != canonical_sha256(source_policy_document)
        or source_policy_document.get("source_id") != capabilities.origin_source_id
        or source_policy_document.get("policy_version") != capabilities.source_policy_version
        or source_policy_document.get("terms_content_hash") != capabilities.terms_content_hash
        or source_policy_document.get("authorization_basis")
        != capabilities.authorization_basis.value
        or source_policy_document.get("access_method") != "PUBLIC_WEB"
        or source_policy_document.get("persisted_personal_data") is not False
        or source_policy_document.get("requires_login") is not False
        or source_policy_document.get("requires_captcha") is not False
        or source_policy_document.get("redaction_policy_version")
        != capabilities.redaction_policy_version
    ):
        raise MarketResearchConflict("SOURCE_FETCH_REGISTRATION_CAPABILITIES_MISMATCH")

    existing = SearchProviderBinding.objects.filter(
        organization_id=organization_id,
        provider_id=capabilities.provider_id,
        binding_version=binding_version,
    ).first()
    if existing is not None:
        if (
            existing.provider_version == capabilities.provider_version
            and existing.source_policy_hash == capabilities.source_policy_hash
            and existing.capability_hash == capability_hash
            and existing.network_policy_hash == capabilities.network_policy_hash
            and existing.registry_snapshot_hash == registry_snapshot.content_hash
            and existing.source_policy_set_hash == registry_snapshot.source_fetch_policy_set_hash
            and existing.response_receipt_key_id == capabilities.receipt_key_id
            and existing.response_receipt_key_version == capabilities.receipt_key_version
        ):
            return existing
        raise MarketResearchConflict("PROVIDER_BINDING_VERSION_CONFLICT")

    return _clean_save(
        SearchProviderBinding(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=correlation_id or uuid.uuid4(),
            provider_id=capabilities.provider_id,
            provider_version=capabilities.provider_version,
            provider_contract_version=capabilities.contract_version,
            binding_version=binding_version,
            source_id=capabilities.origin_source_id,
            source_policy_id=(
                f"{capabilities.origin_source_id}:{capabilities.source_policy_version}"
            ),
            source_policy_version=capabilities.source_policy_version,
            source_policy_document=source_policy_document,
            source_policy_hash=capabilities.source_policy_hash,
            source_policy_set_hash=registry_snapshot.source_fetch_policy_set_hash,
            source_policy_expires_at=None,
            network_policy_hash=capabilities.network_policy_hash,
            capability_hash=capability_hash,
            response_receipt_key_id=capabilities.receipt_key_id,
            response_receipt_key_version=capabilities.receipt_key_version,
            registry_snapshot_hash=registry_snapshot.content_hash,
            supports_fetch=True,
            persisted_personal_data=False,
            redaction_policy_version=capabilities.redaction_policy_version,
            authorization_basis=capabilities.authorization_basis.value,
            access_method="PUBLIC_WEB",
            admitted_at=admitted_at,
            expires_at=expires_at,
            customer_side_effects=False,
            customer_write_operations=False,
        )
    )


@transaction.atomic
def issue_search_provider_admission(
    *,
    organization_id: UUID | str,
    provider_binding_id: UUID | str,
    admission_key: str,
    issuer_id: str,
    expires_at: datetime,
    request_limit_per_minute: int,
    cost_limit_micros_per_minute: int,
    max_cost_micros_per_request: int,
    max_source_fetches: int = 0,
    reservation_ttl_seconds: int = 30,
    admission_version: int = 1,
) -> SearchProviderAdmission:
    """Persist a separate search-only permission using the database clock."""

    admission_key = _validated_ledger_identifier(
        admission_key,
        error_code="SEARCH_PROVIDER_ADMISSION_KEY_INVALID",
        max_length=180,
    )
    issuer_id = _validated_ledger_identifier(
        issuer_id,
        error_code="SEARCH_PROVIDER_ADMISSION_ISSUER_INVALID",
        max_length=128,
    )
    if expires_at.tzinfo is None:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_EXPIRY_MUST_BE_AWARE")
    if (
        not isinstance(request_limit_per_minute, int)
        or isinstance(request_limit_per_minute, bool)
        or request_limit_per_minute < 1
        or not isinstance(cost_limit_micros_per_minute, int)
        or isinstance(cost_limit_micros_per_minute, bool)
        or cost_limit_micros_per_minute < 0
        or not isinstance(max_cost_micros_per_request, int)
        or isinstance(max_cost_micros_per_request, bool)
        or max_cost_micros_per_request < 0
        or not isinstance(max_source_fetches, int)
        or isinstance(max_source_fetches, bool)
        or not 0 <= max_source_fetches <= 5
        or not isinstance(reservation_ttl_seconds, int)
        or isinstance(reservation_ttl_seconds, bool)
        or not 10 <= reservation_ttl_seconds <= 60
        or not isinstance(admission_version, int)
        or isinstance(admission_version, bool)
        or admission_version < 1
    ):
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_LIMIT_INVALID")
    organization_id = _set_live_shadow_organization_context(organization_id)
    expires_at = expires_at.astimezone(UTC)
    binding = SearchProviderBinding.objects.select_for_update(of=("self",)).get(
        id=provider_binding_id,
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    )
    # A competing control-plane transaction may have held the binding lock
    # until after the caller-supplied expiry. Only the post-lock DB clock may
    # authorize the immutable admission row.
    issued_at = _database_now()
    if expires_at <= issued_at:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_ALREADY_EXPIRED")
    policy_limit = binding.source_policy_document.get("max_requests_per_minute")
    if (
        not isinstance(policy_limit, int)
        or request_limit_per_minute > policy_limit
        or binding.customer_side_effects
        or binding.customer_write_operations
        or binding.persisted_personal_data
        or (max_source_fetches > 0 and not binding.supports_fetch)
    ):
        raise MarketResearchConflict("SEARCH_PROVIDER_NOT_ADMISSIBLE_READ_ONLY")
    operation_scope = "PUBLIC_READ" if max_source_fetches > 0 else "SEARCH_ONLY"
    binding_fingerprint = search_provider_binding_fingerprint(binding)
    document = {
        "admission_key": admission_key,
        "admission_version": admission_version,
        "binding_fingerprint": binding_fingerprint,
        "cost_limit_micros_per_minute": cost_limit_micros_per_minute,
        "customer_side_effects": False,
        "customer_write_operations": False,
        "expires_at": expires_at.isoformat(),
        "issuer_id": issuer_id,
        "max_cost_micros_per_request": max_cost_micros_per_request,
        "max_source_fetches": max_source_fetches,
        "operation_scope": operation_scope,
        "organization_id": str(organization_id),
        "provider_binding_id": str(binding.id),
        "request_limit_per_minute": request_limit_per_minute,
        "reservation_ttl_seconds": reservation_ttl_seconds,
    }
    existing = SearchProviderAdmission.objects.filter(
        organization_id=organization_id,
        admission_key=admission_key,
    ).first()
    if existing is not None:
        if (
            existing.provider_binding_id == binding.id
            and existing.admission_document == document
            and existing.admission_hash == canonical_sha256(document)
        ):
            return existing
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_KEY_CONFLICT")
    return _clean_save(
        SearchProviderAdmission(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=binding.correlation_id,
            provider_binding=binding,
            admission_key=admission_key,
            admission_version=admission_version,
            issuer_id=issuer_id,
            operation_scope=operation_scope,
            max_source_fetches=max_source_fetches,
            request_limit_per_minute=request_limit_per_minute,
            cost_limit_micros_per_minute=cost_limit_micros_per_minute,
            max_cost_micros_per_request=max_cost_micros_per_request,
            reservation_ttl_seconds=reservation_ttl_seconds,
            binding_fingerprint=binding_fingerprint,
            admission_document=document,
            admission_hash=canonical_sha256(document),
            issued_at=issued_at,
            expires_at=expires_at,
            customer_side_effects=False,
            customer_write_operations=False,
        )
    )


def _live_shadow_study_budget_ceiling_micros(mandate) -> int:
    """Resolve the monetary ceiling for a canonical read-only Study.

    A controlled private-page Mandate deliberately keeps the legacy
    ``total_budget`` field at zero because that field is also consumed by the
    send graph.  Its closed ``official_research_cycle`` authority carries the
    separate, bounded budget for paid Search calls.  Other Mandates retain the
    original total-budget ceiling, additionally narrowed by a cycle authority
    when one exists.
    """

    mandate_budget_micros = int(mandate.total_budget * 1_000_000)
    try:
        from growth_runtime.live_research_official_document_authority import (
            resolve_controlled_private_page_authority_v1,
            resolve_live_research_official_authorities_v1,
        )

        _document, cycle = resolve_live_research_official_authorities_v1(mandate.portfolio_scope)
        private_page = resolve_controlled_private_page_authority_v1(mandate.portfolio_scope)
    except ValueError:
        return mandate_budget_micros
    if cycle is None:
        return mandate_budget_micros
    if private_page is not None:
        return cycle.monetary_cost_limit_micros
    return min(mandate_budget_micros, cycle.monetary_cost_limit_micros)


@transaction.atomic
def create_live_shadow_study(
    *,
    organization_id: UUID | str,
    study_key: str,
    product_snapshot_id: UUID | str,
    product_promotion_assessment_id: UUID | str,
    product_market_hypothesis_id: UUID | str,
    provider_binding_id: UUID | str,
    mandate_id: UUID | str,
    runtime_binding_id: UUID | str,
    planned_round_count: int,
    schedule_document: Mapping[str, Any],
    initial_query_strategy_hash: str,
    budget_limit_micros: int,
    admitted_at: datetime,
    expires_at: datetime,
    multiround_authority_document: Mapping[str, Any] | None = None,
    multiround_authority_hash: str = "",
    approved_query_plan_scope: Mapping[str, Any] | None = None,
    correlation_id: UUID | None = None,
) -> LiveShadowStudy:
    from portfolio.models import (
        ProductMarketHypothesis,
        ProductPromotionAssessment,
        ProductSnapshot,
    )
    from team_runtime.models import TeamRuntimeBinding
    from teams.models import GrowthMandate

    organization_id = _set_live_shadow_organization_context(organization_id)
    study_key = _validated_ledger_identifier(
        study_key,
        error_code="LIVE_SHADOW_STUDY_KEY_INVALID",
    )
    try:
        product = ProductSnapshot.objects.select_related("portfolio_snapshot__team_run").get(
            id=product_snapshot_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        mandate = GrowthMandate.objects.get(
            id=mandate_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
        )
        runtime_binding = TeamRuntimeBinding.objects.get(
            id=runtime_binding_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        assessment = ProductPromotionAssessment.objects.select_related(
            "portfolio_snapshot",
            "product_snapshot",
            "mandate",
        ).get(
            id=product_promotion_assessment_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        hypothesis = ProductMarketHypothesis.objects.select_related(
            "portfolio_snapshot",
            "product_snapshot",
            "product_promotion_assessment",
            "mandate",
            "team",
        ).get(
            id=product_market_hypothesis_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        provider_binding = SearchProviderBinding.objects.get(
            id=provider_binding_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        ProductSnapshot.DoesNotExist,
        ProductPromotionAssessment.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        SearchProviderBinding.DoesNotExist,
    ) as error:
        raise MarketResearchScopeError("LIVE_SHADOW_STUDY_LINEAGE_SCOPE_MISMATCH") from error
    source_run = product.portfolio_snapshot.team_run
    if (
        source_run.runtime_binding_id != runtime_binding.id
        or source_run.mandate_id != mandate.id
        or source_run.mandate_version != mandate.version
    ):
        raise MarketResearchConflict("PRODUCT_RUNTIME_LINEAGE_MISMATCH")
    frozen_schedule, schedule = _validated_schedule(
        schedule_document,
        planned_round_count=planned_round_count,
    )
    if admitted_at.tzinfo is None or expires_at.tzinfo is None or expires_at <= admitted_at:
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_WINDOW_INVALID")
    admitted_at = admitted_at.astimezone(UTC)
    expires_at = expires_at.astimezone(UTC)
    if any(value < admitted_at or value >= expires_at for value in schedule.values()):
        raise MarketResearchConflict("LIVE_SHADOW_SCHEDULE_OUTSIDE_STUDY_WINDOW")
    if mandate.expires_at is not None and expires_at > mandate.expires_at:
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_EXCEEDS_MANDATE")
    if provider_binding.admitted_at > admitted_at or (
        provider_binding.expires_at is not None and provider_binding.expires_at < expires_at
    ):
        raise MarketResearchConflict("LIVE_SHADOW_PROVIDER_DOES_NOT_COVER_STUDY")
    if (
        provider_binding.source_policy_expires_at is not None
        and provider_binding.source_policy_expires_at < expires_at
    ):
        raise MarketResearchConflict("LIVE_SHADOW_SOURCE_POLICY_DOES_NOT_COVER_STUDY")
    mandate_budget_micros = _live_shadow_study_budget_ceiling_micros(mandate)
    if (
        not isinstance(budget_limit_micros, int)
        or isinstance(budget_limit_micros, bool)
        or budget_limit_micros < 0
        or budget_limit_micros > mandate_budget_micros
    ):
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_BUDGET_INVALID")
    schedule_hash = canonical_sha256(frozen_schedule)
    frozen_multiround_authority = (
        json.loads(
            json.dumps(
                dict(multiround_authority_document),
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        if multiround_authority_document is not None
        else {}
    )
    if bool(frozen_multiround_authority) != bool(multiround_authority_hash) or (
        frozen_multiround_authority
        and canonical_sha256(frozen_multiround_authority) != multiround_authority_hash
    ):
        raise MarketResearchConflict("LIVE_SHADOW_MULTIROUND_AUTHORITY_INVALID")
    research_scope = _build_research_scope(
        hypothesis=hypothesis,
        product=product,
        provider_binding=provider_binding,
        approved_query_plan_scope=approved_query_plan_scope,
    )
    if research_scope["schema_version"] == "live-shadow-research-scope-v2":
        published_before = parse_datetime(research_scope["published_before"])
        if published_before is None or published_before > min(schedule.values()):
            raise MarketResearchConflict("LIVE_SHADOW_QUERY_PLAN_WINDOW_AFTER_SCHEDULE")
    study_values = {
        "organization_id": organization_id,
        "execution_mode": ExecutionMode.LIVE,
        "simulation": False,
        "correlation_id": correlation_id or runtime_binding.correlation_id,
        "study_key": study_key,
        "lineage_state": LiveShadowLineageState.BOUND,
        "portfolio_snapshot": product.portfolio_snapshot,
        "portfolio_snapshot_hash": product.portfolio_snapshot.content_hash,
        "product_snapshot": product,
        "product_snapshot_hash": product.content_hash,
        "product_promotion_assessment": assessment,
        "product_promotion_assessment_hash": assessment.content_hash,
        "readiness_rule_bundle_version": assessment.rule_bundle_version,
        "product_market_hypothesis": hypothesis,
        "product_market_hypothesis_hash": hypothesis.content_hash,
        "product_market_hypothesis_version": hypothesis.version,
        "search_provider_binding": provider_binding,
        "search_provider_binding_hash": search_provider_binding_fingerprint(provider_binding),
        "provider_registry_snapshot_hash": provider_binding.registry_snapshot_hash,
        "provider_capability_hash": provider_binding.capability_hash,
        "source_policy_set_hash": provider_binding.source_policy_set_hash,
        "source_policy_hash": provider_binding.source_policy_hash,
        "network_policy_hash": provider_binding.network_policy_hash,
        "research_scope_document": research_scope,
        "research_scope_hash": canonical_sha256(research_scope),
        "mandate": mandate,
        "mandate_version": mandate.version,
        "runtime_binding": runtime_binding,
        "runtime_activation_epoch": runtime_binding.activation_epoch,
        "runtime_generation": runtime_binding.generation,
        "planned_round_count": planned_round_count,
        "schedule_document": frozen_schedule,
        "schedule_hash": schedule_hash,
        "multiround_authority_document": frozen_multiround_authority,
        "multiround_authority_hash": multiround_authority_hash,
        "initial_query_strategy_hash": initial_query_strategy_hash,
        "budget_limit_micros": budget_limit_micros,
        "admitted_at": admitted_at,
        "expires_at": expires_at,
        "customer_side_effects": False,
    }
    existing = (
        _bound_study_queryset()
        .filter(
            organization_id=organization_id,
            study_key=study_key,
        )
        .first()
    )
    if existing is not None:
        exact_replay = True
        for field_name, expected in study_values.items():
            actual = (
                getattr(existing, f"{field_name}_id", None)
                if hasattr(expected, "pk")
                else getattr(existing, field_name)
            )
            wanted = expected.pk if hasattr(expected, "pk") else expected
            if actual != wanted:
                exact_replay = False
                break
        if exact_replay:
            _assert_live_shadow_preflight(existing, checked_at=admitted_at)
            return existing
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_KEY_CONFLICT")
    candidate = LiveShadowStudy(**study_values)
    _assert_live_shadow_preflight(candidate, checked_at=admitted_at)
    return _clean_save(candidate)


@transaction.atomic
def start_search_run(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    provider_binding_id: UUID | str,
    run_key: str,
    round_number: int,
    scheduled_for: datetime,
    query_strategy_hash: str,
    query_document: Mapping[str, Any],
    query_contract_version: str,
    initial_cursor: str | None,
    started_at: datetime,
    correlation_id: UUID | None = None,
) -> SearchRun:
    if query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        production_identifiers = None
    else:
        production_identifiers = _validated_production_search_identifier_pair(
            run_key=run_key,
            query_id=(
                query_document.get("query_id") if isinstance(query_document, Mapping) else None
            ),
        )
    if production_identifiers is not None:
        run_key, production_query_id = production_identifiers
    else:
        production_query_id = None
        run_key = _validated_ledger_identifier(
            run_key,
            error_code="SEARCH_RUN_KEY_INVALID",
        )
    scoped_study = _get_scoped(
        LiveShadowStudy,
        organization_id=organization_id,
        object_id=study_id,
    )
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=scoped_study.id)
    if production_identifiers is not None:
        run_key = _validated_canonical_production_search_run_key(
            run_key,
            expected_study_id=study.id,
            expected_round_number=round_number,
        )
    if str(provider_binding_id) != str(study.search_provider_binding_id):
        raise MarketResearchConflict("SEARCH_PROVIDER_BINDING_NOT_FROZEN_BY_STUDY")
    binding = study.search_provider_binding
    if started_at.tzinfo is None or scheduled_for.tzinfo is None:
        raise MarketResearchConflict("SEARCH_RUN_TIMESTAMPS_MUST_BE_AWARE")
    started_at = started_at.astimezone(UTC)
    scheduled_for = scheduled_for.astimezone(UTC)
    _assert_live_shadow_preflight(study, checked_at=started_at)
    _, schedule = _validated_schedule(
        study.schedule_document,
        planned_round_count=study.planned_round_count,
    )
    if schedule.get(round_number) != scheduled_for:
        raise MarketResearchConflict("SEARCH_ROUND_SCHEDULE_MISMATCH")
    if started_at < scheduled_for:
        raise MarketResearchConflict("SEARCH_ROUND_STARTED_EARLY")
    if round_number > 1:
        try:
            prior = LiveShadowStrategyDecision.objects.get(
                organization_id=organization_id,
                study=study,
                round_number=round_number - 1,
            )
        except LiveShadowStrategyDecision.DoesNotExist as error:
            raise MarketResearchConflict("PRIOR_STRATEGY_DECISION_REQUIRED") from error
        if (
            prior.action != LiveShadowStrategyAction.ITERATE
            or prior.next_query_strategy_hash != query_strategy_hash
            or prior.next_scheduled_for != scheduled_for
        ):
            raise MarketResearchConflict("SEARCH_STRATEGY_LINEAGE_MISMATCH")
    elif query_strategy_hash != study.initial_query_strategy_hash:
        raise MarketResearchConflict("SEARCH_STRATEGY_LINEAGE_MISMATCH")
    if query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        query, frozen_query_document = _validated_account_discovery_v2_query_document(
            query_document
        )
    elif query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
        query, frozen_query_document = _validated_live_query_document(query_document)
    elif query_contract_version == LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1:
        query = _validated_buyer_evidence_execution_query(
            query_document=query_document,
            query_contract_version=query_contract_version,
        )
        frozen_query_document = query.model_dump(mode="json")
    else:
        raise MarketResearchConflict("QUERY_CONTRACT_VERSION_UNSUPPORTED")
    if production_identifiers is not None:
        _validated_canonical_production_search_query_id(
            production_query_id,
            expected_study_id=study.id,
            expected_round_number=round_number,
        )
        if query.query_id != production_query_id:  # pragma: no cover - immutable DTO
            raise MarketResearchConflict("SEARCH_PRODUCTION_IDENTIFIER_PAIR_INVALID")
    if query.contract_version != query_contract_version:
        raise MarketResearchConflict("QUERY_CONTRACT_VERSION_MISMATCH")
    scope = study.research_scope_document
    if query.source_ids != (scope["source_id"],):
        raise MarketResearchConflict("QUERY_SOURCE_BINDING_MISMATCH")
    if query.product_snapshot_ref != scope["product_snapshot_ref"]:
        raise MarketResearchConflict("QUERY_PRODUCT_SNAPSHOT_MISMATCH")
    if tuple(query.geographic_regions) != tuple(scope["geographic_regions"]):
        raise MarketResearchConflict("QUERY_REGION_OUTSIDE_RESEARCH_SCOPE")
    if (
        scope.get("schema_version") == "live-shadow-research-scope-v2"
        and query_contract_version
        in {
            LIVE_SEARCH_CONTRACT_VERSION,
            LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
        }
        and (
            frozen_query_document.get("published_after") != scope.get("published_after")
            or frozen_query_document.get("published_before") != scope.get("published_before")
        )
    ):
        raise MarketResearchConflict("QUERY_PUBLICATION_WINDOW_OUTSIDE_RESEARCH_SCOPE")
    if query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        if query.product_snapshot_hash != study.product_snapshot_hash.removeprefix("sha256:"):
            raise MarketResearchConflict("QUERY_PRODUCT_SNAPSHOT_HASH_MISMATCH")
    elif query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
        if tuple(query.product_terms) != tuple(scope["product_terms"]):
            raise MarketResearchConflict("QUERY_PRODUCT_TERMS_OUTSIDE_RESEARCH_SCOPE")
        if tuple(query.application_terms) != tuple(scope["application_terms"]):
            raise MarketResearchConflict("QUERY_APPLICATION_OUTSIDE_RESEARCH_SCOPE")
        if query.target_account_type_hypothesis != scope["target_account_type"]:
            raise MarketResearchConflict("QUERY_ACCOUNT_TYPE_OUTSIDE_RESEARCH_SCOPE")
    else:
        if tuple(query.product_terms) != tuple(scope["product_terms"]):
            raise MarketResearchConflict("QUERY_PRODUCT_TERMS_OUTSIDE_RESEARCH_SCOPE")
    policy_page_size = binding.source_policy_document.get("max_page_size")
    if not isinstance(policy_page_size, int) or query.page_size > policy_page_size:
        raise MarketResearchConflict("QUERY_PAGE_SIZE_EXCEEDS_SOURCE_POLICY")
    if query.cursor != initial_cursor:
        raise MarketResearchConflict("QUERY_CURSOR_MISMATCH")
    query_hash = canonical_sha256(frozen_query_document)
    existing = SearchRun.objects.filter(
        organization_id=organization_id,
        run_key=run_key,
    ).first()
    if existing is not None:
        if (
            existing.study_id == study.id
            and existing.round_number == round_number
            and existing.scheduled_for == scheduled_for
            and existing.provider_binding_id == binding.id
            and existing.query_contract_version == query_contract_version
            and existing.query_document == frozen_query_document
            and existing.query_hash == query_hash
            and existing.query_strategy_hash == query_strategy_hash
            and existing.initial_cursor == initial_cursor
            and existing.started_at == started_at
            and existing.correlation_id == (correlation_id or study.correlation_id)
        ):
            return existing
        raise MarketResearchConflict("SEARCH_RUN_KEY_CONFLICT")
    return _clean_save(
        SearchRun(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=correlation_id or study.correlation_id,
            study=study,
            round_number=round_number,
            scheduled_for=scheduled_for,
            product_snapshot_id=study.product_snapshot_id,
            product_snapshot_hash=study.product_snapshot_hash,
            mandate_id=study.mandate_id,
            mandate_version=study.mandate_version,
            runtime_binding_id=study.runtime_binding_id,
            runtime_activation_epoch=study.runtime_activation_epoch,
            runtime_generation=study.runtime_generation,
            query_strategy_hash=query_strategy_hash,
            provider_binding=binding,
            run_key=run_key,
            query_contract_version=query_contract_version,
            query_document=frozen_query_document,
            query_hash=query_hash,
            initial_cursor=initial_cursor,
            provider_id=binding.provider_id,
            provider_version=binding.provider_version,
            binding_version=binding.binding_version,
            source_id=binding.source_id,
            source_policy_version=binding.source_policy_version,
            source_policy_hash=binding.source_policy_hash,
            source_policy_expires_at=binding.source_policy_expires_at,
            authorization_basis=binding.authorization_basis,
            access_method=binding.access_method,
            started_at=started_at,
            status=SearchRunStatus.RUNNING,
        )
    )


def start_account_discovery_search_run_v2(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    provider_binding_id: UUID | str,
    run_key: str,
    round_number: int,
    scheduled_for: datetime,
    query_strategy_hash: str,
    query: LiveAccountDiscoveryQueryV2 | Mapping[str, Any],
    initial_cursor: str | None,
    started_at: datetime,
    correlation_id: UUID | None = None,
) -> SearchRun:
    """Explicitly persist one V2 variant against caller-supplied frozen lineage.

    This function does not derive a Study or reinterpret QueryPlan semantics.
    The caller must provide the already-authorized Study/binding/schedule; the
    service only enforces their exact product, source, region, cursor and
    runtime fences.
    """

    query_document = (
        query.model_dump(mode="json")
        if isinstance(query, LiveAccountDiscoveryQueryV2)
        else dict(query)
    )
    return start_search_run(
        organization_id=organization_id,
        study_id=study_id,
        provider_binding_id=provider_binding_id,
        run_key=run_key,
        round_number=round_number,
        scheduled_for=scheduled_for,
        query_strategy_hash=query_strategy_hash,
        query_document=query_document,
        query_contract_version=LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
        initial_cursor=initial_cursor,
        started_at=started_at,
        correlation_id=correlation_id,
    )


@transaction.atomic
def _reserve_search_attempt_with_contract(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    reservation_key: str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
    reserved_cost_micros: int,
    quota_window_start: datetime,
    quota_window_end: datetime,
    quota_request_limit: int,
    quota_cost_limit_micros: int,
    reserved_at: datetime,
    operation_kind: str,
    account_discovery_capabilities_v2: LiveAccountDiscoveryCapabilitiesV2 | None,
) -> SearchAttempt:
    reservation_key = _validated_ledger_identifier(
        reservation_key,
        error_code="SEARCH_ATTEMPT_RESERVATION_KEY_INVALID",
        max_length=180,
    )
    if (
        reserved_at.tzinfo is None
        or quota_window_start.tzinfo is None
        or quota_window_end.tzinfo is None
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_TIMESTAMPS_MUST_BE_AWARE")
    reserved_at = reserved_at.astimezone(UTC)
    quota_window_start = quota_window_start.astimezone(UTC)
    quota_window_end = quota_window_end.astimezone(UTC)
    if (
        quota_window_start.second != 0
        or quota_window_start.microsecond != 0
        or quota_window_end != quota_window_start + timedelta(minutes=1)
        or not quota_window_start <= reserved_at < quota_window_end
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_WINDOW_INVALID")
    if (
        not isinstance(quota_request_limit, int)
        or isinstance(quota_request_limit, bool)
        or quota_request_limit < 1
        or not isinstance(quota_cost_limit_micros, int)
        or isinstance(quota_cost_limit_micros, bool)
        or quota_cost_limit_micros < 0
        or not isinstance(reserved_cost_micros, int)
        or isinstance(reserved_cost_micros, bool)
        or reserved_cost_micros < 0
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_LIMIT_INVALID")
    scoped_run = _get_scoped(
        SearchRun,
        organization_id=organization_id,
        object_id=search_run_id,
    )
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("provider_binding")
        .get(id=scoped_run.id)
    )
    v2_query: LiveAccountDiscoveryQueryV2 | None = None
    v2_capabilities_hash: str | None = None
    if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
        if run.query_contract_version != LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
            raise MarketResearchConflict("ACCOUNT_DISCOVERY_V2_RUN_CONTRACT_REQUIRED")
        v2_query, _ = _validated_account_discovery_v2_query_document(run.query_document)
        if account_discovery_capabilities_v2 is None:
            raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITIES_REQUIRED")
        _, v2_capabilities_hash = _validated_account_discovery_v2_capabilities(
            capabilities=account_discovery_capabilities_v2,
            binding=run.provider_binding,
            query=v2_query,
        )
        if reserved_cost_micros != v2_query.max_cost_micros:
            raise MarketResearchConflict("ACCOUNT_DISCOVERY_V2_WORST_CASE_COST_MUST_BE_RESERVED")
    elif operation_kind == SearchOperationKind.BUYER_EVIDENCE_SEARCH:
        if run.query_contract_version not in {
            LIVE_SEARCH_CONTRACT_VERSION,
            LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
        }:
            raise MarketResearchConflict("BUYER_EVIDENCE_RUN_CONTRACT_REQUIRED")
        if account_discovery_capabilities_v2 is not None:
            raise MarketResearchConflict("SEARCH_V2_CAPABILITIES_NOT_ALLOWED")
    else:
        raise MarketResearchConflict("SEARCH_ATTEMPT_OPERATION_KIND_INVALID")
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    _assert_live_shadow_preflight(study, checked_at=reserved_at)
    if run.provider_binding_id != study.search_provider_binding_id:
        raise MarketResearchConflict("SEARCH_PROVIDER_BINDING_NOT_FROZEN_BY_STUDY")
    existing = (
        SearchAttempt.objects.select_related("quota_window")
        .filter(
            organization_id=run.organization_id,
            reservation_key=reservation_key,
        )
        .first()
    )
    if existing is not None:
        quota = existing.quota_window
        if (
            existing.search_run_id == run.id
            and existing.operation_kind == operation_kind
            and existing.page_ordinal == page_ordinal
            and existing.attempt_ordinal == attempt_ordinal
            and existing.request_cursor == request_cursor
            and existing.reserved_cost_micros == reserved_cost_micros
            and existing.reserved_at == reserved_at
            and quota.window_start == quota_window_start
            and quota.window_end == quota_window_end
            and quota.request_limit == quota_request_limit
            and quota.cost_limit_micros == quota_cost_limit_micros
        ):
            return existing
        raise MarketResearchConflict("SEARCH_ATTEMPT_RESERVATION_KEY_CONFLICT")
    if run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SEARCH_RUN_NOT_RUNNING")
    if page_ordinal != run.page_count + 1:
        raise MarketResearchConflict("SEARCH_ATTEMPT_PAGE_ORDINAL_GAP")
    expected_cursor = run.initial_cursor if page_ordinal == 1 else run.output_cursor
    if request_cursor != expected_cursor:
        raise MarketResearchConflict("SEARCH_ATTEMPT_CURSOR_DISCONTINUITY")
    if SearchPageReceipt.objects.filter(search_run=run, page_ordinal=page_ordinal).exists():
        raise MarketResearchConflict("SEARCH_PAGE_ALREADY_COMMITTED")
    if SearchAttempt.objects.filter(
        search_run=run,
        page_ordinal=page_ordinal,
        status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
    ).exists():
        raise MarketResearchConflict("SEARCH_ATTEMPT_ALREADY_ACTIVE")
    policy_request_limit = run.provider_binding.source_policy_document.get(
        "max_requests_per_minute"
    )
    if not isinstance(policy_request_limit, int) or quota_request_limit > policy_request_limit:
        raise MarketResearchConflict("SEARCH_QUOTA_LIMIT_INVALID")
    quota, _ = LiveProviderQuotaWindow.objects.get_or_create(
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        provider_id=run.provider_id,
        provider_version=run.provider_version,
        source_id=run.source_id,
        source_policy_hash=run.source_policy_hash,
        window_start=quota_window_start,
        window_end=quota_window_end,
        defaults={
            "request_limit": quota_request_limit,
            "cost_limit_micros": quota_cost_limit_micros,
        },
    )
    quota = LiveProviderQuotaWindow.objects.select_for_update().get(id=quota.id)
    if (
        quota.request_limit != quota_request_limit
        or quota.cost_limit_micros != quota_cost_limit_micros
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_LIMIT_CONFLICT")
    if quota.reserved_request_count + quota.consumed_request_count + 1 > quota.request_limit:
        raise MarketResearchConflict("SEARCH_GLOBAL_REQUEST_QUOTA_EXHAUSTED")
    if (
        quota.reserved_cost_micros + quota.charged_cost_micros + reserved_cost_micros
        > quota.cost_limit_micros
    ):
        raise MarketResearchConflict("SEARCH_GLOBAL_COST_QUOTA_EXHAUSTED")
    if (
        study.reserved_cost_micros + study.charged_cost_micros + reserved_cost_micros
        > study.budget_limit_micros
    ):
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_BUDGET_EXHAUSTED")
    quota.reserved_request_count += 1
    quota.reserved_cost_micros += reserved_cost_micros
    quota.full_clean()
    quota.save(update_fields=["reserved_request_count", "reserved_cost_micros", "updated_at"])
    study.reserved_cost_micros += reserved_cost_micros
    study.full_clean()
    study.save(update_fields=["reserved_cost_micros", "updated_at"])
    reservation_projection = {
        "attempt_ordinal": attempt_ordinal,
        "page_ordinal": page_ordinal,
        "provider_id": run.provider_id,
        "provider_version": run.provider_version,
        "query_hash": run.query_hash,
        "quota_window_id": str(quota.id),
        "request_cursor": request_cursor,
        "reservation_key": reservation_key,
        "reserved_at": reserved_at.isoformat(),
        "reserved_cost_micros": reserved_cost_micros,
        "search_run_id": str(run.id),
        "source_id": run.source_id,
        "source_policy_hash": run.source_policy_hash,
    }
    attempt = SearchAttempt(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        search_run=run,
        operation_kind=operation_kind,
        quota_window=quota,
        reservation_key=reservation_key,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=request_cursor,
        query_hash=run.query_hash,
        provider_id=run.provider_id,
        provider_version=run.provider_version,
        source_id=run.source_id,
        source_policy_hash=run.source_policy_hash,
        reserved_cost_micros=reserved_cost_micros,
        reserved_at=reserved_at,
        status=SearchAttemptStatus.RESERVED,
        customer_side_effects=False,
    )
    request_nonce = provider_canonical_sha256(
        {
            "reservation_projection_hash": canonical_sha256(reservation_projection),
            "search_attempt_ref": str(attempt.id),
        }
    )
    reservation_document = {**reservation_projection, "request_nonce": request_nonce}
    if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
        if v2_query is None or v2_capabilities_hash is None:  # pragma: no cover
            raise MarketResearchConflict("ACCOUNT_DISCOVERY_V2_RESERVATION_INVALID")
        execution_request = LiveAccountDiscoveryExecutionRequestV2(
            search_attempt_ref=str(attempt.id),
            provider_binding_ref=str(run.provider_binding_id),
            request_nonce=request_nonce,
            provider_capabilities_hash=v2_capabilities_hash,
            query_hash=run.query_hash,
            query=v2_query,
        )
    else:
        frozen_query = _validated_buyer_evidence_execution_query(
            query_document=run.query_document,
            query_contract_version=run.query_contract_version,
        )
        execution_request = LiveSearchExecutionRequestV1(
            search_attempt_ref=str(attempt.id),
            provider_binding_ref=str(run.provider_binding_id),
            request_nonce=request_nonce,
            provider_capabilities_hash=run.provider_binding.capability_hash,
            query_hash=run.query_hash,
            query=frozen_query,
        )
    execution_request_document = execution_request.model_dump(mode="json")
    attempt.reservation_document = reservation_document
    attempt.reservation_hash = canonical_sha256(reservation_document)
    attempt.request_nonce = request_nonce
    attempt.execution_request_document = execution_request_document
    attempt.execution_request_hash = canonical_sha256(execution_request_document)
    return _clean_save(attempt)


def reserve_search_attempt(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    reservation_key: str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
    reserved_cost_micros: int,
    quota_window_start: datetime,
    quota_window_end: datetime,
    quota_request_limit: int,
    quota_cost_limit_micros: int,
    reserved_at: datetime,
) -> SearchAttempt:
    """Preserve the historical buyer-evidence V1 reservation API."""

    return _reserve_search_attempt_with_contract(
        organization_id=organization_id,
        search_run_id=search_run_id,
        reservation_key=reservation_key,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=request_cursor,
        reserved_cost_micros=reserved_cost_micros,
        quota_window_start=quota_window_start,
        quota_window_end=quota_window_end,
        quota_request_limit=quota_request_limit,
        quota_cost_limit_micros=quota_cost_limit_micros,
        reserved_at=reserved_at,
        operation_kind=SearchOperationKind.BUYER_EVIDENCE_SEARCH,
        account_discovery_capabilities_v2=None,
    )


def reserve_account_discovery_attempt_v2(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    reservation_key: str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
    reserved_cost_micros: int,
    quota_window_start: datetime,
    quota_window_end: datetime,
    quota_request_limit: int,
    quota_cost_limit_micros: int,
    reserved_at: datetime,
    provider_capabilities: LiveAccountDiscoveryCapabilitiesV2,
) -> SearchAttempt:
    """Reserve a V2 ledger attempt without enabling production network dispatch."""

    return _reserve_search_attempt_with_contract(
        organization_id=organization_id,
        search_run_id=search_run_id,
        reservation_key=reservation_key,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=request_cursor,
        reserved_cost_micros=reserved_cost_micros,
        quota_window_start=quota_window_start,
        quota_window_end=quota_window_end,
        quota_request_limit=quota_request_limit,
        quota_cost_limit_micros=quota_cost_limit_micros,
        reserved_at=reserved_at,
        operation_kind=SearchOperationKind.ACCOUNT_DISCOVERY,
        account_discovery_capabilities_v2=provider_capabilities,
    )


@transaction.atomic
def begin_search_attempt_network(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    network_started_at: datetime,
) -> SearchAttempt:
    scoped = _get_scoped(
        SearchAttempt,
        organization_id=organization_id,
        object_id=search_attempt_id,
    )
    attempt = (
        SearchAttempt.objects.select_for_update(of=("self",))
        .select_related("quota_window")
        .get(id=scoped.id)
    )
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    if network_started_at.tzinfo is None:
        raise MarketResearchConflict("SEARCH_NETWORK_START_MUST_BE_AWARE")
    network_started_at = network_started_at.astimezone(UTC)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    _assert_live_shadow_preflight(study, checked_at=network_started_at)
    if run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SEARCH_RUN_NOT_RUNNING")
    if run.provider_binding_id != study.search_provider_binding_id:
        raise MarketResearchConflict("SEARCH_PROVIDER_BINDING_NOT_FROZEN_BY_STUDY")
    if attempt.status == SearchAttemptStatus.RUNNING:
        if attempt.network_started_at == network_started_at:
            return attempt
        raise MarketResearchConflict("SEARCH_NETWORK_START_REPLAY_CONFLICT")
    if attempt.status != SearchAttemptStatus.RESERVED:
        raise MarketResearchConflict("SEARCH_ATTEMPT_NOT_RESERVED")
    quota = attempt.quota_window
    if not quota.window_start <= network_started_at < quota.window_end:
        raise MarketResearchConflict("SEARCH_QUOTA_LEASE_EXPIRED")
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.network_started_at = network_started_at
    attempt.full_clean()
    attempt.save(update_fields=["status", "network_started_at", "updated_at"])
    return attempt


@transaction.atomic
def load_frozen_search_execution_request(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
) -> LiveSearchExecutionRequestV1:
    """Return the only buyer-evidence payload visible to the network role.

    Account-discovery attempts use a different loader here: the network role must
    pick the loader that matches the frozen operation discriminator.
    """

    organization_id = _set_live_shadow_organization_context(organization_id)
    try:
        attempt = SearchAttempt.objects.select_related("search_run__provider_binding").get(
            id=search_attempt_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SearchAttempt.DoesNotExist as error:
        raise MarketResearchScopeError(
            "SearchAttempt is outside LIVE organization scope"
        ) from error
    if attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
        raise MarketResearchConflict(
            "SEARCH_LOADER_OPERATION_KIND_MISMATCH",
            "account-discovery attempts require the discovery loader",
        )
    if attempt.status != SearchAttemptStatus.RUNNING or attempt.network_started_at is None:
        raise MarketResearchConflict("SEARCH_ATTEMPT_NOT_RUNNING")
    run = attempt.search_run
    if run.query_contract_version not in {
        LIVE_SEARCH_CONTRACT_VERSION,
        LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    }:
        raise MarketResearchConflict("SEARCH_RUN_CONTRACT_UNSUPPORTED")
    try:
        request = LiveSearchExecutionRequestV1.model_validate_json(
            json.dumps(
                attempt.execution_request_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SEARCH_EXECUTION_REQUEST_INVALID") from error
    if (
        canonical_sha256(attempt.execution_request_document) != attempt.execution_request_hash
        or request.search_attempt_ref != str(attempt.id)
        or request.provider_binding_ref != str(run.provider_binding_id)
        or request.provider_capabilities_hash != run.provider_binding.capability_hash
        or request.request_nonce != attempt.request_nonce
        or request.query_hash != attempt.query_hash
        or request.query.model_dump(mode="json") != run.query_document
    ):
        raise MarketResearchConflict("LIVE_SEARCH_EXECUTION_REQUEST_LINEAGE_MISMATCH")
    return request


@transaction.atomic
def load_frozen_account_discovery_execution_request(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
) -> LiveAccountDiscoveryExecutionRequestV1 | LiveAccountDiscoveryExecutionRequestV2:
    """Return the only account-discovery payload visible to the network role.

    Mirror of ``load_frozen_search_execution_request`` that rejects
    buyer-evidence attempts so one attempt can never be executed under the
    wrong operation contract.
    """

    organization_id = _set_live_shadow_organization_context(organization_id)
    try:
        attempt = SearchAttempt.objects.select_related("search_run__provider_binding").get(
            id=search_attempt_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SearchAttempt.DoesNotExist as error:
        raise MarketResearchScopeError(
            "SearchAttempt is outside LIVE organization scope"
        ) from error
    if attempt.operation_kind != SearchOperationKind.ACCOUNT_DISCOVERY:
        raise MarketResearchConflict(
            "ACCOUNT_DISCOVERY_LOADER_OPERATION_KIND_MISMATCH",
            "buyer-evidence attempts require the search loader",
        )
    if attempt.status != SearchAttemptStatus.RUNNING or attempt.network_started_at is None:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_ATTEMPT_NOT_RUNNING")
    run = attempt.search_run
    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        request_model = LiveAccountDiscoveryExecutionRequestV2
    elif run.query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
        request_model = LiveAccountDiscoveryExecutionRequestV1
    else:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_RUN_CONTRACT_UNSUPPORTED")
    try:
        request = request_model.model_validate_json(
            json.dumps(
                attempt.execution_request_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_EXECUTION_REQUEST_INVALID") from error
    if (
        canonical_sha256(attempt.execution_request_document) != attempt.execution_request_hash
        or request.search_attempt_ref != str(attempt.id)
        or request.provider_binding_ref != str(run.provider_binding_id)
        or (
            run.query_contract_version == LIVE_SEARCH_CONTRACT_VERSION
            and request.provider_capabilities_hash != run.provider_binding.capability_hash
        )
        or request.request_nonce != attempt.request_nonce
        or request.query_hash != attempt.query_hash
        or request.query.model_dump(mode="json") != run.query_document
    ):
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_EXECUTION_REQUEST_LINEAGE_MISMATCH")
    return request


def _settle_search_attempt_capacity(
    *,
    attempt: SearchAttempt,
    charged_cost_micros: int,
    network_consumed: bool,
) -> None:
    study = LiveShadowStudy.objects.select_for_update().get(id=attempt.search_run.study_id)
    quota = LiveProviderQuotaWindow.objects.select_for_update().get(id=attempt.quota_window_id)
    if (
        quota.reserved_request_count < 1
        or quota.reserved_cost_micros < attempt.reserved_cost_micros
        or study.reserved_cost_micros < attempt.reserved_cost_micros
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_LEDGER_INCONSISTENT")
    quota.reserved_request_count -= 1
    quota.reserved_cost_micros -= attempt.reserved_cost_micros
    study.reserved_cost_micros -= attempt.reserved_cost_micros
    if network_consumed:
        quota.consumed_request_count += 1
        quota.charged_cost_micros += charged_cost_micros
        study.charged_cost_micros += charged_cost_micros
    quota.full_clean()
    study.full_clean()
    quota.save(
        update_fields=[
            "reserved_request_count",
            "consumed_request_count",
            "reserved_cost_micros",
            "charged_cost_micros",
            "updated_at",
        ]
    )
    study.save(update_fields=["reserved_cost_micros", "charged_cost_micros", "updated_at"])


@transaction.atomic
def commit_search_page_receipt(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    result_page: LiveSearchResultPageV1 | Mapping[str, Any],
    receipt_verifier: LiveSearchProviderV1,
    actual_cost_micros: int | None = None,
) -> SearchPageReceipt:
    scoped = _get_scoped(
        SearchAttempt,
        organization_id=organization_id,
        object_id=search_attempt_id,
    )
    attempt = SearchAttempt.objects.select_for_update(of=("self",)).get(id=scoped.id)
    if attempt.operation_kind != SearchOperationKind.BUYER_EVIDENCE_SEARCH:
        raise MarketResearchConflict("SEARCH_COMMIT_OPERATION_KIND_MISMATCH")
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("study__mandate", "study__runtime_binding", "provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    try:
        parsed_result_page = LiveSearchResultPageV1.model_validate_json(
            result_page.model_dump_json()
            if isinstance(result_page, LiveSearchResultPageV1)
            else json.dumps(
                dict(result_page),
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SEARCH_RESULT_PAGE_INVALID") from error
    binding = run.provider_binding
    if (
        parsed_result_page.query_id != run.query_document.get("query_id")
        or parsed_result_page.provider_id != run.provider_id
        or parsed_result_page.search_attempt_ref != str(attempt.id)
        or parsed_result_page.provider_binding_ref != str(binding.id)
        or parsed_result_page.request_nonce != attempt.request_nonce
        or parsed_result_page.provider_capabilities_hash != binding.capability_hash
        or parsed_result_page.query_hash != attempt.query_hash
        or parsed_result_page.response_receipt_key_id != binding.response_receipt_key_id
        or parsed_result_page.response_receipt_key_version != binding.response_receipt_key_version
        or any(item.source_id != run.source_id for item in parsed_result_page.observations)
        or any(
            source_ref.source_id != run.source_id
            or source_ref.authorization_basis.value != binding.authorization_basis
            or source_ref.access_method.value != binding.access_method
            or source_ref.terms_content_hash
            != binding.source_policy_document.get("terms_content_hash")
            for observation in parsed_result_page.observations
            for source_ref in observation.source_refs
        )
    ):
        raise MarketResearchScopeError("SEARCH_RESULT_PAGE_BINDING_MISMATCH")
    result_page_document = parsed_result_page.model_dump(mode="json")
    canonical_rejections = [
        item.model_dump(mode="json") for item in parsed_result_page.rejection_reason_counts
    ]
    next_cursor = parsed_result_page.next_cursor
    provider_response_hash = parsed_result_page.provider_response_hash
    result_set_hash = parsed_result_page.result_set_hash
    raw_hit_count = parsed_result_page.raw_hit_count
    accepted_hit_count = parsed_result_page.accepted_hit_count
    rejected_hit_count = parsed_result_page.rejected_hit_count
    captured_at = parsed_result_page.captured_at.astimezone(UTC)
    if any(
        source_ref.captured_at > captured_at
        for observation in parsed_result_page.observations
        for source_ref in observation.source_refs
    ):
        raise MarketResearchConflict("SEARCH_RECEIPT_PREDATES_SOURCE_METADATA")
    charge = attempt.reserved_cost_micros if actual_cost_micros is None else actual_cost_micros
    if (
        not isinstance(charge, int)
        or isinstance(charge, bool)
        or charge < 0
        or charge > attempt.reserved_cost_micros
    ):
        raise MarketResearchConflict("SEARCH_ACTUAL_COST_INVALID")
    receipt_document: dict[str, Any] = {
        "accepted_hit_count": accepted_hit_count,
        "candidate_count": accepted_hit_count,
        "captured_at": captured_at.isoformat(),
        "execution_request_hash": attempt.execution_request_hash,
        "next_cursor": next_cursor,
        "page_ordinal": attempt.page_ordinal,
        "provider_id": run.provider_id,
        "provider_receipt_hmac": parsed_result_page.provider_receipt_hmac,
        "provider_receipt_payload_hash": parsed_result_page.provider_receipt_payload_hash,
        "provider_receipt_verified_at": None,
        "provider_response_hash": provider_response_hash,
        "provider_version": run.provider_version,
        "query_hash": run.query_hash,
        "request_cursor": attempt.request_cursor,
        "raw_hit_count": raw_hit_count,
        "rejected_hit_count": rejected_hit_count,
        "rejection_reason_counts": canonical_rejections,
        "result_set_hash": result_set_hash,
        "response_receipt_key_id": parsed_result_page.response_receipt_key_id,
        "response_receipt_key_version": parsed_result_page.response_receipt_key_version,
        "result_page_hash": canonical_sha256(result_page_document),
        "search_attempt_id": str(attempt.id),
        "search_run_id": str(run.id),
        "source_policy_hash": run.source_policy_hash,
    }
    existing = SearchPageReceipt.objects.filter(search_attempt=attempt).first()
    if existing is not None:
        idempotency_document = dict(receipt_document)
        idempotency_document["provider_receipt_verified_at"] = (
            existing.provider_receipt_verified_at.isoformat()
        )
        if (
            attempt.status == SearchAttemptStatus.SUCCEEDED
            and attempt.charged_cost_micros == charge
            and existing.result_page_document == result_page_document
            and existing.receipt_document == idempotency_document
            and existing.receipt_hash == canonical_sha256(idempotency_document)
            and canonical_sha256(existing.result_page_document)
            == idempotency_document["result_page_hash"]
        ):
            return existing
        raise MarketResearchConflict("SEARCH_ATTEMPT_RECEIPT_CONFLICT")
    if attempt.status != SearchAttemptStatus.RUNNING or run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SEARCH_ATTEMPT_NOT_RUNNING")
    if attempt.network_started_at is None or captured_at < attempt.network_started_at:
        raise MarketResearchConflict("SEARCH_RECEIPT_PREDATES_NETWORK")
    boundary_checked_at = timezone.now().astimezone(UTC)
    study = run.study
    if (
        boundary_checked_at < study.admitted_at
        or boundary_checked_at >= study.expires_at
        or study.mandate.status != "ACTIVE"
        or study.runtime_binding.desired_state != "RUNNING"
        # DEGRADED is a RUNNING-desired transient (one bounded child failed);
        # canonical replay of already-completed research must still commit.
        or study.runtime_binding.observed_state not in {"RUNNING", "DEGRADED"}
        or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
        or study.runtime_binding.generation != study.runtime_generation
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RUNTIME_FENCE_CHANGED")
    if (
        boundary_checked_at < binding.admitted_at
        or (binding.expires_at is not None and boundary_checked_at >= binding.expires_at)
        or (
            binding.source_policy_expires_at is not None
            and boundary_checked_at >= binding.source_policy_expires_at
        )
    ):
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_EXPIRED")
    try:
        verifier_capabilities = LiveSearchCapabilitiesV1.model_validate(
            receipt_verifier.capabilities().model_dump(mode="python")
        )
    except (AttributeError, PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SEARCH_RECEIPT_VERIFIER_INVALID") from error
    if (
        provider_canonical_sha256(verifier_capabilities) != binding.capability_hash
        or verifier_capabilities.descriptor.provider_id != binding.provider_id
        or verifier_capabilities.descriptor.provider_version != binding.provider_version
        or verifier_capabilities.response_receipt_key_id != binding.response_receipt_key_id
        or verifier_capabilities.response_receipt_key_version
        != binding.response_receipt_key_version
    ):
        raise MarketResearchScopeError("SEARCH_RESULT_PAGE_BINDING_MISMATCH")
    try:
        receipt_verified = receipt_verifier.verify_search_receipt(parsed_result_page)
    except Exception as error:
        raise MarketResearchConflict("LIVE_SEARCH_RECEIPT_VERIFICATION_FAILED") from error
    if receipt_verified is not True:
        raise MarketResearchConflict("LIVE_SEARCH_RECEIPT_VERIFICATION_FAILED")
    provider_receipt_verified_at = _database_now()
    if provider_receipt_verified_at < captured_at:
        raise MarketResearchConflict("SEARCH_RECEIPT_VERIFICATION_PREDATES_CAPTURE")
    receipt_document["provider_receipt_verified_at"] = provider_receipt_verified_at.isoformat()
    receipt_hash = canonical_sha256(receipt_document)
    if attempt.page_ordinal != run.page_count + 1:
        raise MarketResearchConflict("SEARCH_PAGE_ORDINAL_GAP")
    _settle_search_attempt_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=True,
    )
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.charged_cost_micros = charge
    attempt.completed_at = captured_at
    # Terminal production attempts carry the database-side settlement
    # timestamp; the model constraint and the production guard reject any
    # other source, and receipt verification above already bounds it after
    # the capture.  Non-production attempts (no operation key) must stay
    # without one.
    if attempt.operation_key:
        attempt.ledger_completed_at = _database_now()
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "charged_cost_micros",
            "completed_at",
            "ledger_completed_at",
            "updated_at",
        ]
    )
    receipt = _clean_save(
        SearchPageReceipt(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            search_run=run,
            search_attempt=attempt,
            page_ordinal=attempt.page_ordinal,
            request_cursor=attempt.request_cursor,
            next_cursor=next_cursor,
            captured_at=captured_at,
            query_hash=run.query_hash,
            provider_id=run.provider_id,
            provider_version=run.provider_version,
            source_policy_hash=run.source_policy_hash,
            provider_response_hash=provider_response_hash,
            result_set_hash=result_set_hash,
            execution_request_hash=attempt.execution_request_hash,
            provider_receipt_payload_hash=parsed_result_page.provider_receipt_payload_hash,
            provider_receipt_hmac=parsed_result_page.provider_receipt_hmac,
            response_receipt_key_id=parsed_result_page.response_receipt_key_id,
            response_receipt_key_version=parsed_result_page.response_receipt_key_version,
            provider_receipt_verified_at=provider_receipt_verified_at,
            receipt_hash=receipt_hash,
            receipt_document=receipt_document,
            result_page_document=result_page_document,
            candidate_count=accepted_hit_count,
            raw_hit_count=raw_hit_count,
            accepted_hit_count=accepted_hit_count,
            rejected_hit_count=rejected_hit_count,
            rejection_reason_counts=canonical_rejections,
        )
    )
    run.output_cursor = next_cursor
    run.page_count += 1
    run.candidate_count += accepted_hit_count
    run.full_clean()
    run.save(update_fields=["output_cursor", "page_count", "candidate_count", "updated_at"])
    return receipt


@transaction.atomic
def commit_account_discovery_receipt(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    result_page: (
        LiveAccountDiscoveryResultPageV1 | LiveAccountDiscoveryResultPageV2 | Mapping[str, Any]
    ),
    receipt_verifier: LiveAccountDiscoveryProviderV1 | LiveAccountDiscoveryProviderV2,
    actual_cost_micros: int | None = None,
) -> SearchPageReceipt:
    """Commit an account-discovery page and persist its UNVERIFIED candidates.

    Mirror of ``commit_search_page_receipt`` under the frozen discovery
    contract: the result page is parsed with the discovery DTO family and
    every accepted observation is persisted via ``record_candidate_observation``
    with ``operation_kind=ACCOUNT_DISCOVERY``, which forces the permanent
    UNVERIFIED/UNKNOWN/metadata-only shape.  Buyer-evidence attempts are
    rejected here and vice versa.
    """

    scoped = _get_scoped(
        SearchAttempt,
        organization_id=organization_id,
        object_id=search_attempt_id,
    )
    attempt = SearchAttempt.objects.select_for_update(of=("self",)).get(id=scoped.id)
    if attempt.operation_kind != SearchOperationKind.ACCOUNT_DISCOVERY:
        raise MarketResearchConflict("DISCOVERY_COMMIT_OPERATION_KIND_MISMATCH")
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("study__mandate", "study__runtime_binding", "provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        result_model = LiveAccountDiscoveryResultPageV2
        receipt_contract_version = LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    elif run.query_contract_version == LIVE_SEARCH_CONTRACT_VERSION:
        result_model = LiveAccountDiscoveryResultPageV1
        receipt_contract_version = LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
    else:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_RUN_CONTRACT_UNSUPPORTED")
    try:
        parsed_result_page = result_model.model_validate_json(
            result_page.model_dump_json()
            if isinstance(
                result_page,
                (LiveAccountDiscoveryResultPageV1, LiveAccountDiscoveryResultPageV2),
            )
            else json.dumps(
                dict(result_page),
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_RESULT_PAGE_INVALID") from error
    binding = run.provider_binding
    v2_lineage_mismatch = False
    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        v2_lineage_mismatch = any(
            getattr(parsed_result_page, field_name) != run.query_document.get(field_name)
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
        if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
        else binding.capability_hash
    )
    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        source_ref_binding_mismatch = any(
            source_ref.source_id != run.source_id
            or not (
                (
                    source_ref.authorization_basis.value == binding.authorization_basis
                    and source_ref.access_method.value == binding.access_method
                    and source_ref.terms_content_hash
                    == binding.source_policy_document.get("terms_content_hash")
                )
                or (
                    source_ref.authorization_basis is DataAuthorizationBasis.PUBLIC_CORPORATE
                    and source_ref.access_method is LiveSourceAccessMethod.PUBLIC_WEB
                )
            )
            for observation in parsed_result_page.observations
            for source_ref in observation.source_refs
        )
    else:
        source_ref_binding_mismatch = any(
            source_ref.source_id != run.source_id
            or source_ref.authorization_basis.value != binding.authorization_basis
            or source_ref.access_method.value != binding.access_method
            or source_ref.terms_content_hash
            != binding.source_policy_document.get("terms_content_hash")
            for observation in parsed_result_page.observations
            for source_ref in observation.source_refs
        )
    if (
        parsed_result_page.query_id != run.query_document.get("query_id")
        or v2_lineage_mismatch
        or parsed_result_page.provider_id != run.provider_id
        or parsed_result_page.search_attempt_ref != str(attempt.id)
        or parsed_result_page.provider_binding_ref != str(binding.id)
        or parsed_result_page.request_nonce != attempt.request_nonce
        or parsed_result_page.provider_capabilities_hash != expected_capability_hash
        or parsed_result_page.query_hash != attempt.query_hash
        or parsed_result_page.response_receipt_key_id != binding.response_receipt_key_id
        or parsed_result_page.response_receipt_key_version != binding.response_receipt_key_version
        or any(item.source_id != run.source_id for item in parsed_result_page.observations)
        or source_ref_binding_mismatch
    ):
        raise MarketResearchScopeError("ACCOUNT_DISCOVERY_RESULT_PAGE_BINDING_MISMATCH")
    result_page_document = parsed_result_page.model_dump(mode="json")
    canonical_rejections = [
        item.model_dump(mode="json") for item in parsed_result_page.rejection_reason_counts
    ]
    next_cursor = parsed_result_page.next_cursor
    provider_response_hash = parsed_result_page.provider_response_hash
    result_set_hash = parsed_result_page.result_set_hash
    raw_hit_count = parsed_result_page.raw_hit_count
    accepted_hit_count = parsed_result_page.accepted_hit_count
    rejected_hit_count = parsed_result_page.rejected_hit_count
    captured_at = parsed_result_page.captured_at.astimezone(UTC)
    if any(
        source_ref.captured_at > captured_at
        for observation in parsed_result_page.observations
        for source_ref in observation.source_refs
    ):
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_RECEIPT_PREDATES_SOURCE_METADATA")
    charge = attempt.reserved_cost_micros if actual_cost_micros is None else actual_cost_micros
    if (
        not isinstance(charge, int)
        or isinstance(charge, bool)
        or charge < 0
        or charge > attempt.reserved_cost_micros
    ):
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_ACTUAL_COST_INVALID")
    receipt_document: dict[str, Any] = {
        "accepted_hit_count": accepted_hit_count,
        "candidate_count": accepted_hit_count,
        "captured_at": captured_at.isoformat(),
        "contract_version": receipt_contract_version,
        "execution_request_hash": attempt.execution_request_hash,
        "next_cursor": next_cursor,
        "page_ordinal": attempt.page_ordinal,
        "provider_id": run.provider_id,
        "provider_receipt_hmac": parsed_result_page.provider_receipt_hmac,
        "provider_receipt_payload_hash": parsed_result_page.provider_receipt_payload_hash,
        "provider_receipt_verified_at": None,
        "provider_response_hash": provider_response_hash,
        "provider_version": run.provider_version,
        "query_hash": run.query_hash,
        "request_cursor": attempt.request_cursor,
        "raw_hit_count": raw_hit_count,
        "rejected_hit_count": rejected_hit_count,
        "rejection_reason_counts": canonical_rejections,
        "result_set_hash": result_set_hash,
        "response_receipt_key_id": parsed_result_page.response_receipt_key_id,
        "response_receipt_key_version": parsed_result_page.response_receipt_key_version,
        "result_page_hash": canonical_sha256(result_page_document),
        "search_attempt_id": str(attempt.id),
        "search_run_id": str(run.id),
        "source_policy_hash": run.source_policy_hash,
    }
    existing = SearchPageReceipt.objects.filter(search_attempt=attempt).first()
    if existing is not None:
        idempotency_document = dict(receipt_document)
        idempotency_document["provider_receipt_verified_at"] = (
            existing.provider_receipt_verified_at.isoformat()
        )
        if (
            attempt.status == SearchAttemptStatus.SUCCEEDED
            and attempt.charged_cost_micros == charge
            and existing.result_page_document == result_page_document
            and existing.receipt_document == idempotency_document
            and existing.receipt_hash == canonical_sha256(idempotency_document)
            and canonical_sha256(existing.result_page_document)
            == idempotency_document["result_page_hash"]
        ):
            return existing
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_ATTEMPT_RECEIPT_CONFLICT")
    if attempt.status != SearchAttemptStatus.RUNNING or run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_ATTEMPT_NOT_RUNNING")
    if attempt.network_started_at is None or captured_at < attempt.network_started_at:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_RECEIPT_PREDATES_NETWORK")
    boundary_checked_at = timezone.now().astimezone(UTC)
    study = run.study
    if (
        boundary_checked_at < study.admitted_at
        or boundary_checked_at >= study.expires_at
        or study.mandate.status != "ACTIVE"
        or study.runtime_binding.desired_state != "RUNNING"
        # DEGRADED is a RUNNING-desired transient (one bounded child failed);
        # canonical replay of already-completed research must still commit.
        or study.runtime_binding.observed_state not in {"RUNNING", "DEGRADED"}
        or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
        or study.runtime_binding.generation != study.runtime_generation
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RUNTIME_FENCE_CHANGED")
    if (
        boundary_checked_at < binding.admitted_at
        or (binding.expires_at is not None and boundary_checked_at >= binding.expires_at)
        or (
            binding.source_policy_expires_at is not None
            and boundary_checked_at >= binding.source_policy_expires_at
        )
    ):
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_PROVIDER_ADMISSION_EXPIRED")
    if run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        try:
            verifier_capabilities = LiveAccountDiscoveryCapabilitiesV2.model_validate(
                receipt_verifier.account_discovery_capabilities_v2().model_dump(mode="python")
            )
            frozen_query, _ = _validated_account_discovery_v2_query_document(run.query_document)
            _, verifier_capabilities_hash = _validated_account_discovery_v2_capabilities(
                capabilities=verifier_capabilities,
                binding=binding,
                query=frozen_query,
            )
        except (
            AttributeError,
            PydanticValidationError,
            TypeError,
            ValueError,
            MarketResearchLedgerError,
        ) as error:
            raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_V2_VERIFIER_INVALID") from error
        if verifier_capabilities_hash != expected_capability_hash:
            raise MarketResearchScopeError("ACCOUNT_DISCOVERY_V2_RESULT_PAGE_BINDING_MISMATCH")
        try:
            receipt_verified = receipt_verifier.verify_account_discovery_receipt_v2(
                parsed_result_page
            )
        except Exception as error:
            raise MarketResearchConflict(
                "LIVE_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED"
            ) from error
    else:
        try:
            verifier_capabilities = LiveSearchCapabilitiesV1.model_validate(
                receipt_verifier.capabilities().model_dump(mode="python")
            )
        except (AttributeError, PydanticValidationError, TypeError, ValueError) as error:
            raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_VERIFIER_INVALID") from error
        if (
            provider_canonical_sha256(verifier_capabilities) != binding.capability_hash
            or verifier_capabilities.descriptor.provider_id != binding.provider_id
            or verifier_capabilities.descriptor.provider_version != binding.provider_version
            or verifier_capabilities.response_receipt_key_id != binding.response_receipt_key_id
            or verifier_capabilities.response_receipt_key_version
            != binding.response_receipt_key_version
        ):
            raise MarketResearchScopeError("ACCOUNT_DISCOVERY_RESULT_PAGE_BINDING_MISMATCH")
        try:
            receipt_verified = receipt_verifier.verify_account_discovery_receipt(parsed_result_page)
        except Exception as error:
            raise MarketResearchConflict(
                "LIVE_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED"
            ) from error
    if receipt_verified is not True:
        raise MarketResearchConflict("LIVE_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED")
    provider_receipt_verified_at = _database_now()
    if provider_receipt_verified_at < captured_at:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_PREDATES_CAPTURE")
    receipt_document["provider_receipt_verified_at"] = provider_receipt_verified_at.isoformat()
    receipt_hash = canonical_sha256(receipt_document)
    if attempt.page_ordinal != run.page_count + 1:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_PAGE_ORDINAL_GAP")
    _settle_search_attempt_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=True,
    )
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.charged_cost_micros = charge
    attempt.completed_at = captured_at
    # Terminal production attempts carry the database-side settlement
    # timestamp; the model constraint and the production guard reject any
    # other source, and receipt verification above already bounds it after
    # the capture.  Non-production attempts (no operation key) must stay
    # without one.
    if attempt.operation_key:
        attempt.ledger_completed_at = _database_now()
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "charged_cost_micros",
            "completed_at",
            "ledger_completed_at",
            "updated_at",
        ]
    )
    receipt = _clean_save(
        SearchPageReceipt(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            search_run=run,
            search_attempt=attempt,
            page_ordinal=attempt.page_ordinal,
            request_cursor=attempt.request_cursor,
            next_cursor=next_cursor,
            captured_at=captured_at,
            query_hash=run.query_hash,
            provider_id=run.provider_id,
            provider_version=run.provider_version,
            source_policy_hash=run.source_policy_hash,
            provider_response_hash=provider_response_hash,
            result_set_hash=result_set_hash,
            execution_request_hash=attempt.execution_request_hash,
            provider_receipt_payload_hash=parsed_result_page.provider_receipt_payload_hash,
            provider_receipt_hmac=parsed_result_page.provider_receipt_hmac,
            response_receipt_key_id=parsed_result_page.response_receipt_key_id,
            response_receipt_key_version=parsed_result_page.response_receipt_key_version,
            provider_receipt_verified_at=provider_receipt_verified_at,
            receipt_hash=receipt_hash,
            receipt_document=receipt_document,
            result_page_document=result_page_document,
            candidate_count=accepted_hit_count,
            raw_hit_count=raw_hit_count,
            accepted_hit_count=accepted_hit_count,
            rejected_hit_count=rejected_hit_count,
            rejection_reason_counts=canonical_rejections,
        )
    )
    for observation in parsed_result_page.observations:
        record_candidate_observation(
            organization_id=organization_id,
            search_run_id=run.id,
            page_receipt_id=receipt.id,
            provider_candidate_ref=observation.candidate_ref,
            source_id=observation.source_id,
            legal_name_hint=observation.legal_name_hint,
            jurisdiction_hint=observation.jurisdiction_hint,
            registration_identifier_hint=observation.registration_identifier_hint,
            official_domain_hint=observation.official_domain_hint,
            notice_identifier=observation.notice_identifier,
            notice_title=observation.notice_title,
            buyer_signal_type_hint=observation.buyer_signal_type_hint.value,
            published_at=observation.published_at,
            expires_at=observation.expires_at,
            sanitized_snippet=observation.sanitized_snippet,
            source_refs=observation.source_refs,
            operation_kind=SearchOperationKind.ACCOUNT_DISCOVERY,
        )
    run.output_cursor = next_cursor
    run.page_count += 1
    run.candidate_count += accepted_hit_count
    run.full_clean()
    run.save(update_fields=["output_cursor", "page_count", "candidate_count", "updated_at"])
    return receipt


@transaction.atomic
def fail_search_attempt(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    status: str,
    error_code: str,
    completed_at: datetime,
) -> SearchAttempt:
    error_code = _validated_reason_code(
        error_code,
        error_code="SEARCH_ATTEMPT_FAILURE_CODE_INVALID",
    )
    if status not in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
    }:
        raise MarketResearchConflict("SEARCH_ATTEMPT_FAILURE_STATUS_INVALID")
    if not error_code or completed_at.tzinfo is None:
        raise MarketResearchConflict("SEARCH_ATTEMPT_FAILURE_DETAILS_REQUIRED")
    completed_at = completed_at.astimezone(UTC)
    scoped = _get_scoped(
        SearchAttempt,
        organization_id=organization_id,
        object_id=search_attempt_id,
    )
    attempt = (
        SearchAttempt.objects.select_for_update(of=("self",))
        .select_related("search_run")
        .get(id=scoped.id)
    )
    if attempt.status == status:
        if attempt.error_code == error_code and attempt.completed_at == completed_at:
            return attempt
        raise MarketResearchConflict("SEARCH_ATTEMPT_FAILURE_CONFLICT")
    if attempt.status not in {SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING}:
        raise MarketResearchConflict("SEARCH_ATTEMPT_ALREADY_TERMINAL")
    if status == SearchAttemptStatus.AMBIGUOUS and attempt.status != SearchAttemptStatus.RUNNING:
        raise MarketResearchConflict("AMBIGUOUS_REQUIRES_NETWORK_START")
    network_consumed = attempt.status == SearchAttemptStatus.RUNNING
    charge = attempt.reserved_cost_micros if network_consumed else 0
    _settle_search_attempt_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=network_consumed,
    )
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = completed_at
    attempt.ledger_completed_at = completed_at
    attempt.charged_cost_micros = charge
    if not network_consumed:
        attempt.quota_released_at = attempt.completed_at
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "error_code",
            "completed_at",
            "ledger_completed_at",
            "charged_cost_micros",
            "quota_released_at",
            "updated_at",
        ]
    )
    return attempt


@transaction.atomic
def cancel_search_attempt_without_network(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    error_code: str,
    cancelled_at: datetime,
) -> SearchAttempt:
    error_code = _validated_reason_code(
        error_code,
        error_code="SEARCH_ATTEMPT_CANCELLATION_CODE_INVALID",
    )
    if cancelled_at.tzinfo is None:
        raise MarketResearchConflict("SEARCH_ATTEMPT_CANCELLATION_DETAILS_REQUIRED")
    cancelled_at = cancelled_at.astimezone(UTC)
    scoped = _get_scoped(
        SearchAttempt,
        organization_id=organization_id,
        object_id=search_attempt_id,
    )
    attempt = (
        SearchAttempt.objects.select_for_update(of=("self",))
        .select_related("search_run")
        .get(id=scoped.id)
    )
    if attempt.status == SearchAttemptStatus.CANCELLED:
        if attempt.error_code == error_code and attempt.completed_at == cancelled_at:
            return attempt
        raise MarketResearchConflict("SEARCH_ATTEMPT_CANCELLATION_CONFLICT")
    if attempt.status != SearchAttemptStatus.RESERVED or attempt.network_started_at is not None:
        raise MarketResearchConflict("NETWORK_STARTED_RESERVATION_CANNOT_RELEASE")
    _settle_search_attempt_capacity(
        attempt=attempt,
        charged_cost_micros=0,
        network_consumed=False,
    )
    attempt.status = SearchAttemptStatus.CANCELLED
    attempt.error_code = error_code
    attempt.completed_at = cancelled_at
    attempt.quota_released_at = attempt.completed_at
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "error_code",
            "completed_at",
            "quota_released_at",
            "updated_at",
        ]
    )
    return attempt


# Compatibility alias kept at the application boundary while callers migrate
# from the pre-attempt ledger API. It still requires an exact SearchAttempt.
record_search_page = commit_search_page_receipt


@transaction.atomic
def record_candidate_observation(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    page_receipt_id: UUID | str,
    provider_candidate_ref: str,
    source_id: str,
    legal_name_hint: str | None,
    jurisdiction_hint: str | None,
    registration_identifier_hint: str | None,
    official_domain_hint: str | None,
    notice_identifier: str,
    notice_title: str,
    buyer_signal_type_hint: str,
    published_at: datetime | None,
    expires_at: datetime | None,
    sanitized_snippet: str | None,
    source_refs: Sequence[LiveSearchSourceRefV1 | Mapping[str, Any]],
    operation_kind: str = SearchOperationKind.BUYER_EVIDENCE_SEARCH,
) -> SearchCandidateObservation:
    if operation_kind not in SearchOperationKind.values:
        raise MarketResearchConflict("CANDIDATE_OPERATION_KIND_INVALID")
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    page = _get_scoped(
        SearchPageReceipt,
        organization_id=organization_id,
        object_id=page_receipt_id,
    )
    if page.search_run_id != run.id:
        raise MarketResearchScopeError("CANDIDATE_PAGE_RUN_SCOPE_MISMATCH")
    if source_id != run.source_id:
        raise MarketResearchScopeError("CANDIDATE_SOURCE_RUN_MISMATCH")
    discovery_operation = operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
    if discovery_operation:
        page_contract_version = page.result_page_document.get("contract_version")
        if page_contract_version not in {
            LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
            LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
        }:
            raise MarketResearchScopeError("CANDIDATE_DISCOVERY_PAGE_CONTRACT_VERSION_MISMATCH")
    captured_at = page.captured_at
    legal_name_hint = (legal_name_hint or "").strip()
    jurisdiction_hint = (jurisdiction_hint or "").strip().upper()
    registration_identifier_hint = (
        _normalize_registration_identifier(registration_identifier_hint) or ""
    )
    official_domain_hint = _normalize_domain(official_domain_hint) or ""
    sanitized_snippet = (sanitized_snippet or "").strip()
    _reject_direct_contact_data(legal_name_hint, notice_title, sanitized_snippet)
    try:
        parsed_source_refs = tuple(
            (
                LiveAccountDiscoverySourceRefV1.model_validate_json(
                    item.model_dump_json()
                    if isinstance(item, LiveAccountDiscoverySourceRefV1)
                    else json.dumps(dict(item))
                )
                if discovery_operation
                else LiveSearchSourceRefV1.model_validate_json(
                    item.model_dump_json()
                    if isinstance(item, LiveSearchSourceRefV1)
                    else json.dumps(dict(item))
                )
            )
            for item in source_refs
        )
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("INVALID_CANDIDATE_SOURCE_REF") from error
    if not parsed_source_refs:
        raise MarketResearchConflict("CANDIDATE_SOURCE_REF_REQUIRED")
    if len({item.source_ref for item in parsed_source_refs}) != len(parsed_source_refs):
        raise MarketResearchConflict("DUPLICATE_CANDIDATE_SOURCE_REF")
    binding = run.provider_binding
    public_discovery_refs = (
        discovery_operation
        and page.result_page_document.get("contract_version")
        == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    )
    for source_ref in parsed_source_refs:
        common_mismatch = (
            source_ref.evidence_level is not LiveEvidenceLevel.SEARCH_METADATA_HINT
            or source_ref.source_id != source_id
        )
        if public_discovery_refs:
            policy_mismatch = not (
                (
                    source_ref.authorization_basis.value == binding.authorization_basis
                    and source_ref.access_method.value == binding.access_method
                    and source_ref.terms_content_hash
                    == binding.source_policy_document.get("terms_content_hash")
                )
                or (
                    source_ref.authorization_basis is DataAuthorizationBasis.PUBLIC_CORPORATE
                    and source_ref.access_method is LiveSourceAccessMethod.PUBLIC_WEB
                )
            )
        else:
            policy_mismatch = (
                source_ref.authorization_basis.value != binding.authorization_basis
                or source_ref.access_method.value != binding.access_method
                or source_ref.terms_content_hash
                != binding.source_policy_document.get("terms_content_hash")
            )
        if common_mismatch or policy_mismatch:
            raise MarketResearchScopeError("CANDIDATE_SOURCE_REF_BINDING_MISMATCH")
    try:
        observation_dto = (
            LiveAccountDiscoveryCandidateObservationV1
            if discovery_operation
            else LiveSearchCandidateObservationV1
        )
        observation = observation_dto.model_validate_json(
            json.dumps(
                {
                    "candidate_ref": provider_candidate_ref,
                    "source_id": source_id,
                    "legal_name_hint": legal_name_hint or None,
                    "jurisdiction_hint": jurisdiction_hint or None,
                    "registration_identifier_hint": registration_identifier_hint or None,
                    "official_domain_hint": official_domain_hint or None,
                    "notice_identifier": notice_identifier,
                    "notice_title": notice_title,
                    "buyer_signal_type_hint": buyer_signal_type_hint,
                    "published_at": published_at.isoformat() if published_at else None,
                    "expires_at": expires_at.isoformat() if expires_at else None,
                    "sanitized_snippet": sanitized_snippet or None,
                    "source_refs": [item.model_dump(mode="json") for item in parsed_source_refs],
                    "simulation": False,
                },
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except PydanticValidationError as error:
        raise MarketResearchConflict("INVALID_LIVE_SEARCH_CANDIDATE") from error
    source_ref_documents = [item.model_dump(mode="json") for item in observation.source_refs]
    source_ref_set_hash = canonical_sha256({"source_refs": source_ref_documents})
    observation_document = observation.model_dump(mode="json")
    frozen_page_observations = page.result_page_document.get("observations", [])
    exact_matches = [
        item
        for item in frozen_page_observations
        if isinstance(item, dict) and item.get("candidate_ref") == observation.candidate_ref
    ]
    if exact_matches != [observation_document]:
        raise MarketResearchConflict("CANDIDATE_NOT_ACCEPTED_BY_PAGE_RECEIPT")
    observation_hash = canonical_sha256(observation_document)
    existing = SearchCandidateObservation.objects.filter(
        organization_id=organization_id,
        search_run=run,
        provider_candidate_ref=provider_candidate_ref,
    ).first()
    if existing is not None:
        if existing.observation_hash == observation_hash:
            return existing
        raise MarketResearchConflict("CANDIDATE_OBSERVATION_CONFLICT")
    if run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("TERMINAL_SEARCH_RUN_CANDIDATE_APPEND_FORBIDDEN")
    return _clean_save(
        SearchCandidateObservation(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            search_run=run,
            page_receipt=page,
            provider_candidate_ref=provider_candidate_ref,
            source_id=source_id,
            legal_name_hint=legal_name_hint,
            jurisdiction_hint=jurisdiction_hint,
            registration_identifier_hint=registration_identifier_hint,
            official_domain_hint=official_domain_hint,
            notice_identifier=notice_identifier,
            notice_title=notice_title,
            buyer_signal_type_hint=buyer_signal_type_hint,
            published_at=published_at,
            expires_at=expires_at,
            sanitized_snippet=sanitized_snippet,
            captured_at=captured_at,
            observation_document=observation_document,
            observation_hash=observation_hash,
            source_ref_documents=source_ref_documents,
            source_ref_set_hash=source_ref_set_hash,
        )
    )


def _frozen_source_ref_document(
    candidate: SearchCandidateObservation,
    *,
    source_ref: str,
) -> tuple[
    dict[str, Any],
    LiveSearchSourceRefV1 | LiveAccountDiscoverySourceRefV1,
]:
    """Return the frozen V1 source-ref document and parsed DTO from a candidate."""

    frozen_documents = {
        item.get("source_ref"): item
        for item in candidate.source_ref_documents
        if isinstance(item, dict) and isinstance(item.get("source_ref"), str)
    }
    frozen_document = frozen_documents.get(source_ref)
    if frozen_document is None:
        raise MarketResearchScopeError("SOURCE_FETCH_REF_NOT_FROZEN_ON_CANDIDATE")
    source_ref_type = (
        LiveAccountDiscoverySourceRefV1
        if candidate.page_receipt.search_attempt.operation_kind
        == SearchOperationKind.ACCOUNT_DISCOVERY
        else LiveSearchSourceRefV1
    )
    try:
        parsed = source_ref_type.model_validate_json(
            json.dumps(
                frozen_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("FROZEN_SOURCE_REF_INVALID") from error
    return frozen_document, parsed


@transaction.atomic
def _reserve_production_source_fetch_attempt(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    fetch_provider_binding_id: UUID | str,
    source_fetch_intent_ref: str,
    attempt_ordinal: int,
    source_ref: str,
    source_locator_capability_ref: str,
    source_locator_capability_hash: str,
) -> SourceFetchAttempt:
    """Reserve one exact-operation source-fetch attempt against an admitted binding.

    Mirror of ``_reserve_production_search_attempt`` under the live-source-fetch
    contract: the same admission/preflight/association lock order is applied,
    but the attempt freezes the fetch binding lineage (which may differ from the
    discovery run source) and does not consume search request quota.
    """

    organization_id = _set_live_shadow_organization_context(organization_id)
    now = _database_now()
    preliminary_candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    preliminary_binding = _get_scoped(
        SearchProviderBinding,
        organization_id=organization_id,
        object_id=fetch_provider_binding_id,
    )
    if not preliminary_binding.supports_fetch:
        raise MarketResearchConflict("SOURCE_PROVIDER_FETCH_NOT_SUPPORTED")
    preliminary_run = _get_scoped(
        SearchRun,
        organization_id=organization_id,
        object_id=search_run_id,
    )
    if preliminary_candidate.search_run_id != preliminary_run.id:
        raise MarketResearchScopeError("SOURCE_FETCH_CANDIDATE_OUTSIDE_SEARCH_RUN")
    operation_key = canonical_source_fetch_operation_key(
        search_run_id=preliminary_run.id,
        source_fetch_intent_ref=source_fetch_intent_ref,
        attempt_ordinal=attempt_ordinal,
    )
    existing = SourceFetchAttempt.objects.filter(
        organization_id=organization_id,
        operation_key=operation_key,
    ).first()
    if existing is not None:
        if (
            existing.search_run_id != preliminary_run.id
            or existing.candidate_observation_id != preliminary_candidate.id
            or existing.fetch_provider_binding_id != preliminary_binding.id
            or existing.source_fetch_intent_ref != source_fetch_intent_ref
            or existing.attempt_ordinal != attempt_ordinal
            or existing.source_ref != source_ref
            or existing.source_locator_capability_ref != source_locator_capability_ref
            or existing.source_locator_capability_hash != source_locator_capability_hash
        ):
            raise MarketResearchConflict("SOURCE_FETCH_OPERATION_KEY_CONFLICT")
        return existing
    admission = _active_production_fetch_admission(
        organization_id=organization_id,
        provider_binding_id=preliminary_binding.id,
        checked_at=now,
    )
    _lock_production_search_associations(
        organization_id=organization_id,
        search_run_id=preliminary_run.id,
        provider_admission_id=admission.id,
    )
    run = SearchRun.objects.select_for_update(of=("self",)).get(id=preliminary_run.id)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    candidate = SearchCandidateObservation.objects.get(id=preliminary_candidate.id)
    binding = SearchProviderBinding.objects.get(id=preliminary_binding.id)
    now = _database_now()
    active_admission = _active_production_fetch_admission(
        organization_id=organization_id,
        provider_binding_id=binding.id,
        checked_at=now,
    )
    if active_admission.id != admission.id:
        raise MarketResearchConflict("SOURCE_FETCH_PRODUCTION_ADMISSION_DRIFTED")
    admission = SearchProviderAdmission.objects.get(id=active_admission.id)
    _assert_live_shadow_preflight(study, checked_at=now)
    if (
        run.status not in {SearchRunStatus.RUNNING, SearchRunStatus.COMPLETED}
        or run.provider_binding_id != study.search_provider_binding_id
        or not binding.supports_fetch
        or admission.provider_binding_id != binding.id
        or admission.operation_scope != "PUBLIC_READ"
        or admission.max_source_fetches < 1
        or admission.binding_fingerprint != search_provider_binding_fingerprint(binding)
        or not admission.issued_at <= now < admission.expires_at
    ):
        raise MarketResearchConflict("SOURCE_FETCH_PRODUCTION_ADMISSION_DRIFTED")
    source_fetch_count = (
        SourceFetchAttempt.objects.filter(
            organization_id=organization_id,
            search_run=run,
            provider_admission=admission,
        )
        .exclude(status=SearchAttemptStatus.CANCELLED)
        .count()
    )
    if source_fetch_count >= admission.max_source_fetches:
        raise MarketResearchConflict("SOURCE_FETCH_ADMISSION_CAPACITY_EXHAUSTED")
    frozen_document, frozen_ref = _frozen_source_ref_document(
        candidate,
        source_ref=source_ref,
    )
    if (
        frozen_ref.source_id != binding.source_id
        or frozen_ref.authorization_basis.value != binding.authorization_basis
        or frozen_ref.access_method.value != binding.access_method
        or frozen_ref.terms_content_hash != binding.source_policy_document.get("terms_content_hash")
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_REF_BINDING_MISMATCH")
    source_document_hash = canonical_sha256(
        {
            "document_id": frozen_ref.document_id,
            "source_id": frozen_ref.source_id,
            "source_policy_hash": binding.source_policy_hash,
            "source_ref": frozen_ref.source_ref,
            "source_uri": frozen_ref.source_uri,
        }
    )
    if SourceFetchAttempt.objects.filter(
        organization_id=organization_id,
        search_run=run,
        source_fetch_intent_ref=source_fetch_intent_ref,
        status=SearchAttemptStatus.SUCCEEDED,
    ).exists():
        raise MarketResearchConflict("SOURCE_FETCH_INTENT_ALREADY_SUCCEEDED")
    if SourceFetchAttempt.objects.filter(
        organization_id=organization_id,
        search_run=run,
        source_fetch_intent_ref=source_fetch_intent_ref,
        attempt_ordinal=attempt_ordinal,
    ).exists():
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_ALREADY_ACTIVE")
    reserved_cost = admission.max_cost_micros_per_request
    if (
        study.reserved_cost_micros + study.charged_cost_micros + reserved_cost
        > study.budget_limit_micros
    ):
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_BUDGET_EXHAUSTED")
    reservation_expires_at = min(
        now + timedelta(seconds=admission.reservation_ttl_seconds),
        admission.expires_at,
        study.expires_at,
    )
    if reservation_expires_at - now < _LIVE_SHADOW_MIN_DISPATCH_ISSUANCE_HEADROOM:
        raise MarketResearchConflict("SOURCE_FETCH_RESERVATION_WINDOW_UNAVAILABLE")
    study.reserved_cost_micros += reserved_cost
    study.full_clean()
    study.save(update_fields=["reserved_cost_micros", "updated_at"])

    attempt = SourceFetchAttempt(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        search_run=run,
        candidate_observation=candidate,
        fetch_provider_binding=binding,
        provider_admission=admission,
        source_fetch_intent_ref=source_fetch_intent_ref,
        source_ref=source_ref,
        source_document_hash=source_document_hash,
        source_locator_capability_ref=source_locator_capability_ref,
        source_locator_capability_hash=source_locator_capability_hash,
        operation_key=operation_key,
        attempt_ordinal=attempt_ordinal,
        reserved_cost_micros=reserved_cost,
        reserved_at=now,
        reservation_expires_at=reservation_expires_at,
        status=SearchAttemptStatus.RESERVED,
        customer_side_effects=False,
    )
    reservation_document = {
        "attempt_ordinal": attempt.attempt_ordinal,
        "fetch_provider_binding_id": str(attempt.fetch_provider_binding_id),
        "provider_admission_id": str(attempt.provider_admission_id),
        "request_nonce": None,
        "reservation_key": attempt.operation_key,
        "reserved_at": attempt.reserved_at.isoformat(),
        "reserved_cost_micros": attempt.reserved_cost_micros,
        "search_run_id": str(attempt.search_run_id),
        "source_document_hash": attempt.source_document_hash,
        "source_fetch_intent_ref": attempt.source_fetch_intent_ref,
        "source_locator_capability_hash": attempt.source_locator_capability_hash,
        "source_locator_capability_ref": attempt.source_locator_capability_ref,
        "source_ref": attempt.source_ref,
    }
    request_nonce = provider_canonical_sha256(
        {
            "operation_key": operation_key,
            "reservation_projection_hash": canonical_sha256(reservation_document),
            "source_fetch_attempt_ref": str(attempt.id),
        }
    )
    reservation_document["request_nonce"] = request_nonce
    attempt.request_nonce = request_nonce
    attempt.reservation_document = reservation_document
    attempt.reservation_hash = canonical_sha256(reservation_document)
    execution_request = SourceFetchRequestV1(
        request_id=f"source-fetch-request:{attempt.id}",
        fetch_attempt_ref=str(attempt.id),
        provider_binding_ref=str(binding.id),
        discovery_source_id=run.source_id,
        origin_source_id=binding.source_id,
        source_ref=source_ref,
        source_ref_document_hash=canonical_sha256(frozen_document),
        source_uri=frozen_ref.source_uri,
    )
    attempt.execution_request_document = execution_request.model_dump(mode="json")
    attempt.execution_request_hash = canonical_sha256(attempt.execution_request_document)
    _clean_save(attempt)
    return attempt


@transaction.atomic
def begin_source_fetch_attempt_network(
    *,
    organization_id: UUID | str,
    source_fetch_attempt_id: UUID | str,
    network_started_at: datetime,
) -> SourceFetchAttempt:
    organization_id = _set_live_shadow_organization_context(organization_id)
    scoped = _get_scoped(
        SourceFetchAttempt,
        organization_id=organization_id,
        object_id=source_fetch_attempt_id,
    )
    attempt = (
        SourceFetchAttempt.objects.select_for_update(of=("self",))
        .select_related("search_run")
        .get(id=scoped.id)
    )
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    if network_started_at.tzinfo is None:
        raise MarketResearchConflict("SOURCE_FETCH_NETWORK_START_MUST_BE_AWARE")
    network_started_at = network_started_at.astimezone(UTC)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    _assert_live_shadow_preflight(study, checked_at=network_started_at)
    if run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SEARCH_RUN_NOT_RUNNING")
    if attempt.status == SearchAttemptStatus.RUNNING:
        if attempt.network_started_at == network_started_at:
            return attempt
        raise MarketResearchConflict("SOURCE_FETCH_NETWORK_START_REPLAY_CONFLICT")
    if attempt.status != SearchAttemptStatus.RESERVED:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_RESERVED")
    if (
        attempt.reservation_expires_at is not None
        and network_started_at >= attempt.reservation_expires_at
    ):
        raise MarketResearchConflict("SOURCE_FETCH_RESERVATION_EXPIRED")
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.network_started_at = network_started_at
    attempt.full_clean()
    attempt.save(update_fields=["status", "network_started_at", "updated_at"])
    return attempt


@transaction.atomic
def load_frozen_source_fetch_execution_request(
    *,
    organization_id: UUID | str,
    source_fetch_attempt_id: UUID | str,
) -> SourceFetchRequestV1:
    """Return the only source-fetch payload visible to the network role."""

    organization_id = _set_live_shadow_organization_context(organization_id)
    try:
        attempt = SourceFetchAttempt.objects.only(
            "id",
            "organization_id",
            "execution_mode",
            "simulation",
            "status",
            "network_started_at",
            "execution_request_document",
            "execution_request_hash",
            "request_nonce",
        ).get(
            id=source_fetch_attempt_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SourceFetchAttempt.DoesNotExist as error:
        raise MarketResearchScopeError(
            "SourceFetchAttempt is outside LIVE organization scope"
        ) from error
    if attempt.status != SearchAttemptStatus.RUNNING or attempt.network_started_at is None:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_RUNNING")
    try:
        request = SourceFetchRequestV1.model_validate_json(
            json.dumps(
                attempt.execution_request_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_EXECUTION_REQUEST_INVALID") from error
    if canonical_sha256(
        attempt.execution_request_document
    ) != attempt.execution_request_hash or request.fetch_attempt_ref != str(attempt.id):
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_EXECUTION_REQUEST_LINEAGE_MISMATCH")
    return request


def _settle_source_fetch_capacity(
    *,
    attempt: SourceFetchAttempt,
    charged_cost_micros: int,
    network_consumed: bool,
) -> None:
    study = LiveShadowStudy.objects.select_for_update().get(id=attempt.search_run.study_id)
    if study.reserved_cost_micros < attempt.reserved_cost_micros:
        raise MarketResearchConflict("SOURCE_FETCH_QUOTA_LEDGER_INCONSISTENT")
    study.reserved_cost_micros -= attempt.reserved_cost_micros
    if network_consumed:
        study.charged_cost_micros += charged_cost_micros
    study.full_clean()
    study.save(update_fields=["reserved_cost_micros", "charged_cost_micros", "updated_at"])


def _locked_source_fetch_attempt(
    *,
    organization_id: UUID,
    operation_key: str,
) -> tuple[
    SourceFetchAttempt,
    SearchProviderAdmission,
    SearchRun,
    LiveShadowStudy,
    SearchProviderBinding,
]:
    try:
        preliminary = SourceFetchAttempt.objects.get(
            organization_id=organization_id,
            operation_key=operation_key,
        )
    except SourceFetchAttempt.DoesNotExist as error:
        raise MarketResearchScopeError(
            "SourceFetchAttempt is outside LIVE organization scope"
        ) from error
    if preliminary.provider_admission_id is None:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_PRODUCTION_SHAPE")
    _lock_production_search_associations(
        organization_id=organization_id,
        search_run_id=preliminary.search_run_id,
        provider_admission_id=preliminary.provider_admission_id,
    )
    admission = SearchProviderAdmission.objects.get(id=preliminary.provider_admission_id)
    run = SearchRun.objects.select_for_update(of=("self",)).get(id=preliminary.search_run_id)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    binding = SearchProviderBinding.objects.get(id=preliminary.fetch_provider_binding_id)
    attempt = SourceFetchAttempt.objects.select_for_update(of=("self",)).get(id=preliminary.id)
    attempt.search_run = run
    attempt.provider_admission = admission
    attempt.fetch_provider_binding = binding
    return attempt, admission, run, study, binding


@transaction.atomic
def fail_production_source_fetch_attempt(
    *,
    organization_id: UUID | str,
    operation_key: str,
    status: str,
    error_code: str,
) -> SourceFetchAttempt:
    if status not in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
    }:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_FAILURE_STATUS_INVALID")
    error_code = _validated_reason_code(
        error_code,
        error_code="SOURCE_FETCH_ATTEMPT_FAILURE_CODE_INVALID",
    )
    organization_id = _set_live_shadow_organization_context(organization_id)
    attempt, _admission, _run, study, _binding = _locked_source_fetch_attempt(
        organization_id=organization_id,
        operation_key=operation_key,
    )
    if attempt.status == status and attempt.error_code == error_code:
        return attempt
    if attempt.status != SearchAttemptStatus.RUNNING:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_RUNNING")
    if study.reserved_cost_micros < attempt.reserved_cost_micros:
        raise MarketResearchConflict("SOURCE_FETCH_QUOTA_LEDGER_INCONSISTENT")
    now = _database_now()
    charge = attempt.reserved_cost_micros
    _settle_source_fetch_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=True,
    )
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = now
    attempt.charged_cost_micros = charge
    if attempt.operation_key:
        attempt.ledger_completed_at = now
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "error_code",
            "completed_at",
            "ledger_completed_at",
            "charged_cost_micros",
            "updated_at",
        ]
    )
    return attempt


@transaction.atomic
def commit_source_fetch_receipt(
    *,
    organization_id: UUID | str,
    source_fetch_attempt_id: UUID | str,
    staged_result: Mapping[str, Any],
    transfer_store: Any,
    receipt_verifier: LiveSourceFetchProviderV1,
    actual_cost_micros: int | None = None,
) -> SourceEvidenceSnapshot:
    """Persist one fetch-verified origin snapshot from a signed staged result.

    The network role stages the plaintext ``SourceFetchSnapshotV1`` document
    into the shared immutable transfer store; the ledger commit re-reads that
    blob (size + hash verified), re-verifies the provider receipt, and sinks
    the frozen snapshot as a fetch-verified ``SourceEvidenceSnapshot``.
    """

    scoped = _get_scoped(
        SourceFetchAttempt,
        organization_id=organization_id,
        object_id=source_fetch_attempt_id,
    )
    attempt = SourceFetchAttempt.objects.select_for_update(of=("self",)).get(id=scoped.id)
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("study__mandate", "study__runtime_binding", "provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    binding = SearchProviderBinding.objects.get(id=attempt.fetch_provider_binding_id)
    attempt.fetch_provider_binding = binding
    admission = SearchProviderAdmission.objects.get(id=attempt.provider_admission_id)
    attempt.provider_admission = admission
    if not isinstance(staged_result, Mapping):
        raise MarketResearchConflict("SOURCE_FETCH_STAGED_RESULT_INVALID")
    staged_result_ref = staged_result.get("staged_result_ref")
    staged_result_hash = staged_result.get("staged_result_hash")
    provider_receipt_payload_hash = staged_result.get("provider_receipt_payload_hash")
    byte_size = staged_result.get("byte_size")
    if (
        not isinstance(staged_result_ref, str)
        or not staged_result_ref
        or not isinstance(staged_result_hash, str)
        or not staged_result_hash
        or not isinstance(provider_receipt_payload_hash, str)
        or not provider_receipt_payload_hash
        or not isinstance(byte_size, int)
        or isinstance(byte_size, bool)
        or byte_size < 1
    ):
        raise MarketResearchConflict("SOURCE_FETCH_STAGED_RESULT_INVALID")
    if attempt.status != SearchAttemptStatus.RUNNING or run.status != SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_RUNNING")
    if attempt.network_started_at is None:
        raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_RUNNING")
    transfer_store_read = getattr(transfer_store, "read_verified_blob", None)
    if not callable(transfer_store_read):
        raise MarketResearchConflict("SOURCE_FETCH_TRANSFER_STORE_UNAVAILABLE")
    try:
        blob = transfer_store_read(
            object_ref=f"transfer-object:{hashlib.sha256(staged_result_ref.encode()).hexdigest()}",
            byte_size=byte_size,
            object_hash=staged_result_hash,
        )
    except Exception as error:
        raise MarketResearchConflict("SOURCE_FETCH_STAGED_BLOB_READ_FAILED") from error
    try:
        snapshot = SourceFetchSnapshotV1.model_validate_json(blob)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_SNAPSHOT_INVALID") from error
    if (
        snapshot.provider_binding_ref != str(binding.id)
        or snapshot.fetch_attempt_ref != str(attempt.id)
        or snapshot.source_ref != attempt.source_ref
        or snapshot.origin_source_id != binding.source_id
        or snapshot.discovery_source_id != run.source_id
        or snapshot.source_policy_hash != binding.source_policy_hash
        or snapshot.redaction_policy_version != binding.redaction_policy_version
        or snapshot.network_policy_hash != run.study.network_policy_hash
        or snapshot.terms_content_hash != binding.source_policy_document.get("terms_content_hash")
        or snapshot.provider_receipt_payload_hash != provider_receipt_payload_hash
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_SNAPSHOT_BINDING_MISMATCH")
    frozen_document, frozen_ref = _frozen_source_ref_document(
        attempt.candidate_observation,
        source_ref=attempt.source_ref,
    )
    if (
        snapshot.source_ref_document_hash != canonical_sha256(frozen_document)
        or snapshot.document_id != frozen_ref.document_id
        or snapshot.source_uri != frozen_ref.source_uri
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_SNAPSHOT_REF_MISMATCH")
    if attempt.network_started_at is not None and snapshot.captured_at < attempt.network_started_at:
        raise MarketResearchConflict("SOURCE_FETCH_RECEIPT_PREDATES_NETWORK")
    charge = attempt.reserved_cost_micros if actual_cost_micros is None else actual_cost_micros
    if (
        not isinstance(charge, int)
        or isinstance(charge, bool)
        or charge < 0
        or charge > attempt.reserved_cost_micros
    ):
        raise MarketResearchConflict("SOURCE_FETCH_ACTUAL_COST_INVALID")
    # admission/study 时序戳由 DB 时钟签发(见 _database_now),边界检查必须
    # 与签发方同源,否则 Docker 下 DB 时钟领先 app ~95ms 会恒触发
    # SOURCE_FETCH_ADMISSION_EXPIRED。
    boundary_checked_at = _database_now()
    study = run.study
    if (
        boundary_checked_at < study.admitted_at
        or boundary_checked_at >= study.expires_at
        or study.mandate.status != "ACTIVE"
        or study.runtime_binding.desired_state != "RUNNING"
        # DEGRADED is a RUNNING-desired transient (one bounded child failed);
        # canonical replay of already-completed research must still commit.
        or study.runtime_binding.observed_state not in {"RUNNING", "DEGRADED"}
        or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
        or study.runtime_binding.generation != study.runtime_generation
    ):
        raise MarketResearchConflict("LIVE_SHADOW_RUNTIME_FENCE_CHANGED")
    if (
        boundary_checked_at < admission.issued_at
        or boundary_checked_at >= admission.expires_at
        or (binding.expires_at is not None and boundary_checked_at >= binding.expires_at)
        or (
            binding.source_policy_expires_at is not None
            and boundary_checked_at >= binding.source_policy_expires_at
        )
    ):
        raise MarketResearchConflict("SOURCE_FETCH_ADMISSION_EXPIRED")
    try:
        verifier_config = SourceFetchProviderConfigV1.model_validate(
            receipt_verifier.capabilities().model_dump(mode="python")
        )
    except (AttributeError, PydanticValidationError, TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_RECEIPT_VERIFIER_INVALID") from error
    if (
        verifier_config.provider_id != binding.provider_id
        or verifier_config.provider_version != binding.provider_version
        or verifier_config.config_hash != snapshot.provider_config_hash
        or verifier_config.receipt_key_id != snapshot.receipt_key_id
        or verifier_config.receipt_key_version != snapshot.receipt_key_version
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_SNAPSHOT_BINDING_MISMATCH")
    try:
        receipt_verified = receipt_verifier.verify_receipt(snapshot)
    except Exception as error:
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_RECEIPT_VERIFICATION_FAILED") from error
    if receipt_verified is not True:
        raise MarketResearchConflict("LIVE_SOURCE_FETCH_RECEIPT_VERIFICATION_FAILED")
    provider_receipt_verified_at = _database_now()
    if provider_receipt_verified_at < snapshot.captured_at:
        raise MarketResearchConflict("SOURCE_FETCH_RECEIPT_VERIFICATION_PREDATES_CAPTURE")
    _settle_source_fetch_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=True,
    )
    # The successful attempt and its verified snapshot form a mutual lineage
    # gate (attempt.clean requires the snapshot id, snapshot.clean requires a
    # SUCCEEDED attempt), so the attempt lands first without full_clean and the
    # full validation runs once the snapshot row exists, inside one transaction.
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.charged_cost_micros = charge
    attempt.completed_at = snapshot.captured_at
    attempt.staged_result_ref = staged_result_ref
    attempt.staged_result_hash = staged_result_hash
    attempt.provider_receipt_payload_hash = provider_receipt_payload_hash
    if attempt.operation_key:
        attempt.ledger_completed_at = _database_now()
    attempt.save(
        update_fields=[
            "status",
            "charged_cost_micros",
            "completed_at",
            "ledger_completed_at",
            "staged_result_ref",
            "staged_result_hash",
            "provider_receipt_payload_hash",
            "updated_at",
        ]
    )
    fetched_evidence_level = FETCHED_EVIDENCE_LEVEL_BY_SNAPSHOT_LEVEL.get(snapshot.evidence_level)
    if fetched_evidence_level is None or (
        fetched_evidence_level.value
        not in binding.source_policy_document.get("allowed_evidence_levels", [])
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_EVIDENCE_LEVEL_NOT_ALLOWED")
    # 数据库 lineage trigger(0005)要求 source_document 完整复刻 fetched
    # 文档属性;attempt.source_document_hash 保持 intent 的 5 字段 digest,
    # evidence 自身的 source_document_hash 覆盖完整 10 字段内容。
    source_document = {
        "document_id": snapshot.document_id,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_ref": attempt.source_ref,
        "source_uri": snapshot.source_uri,
        "evidence_level": fetched_evidence_level.value,
        "source_content_hash": snapshot.snapshot_hash,
        "sanitized_content_hash": snapshot.sanitized_text_hash,
        "persisted_personal_data": False,
        "redaction_policy_version": binding.redaction_policy_version,
    }
    existing = SourceEvidenceSnapshot.objects.filter(
        organization_id=organization_id,
        candidate_observation=attempt.candidate_observation,
        source_ref=attempt.source_ref,
    ).first()
    if existing is not None:
        if (
            attempt.status == SearchAttemptStatus.SUCCEEDED
            and attempt.staged_result_ref == staged_result_ref
            and existing.fetch_receipt_verified
            and existing.source_document == source_document
            and existing.source_content_hash == snapshot.snapshot_hash
        ):
            return existing
        raise MarketResearchConflict("SOURCE_EVIDENCE_SNAPSHOT_CONFLICT")
    snapshot_document = {
        "access_method": binding.access_method,
        "authorization_basis": binding.authorization_basis,
        "captured_at": snapshot.captured_at.isoformat(),
        "document_id": snapshot.document_id,
        "expires_at": None,
        "fetch_receipt_verified": True,
        "media_type": snapshot.media_type,
        "personal_data_present": False,
        "published_at": None,
        "removed_contact_count": snapshot.removed_personal_data_count,
        "sanitized_content_hash": snapshot.sanitized_text_hash,
        "source_content_hash": snapshot.snapshot_hash,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_policy_version": binding.source_policy_version,
        "source_ref": attempt.source_ref,
        "source_ref_document_hash": canonical_sha256(frozen_document),
        "source_uri": snapshot.source_uri,
        "evidence_level": fetched_evidence_level.value,
        "source_document_hash": canonical_sha256(source_document),
    }
    evidence = _clean_save(
        SourceEvidenceSnapshot(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=attempt.correlation_id,
            candidate_observation=attempt.candidate_observation,
            source_fetch_attempt=attempt,
            receipt_lineage_kind=EvidenceReceiptLineageKind.SOURCE_FETCH,
            source_ref=attempt.source_ref,
            source_ref_document_hash=canonical_sha256(frozen_document),
            source_id=binding.source_id,
            document_id=snapshot.document_id,
            source_uri=snapshot.source_uri,
            source_policy_version=binding.source_policy_version,
            source_policy_hash=binding.source_policy_hash,
            authorization_basis=EvidenceAuthorizationBasis(binding.authorization_basis),
            access_method=SourceAccessMethod(binding.access_method),
            captured_at=snapshot.captured_at,
            media_type=snapshot.media_type,
            evidence_level=fetched_evidence_level,
            source_content_hash=snapshot.snapshot_hash,
            sanitized_content=snapshot.sanitized_text,
            sanitized_content_hash=snapshot.sanitized_text_hash,
            snapshot_hash=canonical_sha256(snapshot_document),
            snapshot_document=snapshot_document,
            source_document=source_document,
            source_document_hash=canonical_sha256(source_document),
            personal_data_present=False,
            fetch_receipt_verified=True,
            removed_contact_count=snapshot.removed_personal_data_count,
        )
    )
    attempt.full_clean()
    attempt.save()
    return evidence


@transaction.atomic
def record_source_evidence_snapshot(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    source_document: LiveSourceDocumentV1 | Mapping[str, Any],
) -> SourceEvidenceSnapshot:
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    run = candidate.search_run
    binding = run.provider_binding
    if not binding.supports_fetch:
        raise MarketResearchConflict("SOURCE_PROVIDER_FETCH_NOT_SUPPORTED")
    try:
        document = LiveSourceDocumentV1.model_validate_json(
            source_document.model_dump_json()
            if isinstance(source_document, LiveSourceDocumentV1)
            else json.dumps(dict(source_document))
        )
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("INVALID_LIVE_SOURCE_DOCUMENT") from error
    frozen_ref_documents = {
        item.get("source_ref"): item
        for item in candidate.source_ref_documents
        if isinstance(item, dict) and isinstance(item.get("source_ref"), str)
    }
    frozen_ref_document = frozen_ref_documents.get(document.source_ref)
    if frozen_ref_document is None:
        raise MarketResearchScopeError("SOURCE_DOCUMENT_REF_NOT_FROZEN_ON_CANDIDATE")
    try:
        frozen_ref = LiveSearchSourceRefV1.model_validate_json(json.dumps(frozen_ref_document))
    except ValueError as error:
        raise MarketResearchConflict("FROZEN_SOURCE_REF_INVALID") from error
    if (
        document.source_id != candidate.source_id
        or document.source_id != run.source_id
        or document.source_id != frozen_ref.source_id
        or document.document_id != frozen_ref.document_id
        or document.source_uri != frozen_ref.source_uri
        or document.authorization_basis is not frozen_ref.authorization_basis
        or document.access_method is not frozen_ref.access_method
        or document.terms_content_hash != frozen_ref.terms_content_hash
        or document.published_at != frozen_ref.published_at
        or document.expires_at != frozen_ref.expires_at
        or document.authorization_basis.value != run.authorization_basis
        or document.access_method.value != run.access_method
        or document.terms_content_hash != binding.source_policy_document.get("terms_content_hash")
        or document.redaction_policy_version != binding.redaction_policy_version
        or document.evidence_level.value
        not in binding.source_policy_document.get("allowed_evidence_levels", [])
        or document.persisted_personal_data
    ):
        raise MarketResearchScopeError("SOURCE_DOCUMENT_FROZEN_LINEAGE_MISMATCH")
    _reject_direct_contact_data(document.sanitized_content)
    source_ref_document_hash = canonical_sha256(frozen_ref_document)
    source_document_json = document.model_dump(mode="json", by_alias=True)
    source_document_hash = canonical_sha256(source_document_json)
    snapshot_document = {
        "access_method": document.access_method.value,
        "authorization_basis": document.authorization_basis.value,
        "captured_at": document.captured_at.isoformat(),
        "document_id": document.document_id,
        "expires_at": document.expires_at.isoformat() if document.expires_at else None,
        "fetch_receipt_verified": False,
        "media_type": document.media_type,
        "personal_data_present": False,
        "published_at": document.published_at.isoformat(),
        "removed_contact_count": document.removed_contact_count,
        "sanitized_content_hash": document.sanitized_content_hash,
        "source_content_hash": document.source_content_hash,
        "source_id": document.source_id,
        "source_policy_hash": run.source_policy_hash,
        "source_policy_version": run.source_policy_version,
        "source_ref": document.source_ref,
        "source_ref_document_hash": source_ref_document_hash,
        "source_uri": document.source_uri,
        "evidence_level": document.evidence_level.value,
        "source_document_hash": source_document_hash,
    }
    snapshot_hash = canonical_sha256(snapshot_document)
    existing = SourceEvidenceSnapshot.objects.filter(
        organization_id=organization_id,
        candidate_observation=candidate,
        source_ref=document.source_ref,
    ).first()
    if existing is not None:
        if existing.snapshot_hash == snapshot_hash:
            return existing
        raise MarketResearchConflict("SOURCE_EVIDENCE_SNAPSHOT_CONFLICT")
    return _clean_save(
        SourceEvidenceSnapshot(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=candidate.correlation_id,
            candidate_observation=candidate,
            source_ref=document.source_ref,
            source_ref_document_hash=source_ref_document_hash,
            source_id=document.source_id,
            document_id=document.document_id,
            source_uri=document.source_uri,
            source_policy_version=run.source_policy_version,
            source_policy_hash=run.source_policy_hash,
            authorization_basis=document.authorization_basis,
            access_method=document.access_method,
            published_at=document.published_at,
            expires_at=document.expires_at,
            captured_at=document.captured_at,
            media_type=document.media_type,
            evidence_level=document.evidence_level,
            source_content_hash=document.source_content_hash,
            sanitized_content=document.sanitized_content,
            sanitized_content_hash=document.sanitized_content_hash,
            snapshot_hash=snapshot_hash,
            snapshot_document=snapshot_document,
            source_document=source_document_json,
            source_document_hash=source_document_hash,
            personal_data_present=False,
            fetch_receipt_verified=False,
            removed_contact_count=document.removed_contact_count,
        )
    )


def _alias_specifications(
    *,
    legal_name: str,
    official_domain: str | None,
    aliases: Sequence[tuple[str, str]],
) -> tuple[tuple[str, str, str], ...]:
    values = [(LegalEntityAliasType.LEGAL_NAME, legal_name, _normalize_text(legal_name))]
    if official_domain:
        values.append((LegalEntityAliasType.OFFICIAL_DOMAIN, official_domain, official_domain))
    for alias_type, alias_value in aliases:
        normalized = (
            _normalize_domain(alias_value)
            if alias_type == LegalEntityAliasType.OFFICIAL_DOMAIN
            else _normalize_text(alias_value)
        )
        if not normalized:
            raise MarketResearchConflict("EMPTY_LEGAL_ENTITY_ALIAS")
        values.append((alias_type, alias_value.strip(), normalized))
    return tuple(dict.fromkeys(values))


@transaction.atomic
def resolve_legal_entity(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    verification_evidence_id: UUID | str,
    legal_name: str,
    jurisdiction: str,
    registration_identifier: str | None,
    official_domain: str | None,
    operating_status: str,
    verified_at: datetime,
    aliases: Sequence[tuple[str, str]] = (),
) -> LegalEntityIdentity:
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    evidence = _get_scoped(
        SourceEvidenceSnapshot,
        organization_id=organization_id,
        object_id=verification_evidence_id,
    )
    if evidence.candidate_observation_id != candidate.id:
        raise MarketResearchScopeError("IDENTITY_EVIDENCE_CANDIDATE_MISMATCH")
    jurisdiction = jurisdiction.strip().upper()
    registration_identifier = _normalize_registration_identifier(registration_identifier)
    official_domain = _normalize_domain(official_domain)
    legal_name = legal_name.strip()
    _reject_direct_contact_data(
        legal_name,
        *(alias_value for _, alias_value in aliases),
    )
    if not legal_name or not jurisdiction or not (registration_identifier or official_domain):
        raise MarketResearchConflict("INCOMPLETE_LEGAL_ENTITY_IDENTITY")
    alias_specs = _alias_specifications(
        legal_name=legal_name,
        official_domain=official_domain,
        aliases=aliases,
    )
    matches = list(
        find_legal_entities_by_stable_keys(
            organization_id=organization_id,
            jurisdiction=jurisdiction,
            registration_identifier=registration_identifier,
            official_domain=official_domain,
            normalized_aliases=(item[2] for item in alias_specs),
        ).select_for_update(of=("self",))
    )
    if len(matches) > 1:
        raise MarketResearchConflict("LEGAL_ENTITY_DEDUPE_KEY_CONFLICT")
    if matches:
        entity = matches[0]
        if (
            registration_identifier
            and entity.registration_identifier
            and entity.registration_identifier != registration_identifier
        ):
            raise MarketResearchConflict("REGISTRATION_IDENTIFIER_CONFLICT")
        if official_domain and entity.official_domain and entity.official_domain != official_domain:
            raise MarketResearchConflict("OFFICIAL_DOMAIN_CONFLICT")
        if registration_identifier and not entity.registration_identifier:
            raise MarketResearchConflict("IDENTITY_ENRICHMENT_REQUIRES_NEW_VERSION")
        if official_domain and not entity.official_domain:
            raise MarketResearchConflict("IDENTITY_ENRICHMENT_REQUIRES_NEW_VERSION")
    else:
        normalized_legal_name = _normalize_text(legal_name)
        identity_document = {
            "jurisdiction": jurisdiction,
            "legal_name": legal_name,
            "normalized_legal_name": normalized_legal_name,
            "official_domain": official_domain,
            "operating_status": operating_status,
            "registration_identifier": registration_identifier,
            "verification_evidence_id": str(evidence.id),
            "verified_at": verified_at.isoformat(),
        }
        entity = _clean_save(
            LegalEntityIdentity(
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=candidate.correlation_id,
                legal_name=legal_name,
                normalized_legal_name=normalized_legal_name,
                jurisdiction=jurisdiction,
                registration_identifier=registration_identifier,
                official_domain=official_domain,
                operating_status=operating_status,
                verification_evidence=evidence,
                verified_at=verified_at,
                identity_hash=canonical_sha256(identity_document),
            )
        )
    for alias_type, alias_value, normalized_alias in alias_specs:
        alias_document = {
            "alias_type": alias_type,
            "alias_value": alias_value,
            "jurisdiction": jurisdiction,
            "legal_entity_id": str(entity.id),
            "normalized_alias": normalized_alias,
            "source_evidence_id": str(evidence.id),
        }
        existing_alias = LegalEntityAlias.objects.filter(
            organization_id=organization_id,
            jurisdiction=jurisdiction,
            alias_type=alias_type,
            normalized_alias=normalized_alias,
        ).first()
        if existing_alias is not None:
            if existing_alias.legal_entity_id != entity.id:
                raise MarketResearchConflict("LEGAL_ENTITY_ALIAS_CONFLICT")
            continue
        _clean_save(
            LegalEntityAlias(
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=candidate.correlation_id,
                legal_entity=entity,
                jurisdiction=jurisdiction,
                alias_type=alias_type,
                alias_value=alias_value,
                normalized_alias=normalized_alias,
                source_evidence=evidence,
                alias_hash=canonical_sha256(alias_document),
            )
        )
    if candidate.resolved_identity_id is None:
        candidate.resolved_identity = entity
        candidate.full_clean()
        candidate.save(update_fields=["resolved_identity", "updated_at"])
    elif candidate.resolved_identity_id != entity.id:
        raise MarketResearchConflict("CANDIDATE_ALREADY_RESOLVED_TO_ANOTHER_ENTITY")
    return entity


@transaction.atomic
def record_buyer_signal(
    *,
    organization_id: UUID | str,
    legal_entity_id: UUID | str,
    candidate_observation_id: UUID | str,
    source_evidence_id: UUID | str,
    signal_type: str,
    signal_identifier: str,
    published_at: datetime | None,
    expires_at: datetime | None,
    captured_at: datetime,
    observation_document: dict[str, Any],
) -> BuyerSignalObservation:
    entity = _get_scoped(
        LegalEntityIdentity,
        organization_id=organization_id,
        object_id=legal_entity_id,
    )
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    evidence = _get_scoped(
        SourceEvidenceSnapshot,
        organization_id=organization_id,
        object_id=source_evidence_id,
    )
    if candidate.resolved_identity_id != entity.id:
        raise MarketResearchScopeError("BUYER_SIGNAL_IDENTITY_MISMATCH")
    if evidence.candidate_observation_id != candidate.id:
        raise MarketResearchScopeError("BUYER_SIGNAL_EVIDENCE_MISMATCH")
    if signal_type == BuyerSignalType.UNKNOWN:
        raise MarketResearchConflict("UNKNOWN_IS_NOT_A_QUALIFIED_BUYER_SIGNAL")
    _reject_direct_contact_data(str(observation_document))
    observation_hash = canonical_sha256(observation_document)
    existing = BuyerSignalObservation.objects.filter(
        organization_id=organization_id,
        legal_entity=entity,
        signal_type=signal_type,
        signal_identifier=signal_identifier,
    ).first()
    if existing is not None:
        if existing.observation_hash == observation_hash:
            return existing
        raise MarketResearchConflict("BUYER_SIGNAL_OBSERVATION_CONFLICT")
    return _clean_save(
        BuyerSignalObservation(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=candidate.correlation_id,
            legal_entity=entity,
            candidate_observation=candidate,
            source_evidence=evidence,
            signal_type=signal_type,
            signal_identifier=signal_identifier,
            published_at=published_at,
            expires_at=expires_at,
            captured_at=captured_at,
            observation_document=observation_document,
            observation_hash=observation_hash,
        )
    )


@dataclass(frozen=True, slots=True)
class _ValidatedSourceVerificationLineage:
    artifact: Any
    predicate_outcomes: dict[str, str]
    evidence_by_predicate: dict[str, tuple[UUID, ...]]
    related_evidence_by_predicate: dict[str, Any] = field(default_factory=dict)


def _uuid_from_typed_ref(*, value: str, prefix: str, error_code: str) -> UUID:
    expected_prefix = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(expected_prefix):
        raise MarketResearchQualificationError(error_code)
    try:
        return UUID(value.removeprefix(expected_prefix))
    except (TypeError, ValueError) as error:
        raise MarketResearchQualificationError(error_code) from error


def _validated_source_verification_artifact_lineage(
    *,
    organization_id: UUID | str,
    run: SearchRun,
    entity: LegalEntityIdentity,
    artifact_id: UUID | str,
    evaluated_at: datetime,
) -> _ValidatedSourceVerificationLineage:
    """Rebuild qualification inputs from one accepted SourceVerifier Artifact.

    This is the deterministic application boundary.  The Agent may propose
    predicate statuses, but every referenced attempt/snapshot/hash triple is
    re-read from PostgreSQL and checked against the exact LIVE candidate,
    SearchRun, WorkItem and runtime lineage before a proposal can become a
    qualification predicate.
    """

    from growth_runtime.journey_contracts import canonical_payload_hash
    from growth_runtime.source_verifier_contracts import (
        REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
        SOURCE_VERIFICATION,
        SourceVerificationArtifactV3,
        SourceVerifierProposalStatusV3,
    )
    from team_runtime.models import (
        AgentArtifact,
        AgentArtifactStatus,
        AgentRole,
        EpistemicClassification,
        TeamRunStatus,
        TeamWorkItem,
        TeamWorkItemStatus,
    )

    try:
        normalized_artifact_id = UUID(str(artifact_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_ARTIFACT_REFERENCE_INVALID"
        ) from error
    try:
        artifact = (
            AgentArtifact.objects.select_related(
                "work_item__team_run__runtime_binding",
                "work_item__team_run__mandate",
            )
            .select_for_update()
            .get(id=normalized_artifact_id, organization_id=organization_id)
        )
    except AgentArtifact.DoesNotExist as error:
        raise MarketResearchScopeError("SOURCE_VERIFICATION_ARTIFACT_NOT_FOUND") from error

    from growth_runtime.canonical_direct_review_source_verifier_contracts import (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    )

    if artifact.schema_version == CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1:
        from market_research.canonical_direct_review_source_verification import (
            CanonicalDirectReviewSourceVerificationError,
            validate_canonical_direct_review_source_verification_artifact_v1,
        )

        try:
            direct_review = validate_canonical_direct_review_source_verification_artifact_v1(
                organization_id=artifact.organization_id,
                run=run,
                entity=entity,
                artifact=artifact,
                evaluated_at=evaluated_at,
            )
        except CanonicalDirectReviewSourceVerificationError as error:
            raise MarketResearchQualificationError(error.reason_code) from error
        return _ValidatedSourceVerificationLineage(
            artifact=direct_review.artifact,
            predicate_outcomes=direct_review.predicate_outcomes,
            evidence_by_predicate=direct_review.evidence_by_predicate,
            related_evidence_by_predicate=(direct_review.related_evidence_by_predicate),
        )

    work_item = artifact.work_item
    team_run = work_item.team_run
    binding = team_run.runtime_binding
    if (
        artifact.execution_mode != ExecutionMode.LIVE
        or artifact.simulation
        or artifact.scenario_id is not None
        or artifact.correlation_id != run.correlation_id
        or artifact.team_run_id != team_run.id
        or artifact.producer_role != AgentRole.SOURCE_VERIFIER
        or artifact.artifact_type != SOURCE_VERIFICATION
        or artifact.schema_version != SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
        or work_item.organization_id != artifact.organization_id
        or work_item.execution_mode != ExecutionMode.LIVE
        or work_item.simulation
        or work_item.scenario_id is not None
        or work_item.correlation_id != run.correlation_id
        or work_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or work_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
        or work_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or work_item.status != TeamWorkItemStatus.SUCCEEDED
        or work_item.output_artifact_ids != [str(artifact.id)]
        or not isinstance(work_item.required_artifact_schema, dict)
        or work_item.required_artifact_schema.get("schema_version")
        != SOURCE_VERIFICATION_ARTIFACT_SCHEMA_V3
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
        or team_run.correlation_id != run.correlation_id
        or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or team_run.runtime_binding_id != run.runtime_binding_id
        or team_run.mandate_id != run.mandate_id
        or team_run.mandate_version != run.mandate_version
        or team_run.team_id != binding.team_id
        or binding.activation_epoch != run.runtime_activation_epoch
        or binding.generation != run.runtime_generation
    ):
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_ARTIFACT_RUNTIME_LINEAGE_INVALID"
        )

    try:
        payload = SourceVerificationArtifactV3.model_validate(artifact.structured_payload)
    except PydanticValidationError as error:
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_ARTIFACT_PAYLOAD_INVALID"
        ) from error
    if (
        payload.organization_id != str(organization_id)
        or payload.team_run_id != str(team_run.id)
        or payload.source_verifier_work_item_ref != f"team-work-item:{work_item.id}"
        or payload.candidate_observation_ref
        != f"search-candidate-observation:{work_item.subject_id}"
        or payload.search_run_ref != f"search-run:{run.id}"
        or work_item.subject_id
        != _uuid_from_typed_ref(
            value=payload.candidate_observation_ref,
            prefix="search-candidate-observation",
            error_code="SOURCE_VERIFICATION_CANDIDATE_REFERENCE_INVALID",
        )
        or artifact.content_hash != canonical_payload_hash(payload)
        or artifact.model_snapshot != work_item.model_snapshot
        or artifact.prompt_version != work_item.prompt_version
        or artifact.toolset_version != work_item.toolset_version
        or payload.model_bundle_version != work_item.model_snapshot
        or payload.prompt_bundle_version != work_item.prompt_version
        or artifact.reason_codes != list(payload.reason_codes)
        or artifact.evidence_refs != list(payload.evidence_snapshot_refs)
    ):
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_ARTIFACT_PAYLOAD_LINEAGE_INVALID"
        )
    candidate_id = _uuid_from_typed_ref(
        value=payload.candidate_observation_ref,
        prefix="search-candidate-observation",
        error_code="SOURCE_VERIFICATION_CANDIDATE_REFERENCE_INVALID",
    )
    if not run.candidate_observations.filter(id=candidate_id, resolved_identity=entity).exists():
        raise MarketResearchScopeError("SOURCE_VERIFICATION_CANDIDATE_SCOPE_MISMATCH")

    if not isinstance(work_item.input_refs, list) or any(
        not isinstance(value, str) for value in work_item.input_refs
    ):
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_WORK_ITEM_INPUT_INVALID")
    account_item_ids: list[UUID] = []
    for value in work_item.input_refs:
        if value.startswith("team-work-item:"):
            account_item_ids.append(
                _uuid_from_typed_ref(
                    value=value,
                    prefix="team-work-item",
                    error_code="SOURCE_VERIFICATION_DISCOVERY_WORK_ITEM_REFERENCE_INVALID",
                )
            )
    account_items = list(
        TeamWorkItem.objects.select_for_update().filter(
            id__in=account_item_ids,
            organization_id=organization_id,
            team_run=team_run,
            assigned_role=AgentRole.ACCOUNT_RESEARCHER,
            subject_id=candidate_id,
        )
    )
    if (
        len(account_item_ids) != len(set(account_item_ids))
        or len(account_items) != 1
        or account_items[0].id == work_item.id
        or account_items[0].execution_mode != ExecutionMode.LIVE
        or account_items[0].simulation
        or account_items[0].status != TeamWorkItemStatus.SUCCEEDED
    ):
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_DISCOVERY_WORK_ITEM_LINEAGE_INVALID"
        )
    account_work_item_ref = f"team-work-item:{account_items[0].id}"
    required_input_refs = {
        payload.candidate_observation_ref,
        payload.search_run_ref,
        payload.evidence_index_ref,
        account_work_item_ref,
    }
    required_source_refs = {
        *required_input_refs,
        payload.source_verifier_work_item_ref,
        *payload.source_fetch_attempt_refs,
    }
    if (
        not required_input_refs.issubset(set(work_item.input_refs))
        or not isinstance(artifact.source_refs, list)
        or any(not isinstance(value, str) for value in artifact.source_refs)
        or len(artifact.source_refs) != len(set(artifact.source_refs))
        or not required_source_refs.issubset(set(artifact.source_refs))
    ):
        raise MarketResearchQualificationError(
            "SOURCE_VERIFICATION_ARTIFACT_SOURCE_LINEAGE_INVALID"
        )

    attempt_ids = {
        _uuid_from_typed_ref(
            value=value,
            prefix="source-fetch-attempt",
            error_code="SOURCE_VERIFICATION_FETCH_ATTEMPT_REFERENCE_INVALID",
        )
        for value in payload.source_fetch_attempt_refs
    }
    evidence_ids = {
        _uuid_from_typed_ref(
            value=value,
            prefix="source-evidence-snapshot",
            error_code="SOURCE_VERIFICATION_EVIDENCE_REFERENCE_INVALID",
        )
        for value in payload.evidence_snapshot_refs
    }
    attempts = {
        item.id: item
        for item in SourceFetchAttempt.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            id__in=attempt_ids,
        )
    }
    evidence_records = {
        item.id: item
        for item in SourceEvidenceSnapshot.objects.select_related(
            "candidate_observation",
            "source_fetch_attempt",
        ).filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            id__in=evidence_ids,
        )
    }
    if set(attempts) != attempt_ids or set(evidence_records) != evidence_ids:
        raise MarketResearchScopeError("SOURCE_VERIFICATION_EVIDENCE_SCOPE_MISMATCH")

    proposal_status_outcome = {
        SourceVerifierProposalStatusV3.SUPPORTED: PredicateOutcome.PASS,
        SourceVerifierProposalStatusV3.REFUTED: PredicateOutcome.FAIL,
        SourceVerifierProposalStatusV3.CONFLICTED: PredicateOutcome.UNKNOWN,
        SourceVerifierProposalStatusV3.UNKNOWN: PredicateOutcome.UNKNOWN,
    }
    derived_outcomes: dict[str, str] = {}
    derived_evidence: dict[str, tuple[UUID, ...]] = {}
    for proposal in payload.predicate_proposals:
        code = proposal.predicate.value
        predicate_ids: list[UUID] = []
        for attempt_ref, evidence_ref, content_hash in zip(
            proposal.source_fetch_attempt_refs,
            proposal.evidence_snapshot_refs,
            proposal.evidence_content_hashes,
            strict=True,
        ):
            attempt_id = _uuid_from_typed_ref(
                value=attempt_ref,
                prefix="source-fetch-attempt",
                error_code="SOURCE_VERIFICATION_FETCH_ATTEMPT_REFERENCE_INVALID",
            )
            evidence_id = _uuid_from_typed_ref(
                value=evidence_ref,
                prefix="source-evidence-snapshot",
                error_code="SOURCE_VERIFICATION_EVIDENCE_REFERENCE_INVALID",
            )
            attempt = attempts[attempt_id]
            evidence = evidence_records[evidence_id]
            if (
                attempt.search_run_id != run.id
                or attempt.candidate_observation_id != candidate_id
                or attempt.correlation_id != run.correlation_id
                or attempt.status != SearchAttemptStatus.SUCCEEDED
                or attempt.operation_key is None
                or attempt.provider_admission_id is None
                or attempt.ledger_completed_at is None
                or not attempt.staged_result_hash
                or not attempt.provider_receipt_payload_hash
                or attempt.customer_side_effects
                or evidence.candidate_observation_id != candidate_id
                or evidence.candidate_observation.resolved_identity_id != entity.id
                or evidence.source_fetch_attempt_id != attempt.id
                or evidence.correlation_id != run.correlation_id
                or not evidence.fetch_receipt_verified
                or evidence.personal_data_present
                or evidence.source_content_hash != f"sha256:{content_hash}"
                or evidence.evidence_level not in PREDICATE_EVIDENCE_LEVELS[code]
                or evidence.captured_at > evaluated_at
                or (evidence.expires_at is not None and evidence.expires_at <= evaluated_at)
            ):
                raise MarketResearchQualificationError(
                    f"SOURCE_VERIFICATION_PREDICATE_EVIDENCE_INVALID:{code}"
                )
            predicate_ids.append(evidence_id)
        derived_outcomes[code] = proposal_status_outcome[proposal.status]
        derived_evidence[code] = tuple(predicate_ids)
    return _ValidatedSourceVerificationLineage(
        artifact=artifact,
        predicate_outcomes=derived_outcomes,
        evidence_by_predicate=derived_evidence,
    )


def _schedule_canonical_qualification_journey_after_commit(
    *,
    decision: ShadowQualificationDecision,
) -> None:
    """Enqueue one rebuildable application only behind the deployment gate."""

    if (
        not settings.GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED
        or decision.search_run.status != SearchRunStatus.COMPLETED
        or decision.recommendation != "CANARY_CANDIDATE"
        or decision.qualification_level != "ACTIVE_BUYER_SIGNAL"
        or not decision.shadow_only
        or decision.customer_side_effects
    ):
        return
    organization_id = str(decision.organization_id)
    decision_id = str(decision.id)

    def enqueue() -> None:
        try:
            from journeys.tasks import apply_canonical_qualification_task

            apply_canonical_qualification_task.delay(
                organization_id,
                decision_id,
                f"canonical-qualification-commit:{decision_id}",
            )
        except Exception:
            # The periodic DB reconciler owns lost-broker repair; the already
            # committed canonical decision remains the source of truth.
            logger.exception(
                "Failed to enqueue canonical qualification decision %s",
                decision_id,
            )

    transaction.on_commit(enqueue)


def _schedule_completed_run_qualifications_after_commit(*, run: SearchRun) -> None:
    if (
        not settings.GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED
        or run.status != SearchRunStatus.COMPLETED
    ):
        return
    batch_size = settings.GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE
    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or not 1 <= batch_size <= 100
    ):
        logger.error("Canonical qualification commit batch size is outside 1..100")
        return
    eligible = ShadowQualificationDecision.objects.filter(
        organization_id=run.organization_id,
        search_run=run,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        shadow_only=True,
        customer_side_effects=False,
        recommendation="CANARY_CANDIDATE",
        qualification_level="ACTIVE_BUYER_SIGNAL",
    )
    all_run_decisions = ShadowQualificationDecision.objects.filter(
        organization_id=run.organization_id,
        search_run=run,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    )
    latest_for_entity = (
        all_run_decisions.filter(legal_entity_id=OuterRef("legal_entity_id"))
        .order_by("-decision_version", "-created_at", "-id")
        .values("id")[:1]
    )
    decision_ids = tuple(
        eligible.filter(id=Subquery(latest_for_entity))
        .order_by("legal_entity_id", "id")
        .values_list("id", flat=True)[:batch_size]
    )
    if not decision_ids:
        return
    organization_id = str(run.organization_id)

    def enqueue() -> None:
        from journeys.tasks import apply_canonical_qualification_task

        for decision_id in decision_ids:
            try:
                decision_ref = str(decision_id)
                apply_canonical_qualification_task.delay(
                    organization_id,
                    decision_ref,
                    f"canonical-search-run-complete:{decision_ref}",
                )
            except Exception:
                logger.exception(
                    "Failed to enqueue completed-run qualification %s",
                    decision_id,
                )

    transaction.on_commit(enqueue)


def _related_qualification_application_document(
    *,
    decision: ShadowQualificationDecision,
    predicate_code: str,
    descriptor: Any,
) -> dict[str, object]:
    return {
        "schema_version": "showra.growth.qualification-related-entity-evidence-link.v1",
        "decision_ref": str(decision.id),
        "decision_hash": decision.decision_hash,
        "predicate_code": predicate_code,
        "source_search_run_ref": str(descriptor.source_search_run_id),
        "source_search_run_query_hash": descriptor.source_search_run_query_hash,
        "source_search_run_study_scope_hash": (descriptor.source_search_run_study_scope_hash),
        "source_candidate_observation_ref": str(descriptor.source_candidate_observation_id),
        "source_candidate_observation_hash": (descriptor.source_candidate_observation_hash),
        "source_candidate_ref_set_hash": descriptor.source_candidate_ref_set_hash,
        "target_candidate_observation_ref": str(descriptor.target_candidate_observation_id),
        "target_candidate_observation_hash": (descriptor.target_candidate_observation_hash),
        "target_identity_bundle_ref": str(descriptor.target_identity_bundle_id),
        "target_identity_bundle_hash": descriptor.target_identity_bundle_hash,
        "evidence_snapshot_ref": str(descriptor.evidence_snapshot_id),
        "evidence_snapshot_hash": descriptor.evidence_snapshot_hash,
        "evidence_content_hash": descriptor.evidence_content_hash,
        "evidence_text_span_set_hash": descriptor.evidence_text_span_set_hash,
        "related_entity_observation_ref": str(descriptor.related_entity_observation_id),
        "related_entity_result_hash": descriptor.related_entity_result_hash,
        "related_entity_target_mention_hash": (descriptor.related_entity_target_mention_hash),
        "related_target_discovery_attempt_ref": str(descriptor.related_target_discovery_attempt_id),
        "related_target_discovery_result_hash": (descriptor.related_target_discovery_result_hash),
        "related_target_discovery_authority_hash": (
            descriptor.related_target_discovery_authority_hash
        ),
        "related_target_discovery_lineage_hash": (descriptor.related_target_discovery_lineage_hash),
        "target_discovery_receipt_lineage_kind": "RELATED_TARGET_DISCOVERY",
        "qualification_grant": False,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }


def _materialize_related_qualification_evidence_link(
    *,
    organization_id: UUID | str,
    run: SearchRun,
    decision: ShadowQualificationDecision,
    predicate_code: str,
    descriptor: Any,
) -> QualificationRelatedEntityEvidenceLink:
    try:
        source_run = SearchRun.objects.select_for_update().get(
            id=descriptor.source_search_run_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=descriptor.source_candidate_observation_id,
            organization_id=organization_id,
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        target_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=descriptor.target_candidate_observation_id,
            organization_id=organization_id,
            search_run=run,
            resolved_identity=decision.legal_entity,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        related_observation = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=descriptor.related_entity_observation_id,
            organization_id=organization_id,
            source_candidate_observation=source_candidate,
            source_evidence_snapshot_id=descriptor.evidence_snapshot_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        identity_bundle = LegalEntityIdentityEvidenceBundle.objects.select_for_update().get(
            id=descriptor.target_identity_bundle_id,
            organization_id=organization_id,
            candidate_observation=target_candidate,
            legal_entity=decision.legal_entity,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
        LegalEntityIdentityEvidenceBundle.DoesNotExist,
    ) as error:
        raise MarketResearchScopeError("QUALIFICATION_RELATED_EVIDENCE_SCOPE_MISMATCH") from error
    application_document = _related_qualification_application_document(
        decision=decision,
        predicate_code=predicate_code,
        descriptor=descriptor,
    )
    return _clean_save(
        QualificationRelatedEntityEvidenceLink(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            decision=decision,
            predicate_code=predicate_code,
            source_search_run=source_run,
            source_candidate_observation=source_candidate,
            target_candidate_observation=target_candidate,
            evidence_snapshot_id=descriptor.evidence_snapshot_id,
            related_entity_observation=related_observation,
            target_identity_bundle=identity_bundle,
            source_search_run_query_hash=descriptor.source_search_run_query_hash,
            source_search_run_study_scope_hash=(descriptor.source_search_run_study_scope_hash),
            source_candidate_observation_hash=(descriptor.source_candidate_observation_hash),
            source_candidate_ref_set_hash=descriptor.source_candidate_ref_set_hash,
            target_candidate_observation_hash=(descriptor.target_candidate_observation_hash),
            target_identity_bundle_hash=descriptor.target_identity_bundle_hash,
            evidence_snapshot_hash=descriptor.evidence_snapshot_hash,
            evidence_content_hash=descriptor.evidence_content_hash,
            evidence_text_span_set_hash=descriptor.evidence_text_span_set_hash,
            related_entity_result_hash=descriptor.related_entity_result_hash,
            related_entity_target_mention_hash=(descriptor.related_entity_target_mention_hash),
            related_target_discovery_attempt_id=(descriptor.related_target_discovery_attempt_id),
            related_target_discovery_result_hash=(descriptor.related_target_discovery_result_hash),
            related_target_discovery_authority_hash=(
                descriptor.related_target_discovery_authority_hash
            ),
            related_target_discovery_lineage_hash=(
                descriptor.related_target_discovery_lineage_hash
            ),
            target_discovery_receipt_lineage_kind="RELATED_TARGET_DISCOVERY",
            application_document=application_document,
            application_hash=canonical_sha256(application_document),
            customer_side_effects=False,
            customer_write_operations=False,
        )
    )


def _related_qualification_link_matches_descriptor(
    *,
    link: QualificationRelatedEntityEvidenceLink,
    descriptor: Any,
) -> bool:
    try:
        link.full_clean()
    except ValidationError:
        return False
    return (
        link.source_search_run_id == descriptor.source_search_run_id
        and link.source_search_run_query_hash == descriptor.source_search_run_query_hash
        and link.source_search_run_study_scope_hash == descriptor.source_search_run_study_scope_hash
        and link.source_candidate_observation_id == descriptor.source_candidate_observation_id
        and link.source_candidate_observation_hash == descriptor.source_candidate_observation_hash
        and link.source_candidate_ref_set_hash == descriptor.source_candidate_ref_set_hash
        and link.target_candidate_observation_id == descriptor.target_candidate_observation_id
        and link.target_candidate_observation_hash == descriptor.target_candidate_observation_hash
        and link.target_identity_bundle_id == descriptor.target_identity_bundle_id
        and link.target_identity_bundle_hash == descriptor.target_identity_bundle_hash
        and link.evidence_snapshot_id == descriptor.evidence_snapshot_id
        and link.evidence_snapshot_hash == descriptor.evidence_snapshot_hash
        and link.evidence_content_hash == descriptor.evidence_content_hash
        and link.evidence_text_span_set_hash == descriptor.evidence_text_span_set_hash
        and link.related_entity_observation_id == descriptor.related_entity_observation_id
        and link.related_entity_result_hash == descriptor.related_entity_result_hash
        and link.related_entity_target_mention_hash == descriptor.related_entity_target_mention_hash
        and link.related_target_discovery_attempt_id
        == descriptor.related_target_discovery_attempt_id
        and link.related_target_discovery_result_hash
        == descriptor.related_target_discovery_result_hash
        and link.related_target_discovery_authority_hash
        == descriptor.related_target_discovery_authority_hash
        and link.related_target_discovery_lineage_hash
        == descriptor.related_target_discovery_lineage_hash
        and link.target_discovery_receipt_lineage_kind == "RELATED_TARGET_DISCOVERY"
    )


@transaction.atomic
def evaluate_shadow_qualification(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    legal_entity_id: UUID | str,
    predicate_outcomes: Mapping[str, str],
    evidence_by_predicate: Mapping[str, Sequence[UUID | str]],
    rule_version: str,
    evaluated_at: datetime,
    buyer_signal_id: UUID | str | None = None,
    source_verification_artifact_id: UUID | str | None = None,
) -> ShadowQualificationDecision:
    if evaluated_at.tzinfo is None:
        raise MarketResearchQualificationError("QUALIFICATION_EVALUATION_TIME_MUST_BE_AWARE")
    evaluated_at = evaluated_at.astimezone(UTC)
    expected_predicates = set(QualificationPredicate.values)
    if set(predicate_outcomes) != expected_predicates:
        raise MarketResearchQualificationError("PREDICATE_SET_MUST_BE_EXACT")
    invalid = {
        code: outcome
        for code, outcome in predicate_outcomes.items()
        if outcome not in PredicateOutcome.values
    }
    if invalid:
        raise MarketResearchQualificationError("INVALID_PREDICATE_OUTCOME")
    unknowns = {
        code for code, outcome in predicate_outcomes.items() if outcome == PredicateOutcome.UNKNOWN
    }
    level, recommendation = derive_qualification(dict(predicate_outcomes))
    if unknowns and recommendation == "CANARY_CANDIDATE":
        raise MarketResearchQualificationError("UNKNOWN_CANNOT_AUTO_ADVANCE")
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    entity = _get_scoped(
        LegalEntityIdentity,
        organization_id=organization_id,
        object_id=legal_entity_id,
    )
    if not run.candidate_observations.filter(resolved_identity=entity).exists():
        raise MarketResearchScopeError("QUALIFICATION_ENTITY_OUTSIDE_RUN")
    buyer_signal = None
    if buyer_signal_id is not None:
        buyer_signal = _get_scoped(
            BuyerSignalObservation,
            organization_id=organization_id,
            object_id=buyer_signal_id,
        )
        if buyer_signal.legal_entity_id != entity.id:
            raise MarketResearchScopeError("QUALIFICATION_BUYER_SIGNAL_SCOPE_MISMATCH")
    if (
        predicate_outcomes[QualificationPredicate.LEGAL_ENTITY_STATUS] == PredicateOutcome.PASS
        and entity.operating_status != LegalEntityOperatingStatus.ACTIVE
    ):
        raise MarketResearchQualificationError("ACTIVE_LEGAL_ENTITY_EVIDENCE_REQUIRED")
    if (
        predicate_outcomes[QualificationPredicate.REGISTRATION_IDENTITY] == PredicateOutcome.PASS
        and not entity.registration_identifier
    ):
        raise MarketResearchQualificationError("REGISTRATION_IDENTIFIER_REQUIRED")
    if (
        predicate_outcomes[QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP]
        == PredicateOutcome.PASS
        and not entity.official_domain
    ):
        raise MarketResearchQualificationError("OFFICIAL_DOMAIN_REQUIRED")
    if predicate_outcomes[QualificationPredicate.ACTIVE_BUYER_SIGNAL] == PredicateOutcome.PASS and (
        buyer_signal is None or buyer_signal.signal_type == BuyerSignalType.UNKNOWN
    ):
        raise MarketResearchQualificationError("QUALIFIED_BUYER_SIGNAL_REQUIRED")
    if predicate_outcomes[QualificationPredicate.SIGNAL_FRESHNESS] == PredicateOutcome.PASS:
        if buyer_signal is None:
            raise MarketResearchQualificationError("QUALIFIED_BUYER_SIGNAL_REQUIRED")
        if buyer_signal.published_at is None:
            raise MarketResearchQualificationError("BUYER_SIGNAL_PUBLICATION_TIME_UNKNOWN")
        if buyer_signal.published_at > evaluated_at or (
            buyer_signal.expires_at is not None and buyer_signal.expires_at <= evaluated_at
        ):
            raise MarketResearchQualificationError("BUYER_SIGNAL_NOT_CURRENT")
    evidence_ids_by_predicate: dict[str, tuple[UUID, ...]] = {}
    for code in QualificationPredicate.values:
        raw_ids = evidence_by_predicate.get(code, ())
        try:
            ids = tuple(dict.fromkeys(UUID(str(value)) for value in raw_ids))
        except (TypeError, ValueError) as error:
            raise MarketResearchQualificationError("INVALID_EVIDENCE_REFERENCE") from error
        if predicate_outcomes[code] == PredicateOutcome.PASS and not ids:
            raise MarketResearchQualificationError(f"PASS_REQUIRES_EVIDENCE:{code}")
        evidence_ids_by_predicate[code] = ids
    if buyer_signal is not None:
        for code in (
            QualificationPredicate.ACTIVE_BUYER_SIGNAL,
            QualificationPredicate.SIGNAL_FRESHNESS,
        ):
            if (
                predicate_outcomes[code] == PredicateOutcome.PASS
                and buyer_signal.source_evidence_id not in evidence_ids_by_predicate[code]
            ):
                raise MarketResearchQualificationError(f"BUYER_SIGNAL_EVIDENCE_MISMATCH:{code}")
    all_evidence_ids = set().union(*evidence_ids_by_predicate.values())
    evidence_records = {
        item.id: item
        for item in SourceEvidenceSnapshot.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            id__in=all_evidence_ids,
        ).select_related("candidate_observation")
    }
    if set(evidence_records) != all_evidence_ids:
        raise MarketResearchScopeError("QUALIFICATION_EVIDENCE_SCOPE_MISMATCH")
    # Reject intrinsically invalid source rows before considering an Agent
    # application.  Artifact authority can map a valid origin snapshot to a
    # related target, but it can never repair a missing receipt, an unsupported
    # evidence level, or stale evidence.
    for code, ids in evidence_ids_by_predicate.items():
        if predicate_outcomes[code] != PredicateOutcome.PASS:
            continue
        for evidence_id in ids:
            evidence = evidence_records[evidence_id]
            if evidence.evidence_level not in PREDICATE_EVIDENCE_LEVELS[code]:
                raise MarketResearchQualificationError(
                    f"EVIDENCE_LEVEL_NOT_ALLOWED_FOR_PREDICATE:{code}"
                )
            if (
                code not in _SOURCE_VERIFIER_RELATED_ENTITY_PREDICATES
                and evidence.candidate_observation.resolved_identity_id != entity.id
            ):
                raise MarketResearchScopeError("QUALIFICATION_EVIDENCE_ENTITY_MISMATCH")
            if evidence.captured_at > evaluated_at or (
                evidence.expires_at is not None and evidence.expires_at <= evaluated_at
            ):
                raise MarketResearchQualificationError("STALE_EVIDENCE_CANNOT_PASS")
            if not evidence.fetch_receipt_verified:
                raise MarketResearchQualificationError(f"SOURCE_EVIDENCE_NO_FETCH_RECEIPT:{code}")
    source_verification_lineage: _ValidatedSourceVerificationLineage | None = None
    if source_verification_artifact_id is not None:
        source_verification_lineage = _validated_source_verification_artifact_lineage(
            organization_id=organization_id,
            run=run,
            entity=entity,
            artifact_id=source_verification_artifact_id,
            evaluated_at=evaluated_at,
        )
        if source_verification_lineage.predicate_outcomes != dict(predicate_outcomes):
            raise MarketResearchQualificationError("SOURCE_VERIFICATION_PREDICATE_OUTCOME_MISMATCH")
        if source_verification_lineage.evidence_by_predicate != evidence_ids_by_predicate:
            raise MarketResearchQualificationError(
                "SOURCE_VERIFICATION_PREDICATE_EVIDENCE_MISMATCH"
            )
        # Persist only the deterministic projection rebuilt from the accepted
        # Artifact.  Caller-supplied values have been reduced to an equality
        # assertion and cannot become the decision source of truth.
        predicate_outcomes = source_verification_lineage.predicate_outcomes
        evidence_ids_by_predicate = source_verification_lineage.evidence_by_predicate
        level, recommendation = derive_qualification(predicate_outcomes)
    elif any(
        predicate_outcomes[code] == PredicateOutcome.PASS
        for code in _SOURCE_VERIFIER_LINEAGE_REQUIRED_PREDICATES
    ):
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_ARTIFACT_REQUIRED")

    for code, ids in evidence_ids_by_predicate.items():
        if predicate_outcomes[code] != PredicateOutcome.PASS:
            continue
        related_descriptor = (
            source_verification_lineage.related_evidence_by_predicate.get(code)
            if source_verification_lineage is not None
            else None
        )
        for evidence_id in ids:
            evidence = evidence_records[evidence_id]
            is_exact_related_evidence = (
                related_descriptor is not None
                and evidence_id == related_descriptor.evidence_snapshot_id
                and ids == (related_descriptor.evidence_snapshot_id,)
            )
            if (
                evidence.candidate_observation.resolved_identity_id != entity.id
                and not is_exact_related_evidence
            ):
                raise MarketResearchScopeError("QUALIFICATION_EVIDENCE_ENTITY_MISMATCH")

    LegalEntityIdentity.objects.select_for_update().get(id=entity.id)
    latest_version = (
        ShadowQualificationDecision.objects.filter(
            organization_id=organization_id,
            search_run=run,
            legal_entity=entity,
        ).aggregate(value=Max("decision_version"))["value"]
        or 0
    )
    decision_version = latest_version + 1
    reason_codes = sorted(
        f"{code}_{predicate_outcomes[code]}" for code in QualificationPredicate.values
    )
    decision_input_document = {
        "buyer_signal_id": str(buyer_signal.id) if buyer_signal else None,
        "evidence_by_predicate": {
            code: sorted(str(value) for value in values)
            for code, values in evidence_ids_by_predicate.items()
        },
        "evaluated_at": evaluated_at.isoformat(),
        "legal_entity_id": str(entity.id),
        "predicate_outcomes": dict(sorted(predicate_outcomes.items())),
        "rule_version": rule_version,
        "search_run_id": str(run.id),
        "source_verification_artifact_content_hash": (
            source_verification_lineage.artifact.content_hash
            if source_verification_lineage is not None
            else None
        ),
        "source_verification_artifact_id": (
            str(source_verification_lineage.artifact.id)
            if source_verification_lineage is not None
            else None
        ),
    }
    decision_input_hash = canonical_sha256(decision_input_document)
    decision_document = {
        "decision_input_hash": decision_input_hash,
        "decision_version": decision_version,
        "qualification_level": level,
        "reason_codes": reason_codes,
        "recommendation": recommendation,
        "shadow_only": True,
    }
    decision = ShadowQualificationDecision(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        search_run=run,
        legal_entity=entity,
        buyer_signal=buyer_signal,
        decision_version=decision_version,
        rule_version=rule_version,
        qualification_level=level,
        recommendation=recommendation,
        reason_codes=reason_codes,
        evaluated_at=evaluated_at,
        decision_input_hash=decision_input_hash,
        decision_hash=canonical_sha256(decision_document),
        shadow_only=True,
        customer_side_effects=False,
        **{
            PREDICATE_FIELD_NAMES[code]: predicate_outcomes[code]
            for code in QualificationPredicate.values
        },
    )
    _clean_save(decision)
    for code, ids in evidence_ids_by_predicate.items():
        for evidence_id in ids:
            related_descriptor = (
                source_verification_lineage.related_evidence_by_predicate.get(code)
                if source_verification_lineage is not None
                else None
            )
            if (
                related_descriptor is not None
                and related_descriptor.evidence_snapshot_id == evidence_id
            ):
                _materialize_related_qualification_evidence_link(
                    organization_id=organization_id,
                    run=run,
                    decision=decision,
                    predicate_code=code,
                    descriptor=related_descriptor,
                )
            else:
                _clean_save(
                    QualificationEvidenceLink(
                        organization_id=organization_id,
                        execution_mode=ExecutionMode.LIVE,
                        simulation=False,
                        correlation_id=run.correlation_id,
                        decision=decision,
                        predicate_code=code,
                        evidence_snapshot=evidence_records[evidence_id],
                    )
                )
    if source_verification_lineage is not None:
        from team_runtime.models import ArtifactApplication

        _clean_save(
            ArtifactApplication(
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id=None,
                correlation_id=run.correlation_id,
                artifact=source_verification_lineage.artifact,
                application_type=SOURCE_VERIFICATION_QUALIFICATION_APPLICATION,
                target_entity_type=SOURCE_VERIFICATION_QUALIFICATION_TARGET,
                target_entity_id=decision.id,
                target_version=decision.decision_version,
                application_service_version=(SOURCE_VERIFICATION_QUALIFICATION_SERVICE_VERSION),
                policy_version=SOURCE_VERIFICATION_QUALIFICATION_POLICY_VERSION,
            )
        )
    _schedule_canonical_qualification_journey_after_commit(decision=decision)
    return decision


@transaction.atomic
def validate_source_verification_application_for_decision(
    *,
    decision: ShadowQualificationDecision,
) -> Any:
    """Revalidate the immutable ArtifactApplication consumed by admission.

    ``ArtifactApplication`` has a generic target by design, so Journey
    admission cannot treat the row's mere existence as proof.  It rebuilds
    the Artifact/evidence projection and requires it to equal the frozen
    decision and every ``QualificationEvidenceLink``.
    """

    from team_runtime.models import ArtifactApplication

    applications = list(
        ArtifactApplication.objects.select_related("artifact")
        .select_for_update()
        .filter(
            organization_id=decision.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            application_type=SOURCE_VERIFICATION_QUALIFICATION_APPLICATION,
            target_entity_type=SOURCE_VERIFICATION_QUALIFICATION_TARGET,
            target_entity_id=decision.id,
            target_version=decision.decision_version,
        )
    )
    if not applications:
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_APPLICATION_REQUIRED")
    if len(applications) != 1:
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_APPLICATION_AMBIGUOUS")
    application = applications[0]
    if (
        application.application_service_version != SOURCE_VERIFICATION_QUALIFICATION_SERVICE_VERSION
        or application.policy_version != SOURCE_VERIFICATION_QUALIFICATION_POLICY_VERSION
        or application.correlation_id != decision.correlation_id
        or application.artifact.correlation_id != decision.correlation_id
        or application.applied_at < application.artifact.created_at
        or application.applied_at < decision.created_at
    ):
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_APPLICATION_INVALID")

    lineage = _validated_source_verification_artifact_lineage(
        organization_id=decision.organization_id,
        run=decision.search_run,
        entity=decision.legal_entity,
        artifact_id=application.artifact_id,
        evaluated_at=decision.evaluated_at,
    )
    actual_evidence: dict[str, set[UUID]] = {code: set() for code in QualificationPredicate.values}
    for code, evidence_snapshot_id in QualificationEvidenceLink.objects.filter(
        decision=decision
    ).values_list("predicate_code", "evidence_snapshot_id"):
        if code in lineage.related_evidence_by_predicate:
            raise MarketResearchQualificationError(
                "SOURCE_VERIFICATION_RELATED_EVIDENCE_WRONG_LEDGER"
            )
        actual_evidence[code].add(evidence_snapshot_id)
    actual_related_codes: set[str] = set()
    related_links = list(
        QualificationRelatedEntityEvidenceLink.objects.select_for_update()
        .select_related(
            "decision__search_run",
            "decision__legal_entity",
            "source_search_run__study",
            "source_candidate_observation__search_run",
            "target_candidate_observation__search_run",
            "evidence_snapshot",
            "related_entity_observation",
            "target_identity_bundle__issuer_profile_attempt",
        )
        .filter(decision=decision)
    )
    for link in related_links:
        descriptor = lineage.related_evidence_by_predicate.get(link.predicate_code)
        if (
            descriptor is None
            or link.predicate_code in actual_related_codes
            or not _related_qualification_link_matches_descriptor(
                link=link,
                descriptor=descriptor,
            )
        ):
            raise MarketResearchQualificationError("SOURCE_VERIFICATION_RELATED_EVIDENCE_DRIFT")
        actual_related_codes.add(link.predicate_code)
        actual_evidence[link.predicate_code].add(link.evidence_snapshot_id)
    expected_evidence = {
        code: set(values) for code, values in lineage.evidence_by_predicate.items()
    }
    if (
        lineage.predicate_outcomes != decision.predicate_outcomes
        or actual_related_codes != set(lineage.related_evidence_by_predicate)
        or expected_evidence != actual_evidence
    ):
        raise MarketResearchQualificationError("SOURCE_VERIFICATION_APPLICATION_DECISION_DRIFT")
    return application


@transaction.atomic
def derive_shadow_qualification(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    legal_entity_id: UUID | str,
    rule_version: str,
    evaluated_at: datetime,
) -> ShadowQualificationDecision:
    """Deterministically derive the qualification gate from verified facts.

    Predicate outcomes are derived only from ledger facts that carry their
    own verification:
    * legal entity status and registration identity from
      ``LegalEntityIdentity.verification_evidence``, which must be a
      fetch-verified ``OFFICIAL_REGISTRY_RECORD``;
    * the active-buyer-signal group from the entity's most recent buyer signal
      whose origin snapshot is fetch-verified.

    A registry identity does **not** prove official-domain ownership, and a
    buyer signal does **not** prove that the candidate is the direct account,
    is one hop downstream, or buys rather than makes the scoped component.
    Those four predicates require independent SourceVerifier Artifact
    lineage.  Until that lineage is applied, this legacy derivation path
    deliberately leaves them UNKNOWN.

    Missing or unverified facts never fabricate a PASS — they resolve to
    UNKNOWN (the recommendation becomes REVIEW, fail closed) and verified
    contradictions resolve to FAIL (BLOCK).  The frozen
    ``ShadowQualificationDecision`` is then produced by
    ``evaluate_shadow_qualification``, which re-checks scope, freshness,
    evidence levels and receipts before hashing and versioning the decision.
    """
    if evaluated_at.tzinfo is None:
        raise MarketResearchConflict("QUALIFICATION_EVALUATION_TIME_MUST_BE_AWARE")
    evaluated_at = evaluated_at.astimezone(UTC)
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    if run.execution_mode != ExecutionMode.LIVE or run.simulation:
        raise MarketResearchScopeError("QUALIFICATION_REQUIRES_LIVE_SEARCH_RUN")
    entity = _get_scoped(
        LegalEntityIdentity,
        organization_id=organization_id,
        object_id=legal_entity_id,
    )
    if not run.candidate_observations.filter(resolved_identity=entity).exists():
        raise MarketResearchScopeError("QUALIFICATION_ENTITY_OUTSIDE_RUN")

    verification = entity.verification_evidence
    verification_valid = (
        verification.fetch_receipt_verified
        and verification.evidence_level == EvidenceLevel.OFFICIAL_REGISTRY_RECORD
        and verification.captured_at <= evaluated_at
        and (verification.expires_at is None or verification.expires_at > evaluated_at)
    )
    if not verification_valid:
        legal_status_outcome = PredicateOutcome.UNKNOWN
        registration_outcome = PredicateOutcome.UNKNOWN
        domain_outcome = PredicateOutcome.UNKNOWN
    else:
        legal_status_outcome = (
            PredicateOutcome.PASS
            if entity.operating_status == LegalEntityOperatingStatus.ACTIVE
            else PredicateOutcome.FAIL
        )
        registration_outcome = (
            PredicateOutcome.PASS if entity.registration_identifier else PredicateOutcome.UNKNOWN
        )
        # An asserted/normalized domain on LegalEntityIdentity is an identity
        # field, not proof that the legal entity controls that domain.
        domain_outcome = PredicateOutcome.UNKNOWN

    signal = (
        BuyerSignalObservation.objects.select_related("source_evidence")
        .filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            legal_entity=entity,
            source_evidence__fetch_receipt_verified=True,
            source_evidence__evidence_level=EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        )
        .order_by("-captured_at", "-id")
        .first()
    )
    if signal is not None:
        signal_evidence = signal.source_evidence
        if signal_evidence.captured_at > evaluated_at or (
            signal_evidence.expires_at is not None and signal_evidence.expires_at <= evaluated_at
        ):
            signal = None
    if signal is None:
        direct_role_outcome = PredicateOutcome.UNKNOWN
        one_hop_outcome = PredicateOutcome.UNKNOWN
        make_or_buy_outcome = PredicateOutcome.UNKNOWN
        active_signal_outcome = PredicateOutcome.UNKNOWN
        signal_freshness_outcome = PredicateOutcome.UNKNOWN
    else:
        direct_role_outcome = PredicateOutcome.UNKNOWN
        one_hop_outcome = PredicateOutcome.UNKNOWN
        make_or_buy_outcome = PredicateOutcome.UNKNOWN
        active_signal_outcome = PredicateOutcome.PASS
        if signal.published_at is None:
            signal_freshness_outcome = PredicateOutcome.UNKNOWN
        elif signal.published_at > evaluated_at or (
            signal.expires_at is not None and signal.expires_at <= evaluated_at
        ):
            signal_freshness_outcome = PredicateOutcome.FAIL
        else:
            signal_freshness_outcome = PredicateOutcome.PASS

    predicate_outcomes = {
        QualificationPredicate.LEGAL_ENTITY_STATUS: legal_status_outcome,
        QualificationPredicate.REGISTRATION_IDENTITY: registration_outcome,
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: domain_outcome,
        QualificationPredicate.DIRECT_ACCOUNT_ROLE: direct_role_outcome,
        QualificationPredicate.ONE_HOP_DOWNSTREAM: one_hop_outcome,
        QualificationPredicate.MAKE_OR_BUY: make_or_buy_outcome,
        QualificationPredicate.ACTIVE_BUYER_SIGNAL: active_signal_outcome,
        QualificationPredicate.SIGNAL_FRESHNESS: signal_freshness_outcome,
    }
    evidence_by_predicate = {
        QualificationPredicate.LEGAL_ENTITY_STATUS: (verification.id,)
        if legal_status_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.REGISTRATION_IDENTITY: (verification.id,)
        if registration_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: (verification.id,)
        if domain_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.DIRECT_ACCOUNT_ROLE: (signal.source_evidence_id,)
        if direct_role_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.ONE_HOP_DOWNSTREAM: (signal.source_evidence_id,)
        if one_hop_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.MAKE_OR_BUY: (signal.source_evidence_id,)
        if make_or_buy_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.ACTIVE_BUYER_SIGNAL: (signal.source_evidence_id,)
        if active_signal_outcome == PredicateOutcome.PASS
        else (),
        QualificationPredicate.SIGNAL_FRESHNESS: (signal.source_evidence_id,)
        if signal_freshness_outcome == PredicateOutcome.PASS
        else (),
    }
    return evaluate_shadow_qualification(
        organization_id=organization_id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
        predicate_outcomes=predicate_outcomes,
        evidence_by_predicate=evidence_by_predicate,
        rule_version=rule_version,
        evaluated_at=evaluated_at,
        buyer_signal_id=signal.id if signal is not None else None,
    )


@transaction.atomic
def record_live_shadow_strategy_decision(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    action: str,
    reason_codes: Sequence[str],
    decision_input_document: Mapping[str, Any],
    evaluated_at: datetime,
    next_query_strategy_hash: str | None = None,
    next_scheduled_for: datetime | None = None,
) -> LiveShadowStrategyDecision:
    if action not in LiveShadowStrategyAction.values:
        raise MarketResearchConflict("LIVE_SHADOW_STRATEGY_ACTION_INVALID")
    if evaluated_at.tzinfo is None:
        raise MarketResearchConflict("STRATEGY_EVALUATION_TIME_MUST_BE_AWARE")
    evaluated_at = evaluated_at.astimezone(UTC)
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    run = SearchRun.objects.select_for_update(of=("self",)).select_related("study").get(id=run.id)
    if run.status == SearchRunStatus.RUNNING:
        raise MarketResearchConflict("SEARCH_RUN_NOT_TERMINAL")
    expected_input_keys = {
        "active_buyer_signal_count",
        "duplicate_candidate_count",
        "evidence_gap_count",
        "new_candidate_count",
        "provider_has_more",
        "query_strategy_hash",
        "verified_direct_account_count",
    }
    frozen_input = dict(decision_input_document)
    if set(frozen_input) != expected_input_keys:
        raise MarketResearchConflict("STRATEGY_INPUT_SCHEMA_INVALID")
    count_keys = expected_input_keys - {"provider_has_more", "query_strategy_hash"}
    if (
        any(
            not isinstance(frozen_input[key], int)
            or isinstance(frozen_input[key], bool)
            or frozen_input[key] < 0
            for key in count_keys
        )
        or not isinstance(frozen_input["provider_has_more"], bool)
        or frozen_input["query_strategy_hash"] != run.query_strategy_hash
    ):
        raise MarketResearchConflict("STRATEGY_INPUT_SCHEMA_INVALID")
    if not all(isinstance(code, str) for code in reason_codes):
        raise MarketResearchConflict("STRATEGY_REASON_CODES_NOT_CANONICAL")
    frozen_reasons = sorted(set(reason_codes))
    if list(reason_codes) != frozen_reasons:
        raise MarketResearchConflict("STRATEGY_REASON_CODES_NOT_CANONICAL")
    for code in frozen_reasons:
        _validated_reason_code(
            code,
            error_code="STRATEGY_REASON_CODES_NOT_CANONICAL",
        )
    study = run.study
    if action == LiveShadowStrategyAction.ITERATE:
        if (
            run.round_number >= study.planned_round_count
            or next_query_strategy_hash is None
            or next_scheduled_for is None
            or next_scheduled_for.tzinfo is None
        ):
            raise MarketResearchConflict("STRATEGY_ITERATE_NEXT_ROUND_REQUIRED")
        _, schedule = _validated_schedule(
            study.schedule_document,
            planned_round_count=study.planned_round_count,
        )
        next_scheduled_for = next_scheduled_for.astimezone(UTC)
        if schedule[run.round_number + 1] != next_scheduled_for:
            raise MarketResearchConflict("STRATEGY_NEXT_SCHEDULE_MISMATCH")
    elif next_query_strategy_hash is not None or next_scheduled_for is not None:
        raise MarketResearchConflict("STRATEGY_TERMINAL_NEXT_ROUND_FORBIDDEN")
    decision_input_hash = canonical_sha256(frozen_input)
    decision_semantics = {
        "action": action,
        "decision_input_hash": decision_input_hash,
        "next_query_strategy_hash": next_query_strategy_hash,
        "next_scheduled_for": (next_scheduled_for.isoformat() if next_scheduled_for else None),
        "reason_codes": frozen_reasons,
        "round_number": run.round_number,
        "search_run_id": str(run.id),
        "study_id": str(study.id),
    }
    decision_document = {
        **decision_semantics,
        "evaluated_at": evaluated_at.isoformat(),
    }
    decision_hash = canonical_sha256(decision_document)
    existing = LiveShadowStrategyDecision.objects.filter(search_run=run).first()
    if existing is not None:
        replay_document = {
            **decision_semantics,
            "evaluated_at": existing.evaluated_at.isoformat(),
        }
        if (
            existing.decision_document == replay_document
            and existing.decision_hash == canonical_sha256(replay_document)
        ):
            return existing
        raise MarketResearchConflict("STRATEGY_DECISION_CONFLICT")
    return _clean_save(
        LiveShadowStrategyDecision(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            study=study,
            search_run=run,
            round_number=run.round_number,
            action=action,
            reason_codes=frozen_reasons,
            decision_input_document=frozen_input,
            decision_input_hash=decision_input_hash,
            decision_document=decision_document,
            decision_hash=decision_hash,
            next_query_strategy_hash=next_query_strategy_hash,
            next_scheduled_for=next_scheduled_for,
            evaluated_at=evaluated_at,
            customer_side_effects=False,
        )
    )


@transaction.atomic
def complete_search_run(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    completed_at: datetime | None = None,
    error_code: str = "",
) -> SearchRun:
    if error_code:
        error_code = _validated_reason_code(
            error_code,
            error_code="SEARCH_RUN_ERROR_CODE_INVALID",
        )
    if completed_at is not None:
        if completed_at.tzinfo is None:
            raise MarketResearchConflict("SEARCH_RUN_COMPLETION_TIME_MUST_BE_AWARE")
        completed_at = completed_at.astimezone(UTC)
    desired_status = SearchRunStatus.FAILED if error_code else SearchRunStatus.COMPLETED
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    run = SearchRun.objects.select_for_update().get(id=run.id)
    if run.status != SearchRunStatus.RUNNING:
        if (
            run.status == desired_status
            and run.error_code == error_code
            and (completed_at is None or run.completed_at == completed_at)
        ):
            return run
        raise MarketResearchConflict("SEARCH_RUN_TERMINAL_CONFLICT")
    if SearchAttempt.objects.filter(
        search_run=run,
        status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
    ).exists():
        raise MarketResearchConflict("SEARCH_RUN_HAS_ACTIVE_ATTEMPT")
    if SourceFetchAttempt.objects.filter(
        search_run=run,
        status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
    ).exists():
        raise MarketResearchConflict("SEARCH_RUN_HAS_ACTIVE_SOURCE_FETCH")
    for receipt in SearchPageReceipt.objects.filter(search_run=run).only(
        "id",
        "accepted_hit_count",
    ):
        persisted_count = SearchCandidateObservation.objects.filter(
            search_run=run,
            page_receipt=receipt,
        ).count()
        if persisted_count != receipt.accepted_hit_count:
            raise MarketResearchConflict("SEARCH_PAGE_CANDIDATE_LEDGER_INCOMPLETE")
    run.status = desired_status
    run.error_code = error_code
    run.completed_at = completed_at or timezone.now()
    run.full_clean()
    run.save(update_fields=["status", "error_code", "completed_at", "updated_at"])
    _schedule_completed_run_qualifications_after_commit(run=run)
    return run


def canonical_search_operation_key(
    *,
    search_run_id: UUID | str,
    page_ordinal: int,
    attempt_ordinal: int,
) -> str:
    """Stable Workflow/Ledger idempotency key; callers cannot choose its shape."""

    try:
        run_id = UUID(str(search_run_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("SEARCH_OPERATION_RUN_ID_INVALID") from error
    if page_ordinal < 1 or attempt_ordinal < 1:
        raise MarketResearchConflict("SEARCH_OPERATION_ORDINAL_INVALID")
    return f"live-search:{run_id}:page:{page_ordinal}:attempt:{attempt_ordinal}"


def canonical_account_discovery_operation_key(
    *,
    search_run_id: UUID | str,
    page_ordinal: int,
    attempt_ordinal: int,
) -> str:
    """Stable account-discovery ledger key; distinct from buyer-evidence keys.

    The operation discriminator is frozen into the key itself so one run can
    never be re-executed under the other operation contract.
    """

    try:
        run_id = UUID(str(search_run_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_RUN_ID_INVALID") from error
    if page_ordinal < 1 or attempt_ordinal < 1:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_ORDINAL_INVALID")
    return f"live-account-discovery:{run_id}:page:{page_ordinal}:attempt:{attempt_ordinal}"


def canonical_source_fetch_operation_key(
    *,
    search_run_id: UUID | str,
    source_fetch_intent_ref: str,
    attempt_ordinal: int,
) -> str:
    """Stable source-fetch ledger key; distinct from search/discovery keys.

    The key is derived from the run id and the frozen intent reference so a
    source-fetch attempt can never be replayed against a search attempt (and
    vice versa) even inside the same run.
    """

    try:
        run_id = UUID(str(search_run_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_RUN_ID_INVALID") from error
    if not isinstance(source_fetch_intent_ref, str) or not source_fetch_intent_ref:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_INTENT_REF_INVALID")
    if attempt_ordinal < 1:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_ORDINAL_INVALID")
    intent_digest = hashlib.sha256(source_fetch_intent_ref.encode()).hexdigest()[:24]
    return f"live-source-fetch:{run_id}:intent:{intent_digest}:attempt:{attempt_ordinal}"


def _validated_canonical_source_fetch_operation_key(value: str) -> str:
    """Validate the server-owned source-fetch operation-key grammar.

    The intent digest inside the key is a truncated one-way hash of the frozen
    intent reference, so reconstruction hashes nothing; we re-assemble the
    canonical form from the parsed components instead.
    """

    if not isinstance(value, str) or not 1 <= len(value) <= 180:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_KEY_INVALID")
    match = _CANONICAL_SOURCE_FETCH_OPERATION_KEY_PATTERN.fullmatch(value)
    if match is None:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_KEY_INVALID")
    try:
        run_id = UUID(match.group("run_id"))
        attempt_ordinal = int(match.group("attempt_ordinal"))
    except ValueError as error:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_KEY_INVALID") from error
    canonical = (
        f"live-source-fetch:{run_id}:intent:{match.group('intent_digest')}"
        f":attempt:{attempt_ordinal}"
    )
    if canonical != value:
        raise MarketResearchConflict("SOURCE_FETCH_OPERATION_KEY_INVALID")
    return canonical


def _validated_canonical_search_operation_key(value: str) -> str:
    """Validate the server-owned operation-key grammar without scanning UUID digits as PII."""

    if not isinstance(value, str) or not 1 <= len(value) <= 180:
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_INVALID")
    match = _CANONICAL_SEARCH_OPERATION_KEY_PATTERN.fullmatch(value)
    if match is None:
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_INVALID")
    try:
        canonical = canonical_search_operation_key(
            search_run_id=UUID(match.group("run_id")),
            page_ordinal=int(match.group("page_ordinal")),
            attempt_ordinal=int(match.group("attempt_ordinal")),
        )
    except (MarketResearchConflict, TypeError, ValueError) as error:
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_INVALID") from error
    if canonical != value:
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_INVALID")
    return canonical


def _validated_canonical_account_discovery_operation_key(value: str) -> str:
    """Validate the account-discovery operation-key grammar.

    Symmetric to the buyer-evidence grammar; the prefix is the frozen
    operation discriminator so a discovery key can never be replayed against
    a buyer-evidence attempt (and vice versa).
    """

    if not isinstance(value, str) or not 1 <= len(value) <= 180:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_KEY_INVALID")
    match = _CANONICAL_ACCOUNT_DISCOVERY_OPERATION_KEY_PATTERN.fullmatch(value)
    if match is None:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_KEY_INVALID")
    try:
        canonical = canonical_account_discovery_operation_key(
            search_run_id=UUID(match.group("run_id")),
            page_ordinal=int(match.group("page_ordinal")),
            attempt_ordinal=int(match.group("attempt_ordinal")),
        )
    except (MarketResearchConflict, TypeError, ValueError) as error:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_KEY_INVALID") from error
    if canonical != value:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_OPERATION_KEY_INVALID")
    return canonical


def _validated_tenant_operation_ref(value: str) -> str:
    """Validate a tenant-facing operation ref for either operation kind.

    The prefix is the operation discriminator: buyer-evidence keys keep the
    v1 'live-search:' grammar, account-discovery keys the discovery grammar.
    """

    try:
        if value.startswith("live-account-discovery:"):
            return _validated_canonical_account_discovery_operation_key(value)
        return _validated_canonical_search_operation_key(value)
    except MarketResearchConflict as error:
        raise MarketResearchConflict("LIVE_SHADOW_TENANT_OPERATION_REF_INVALID") from error


@transaction.atomic
def start_production_search_run(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    round_number: int,
    scheduled_for: datetime,
) -> SearchRun:
    """Build the bounded search plan from frozen scope and the DB clock."""

    organization_id = _set_live_shadow_organization_context(organization_id)
    now = _database_now()
    study = _bound_study_queryset().get(
        id=study_id,
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    )
    scope = study.research_scope_document
    page_size = min(20, study.search_provider_binding.source_policy_document["max_page_size"])
    if scope.get("schema_version") == "live-shadow-research-scope-v2":
        published_after = scope["published_after"]
        published_before = scope["published_before"]
    else:
        # V1/V2 replay compatibility: legacy Studies intentionally retain the
        # historical DB-clock-derived 30-day execution window.
        published_after = (now - timedelta(days=30)).isoformat()
        published_before = now.isoformat()
    query_document = {
        "contract_version": "live-search-contract-v1",
        "query_id": canonical_production_search_query_id(
            study_id=study.id,
            round_number=round_number,
        ),
        "execution_mode": "LIVE",
        "scenario_id": None,
        "source_ids": [scope["source_id"]],
        "geographic_regions": scope["geographic_regions"],
        "product_snapshot_ref": scope["product_snapshot_ref"],
        "product_terms": scope["product_terms"],
        "application_terms": scope["application_terms"],
        "target_account_type_hypothesis": scope["target_account_type"],
        "published_after": published_after,
        "published_before": published_before,
        "page_size": page_size,
        "cursor": None,
    }
    return start_search_run(
        organization_id=organization_id,
        study_id=study.id,
        provider_binding_id=study.search_provider_binding_id,
        run_key=canonical_production_search_run_key(
            study_id=study.id,
            round_number=round_number,
        ),
        round_number=round_number,
        scheduled_for=scheduled_for,
        query_strategy_hash=study.initial_query_strategy_hash,
        query_document=query_document,
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
        correlation_id=study.correlation_id,
    )


def _lock_production_search_associations(
    *,
    organization_id: UUID,
    search_run_id: UUID,
    provider_admission_id: UUID,
) -> None:
    """Lock frozen lineage in one documented database order.

    PostgreSQL uses a SECURITY DEFINER function because the ledger role may
    read, but must never receive UPDATE privileges on control-plane lineage.
    """

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.growth_live_shadow_lock_search_associations(%s, %s, %s)",
                [organization_id, search_run_id, provider_admission_id],
            )
        return

    # SQLite test fallback. select_for_update is intentionally a no-op there,
    # but preserving this order makes unit/conformance behavior explicit.
    preliminary = SearchRun.objects.select_related("study").get(
        id=search_run_id,
        organization_id=organization_id,
    )
    study = preliminary.study
    from portfolio.models import (
        PortfolioSnapshot,
        ProductMarketHypothesis,
        ProductPromotionAssessment,
        ProductSnapshot,
    )
    from team_runtime.models import TeamRuntimeBinding
    from teams.models import GrowthMandate

    for model, object_id in (
        (PortfolioSnapshot, study.portfolio_snapshot_id),
        (ProductSnapshot, study.product_snapshot_id),
        (ProductPromotionAssessment, study.product_promotion_assessment_id),
        (ProductMarketHypothesis, study.product_market_hypothesis_id),
        (GrowthMandate, study.mandate_id),
        (TeamRuntimeBinding, study.runtime_binding_id),
        (SearchProviderBinding, preliminary.provider_binding_id),
        (SearchProviderAdmission, provider_admission_id),
        (LiveShadowStudy, study.id),
        (SearchRun, preliminary.id),
    ):
        model.objects.select_for_update().get(id=object_id)


def _active_production_admission(
    *,
    organization_id: UUID,
    provider_binding_id: UUID,
    checked_at: datetime,
) -> SearchProviderAdmission:
    admissions = list(
        SearchProviderAdmission.objects.filter(
            organization_id=organization_id,
            provider_binding_id=provider_binding_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_scope="SEARCH_ONLY",
            max_source_fetches=0,
            issued_at__lte=checked_at,
            expires_at__gt=checked_at,
            customer_side_effects=False,
            customer_write_operations=False,
        ).order_by("id")[:2]
    )
    if not admissions:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_MISSING_ACTIVE")
    if len(admissions) > 1:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_NOT_UNIQUE_ACTIVE")
    return admissions[0]


def _active_production_fetch_admission(
    *,
    organization_id: UUID,
    provider_binding_id: UUID,
    checked_at: datetime,
) -> SearchProviderAdmission:
    """Load the one bounded PUBLIC_READ grant for canonical SourceFetch.

    Search and SourceFetch remain independently admitted even when one binding
    implements both capabilities.  A production search therefore keeps its
    SEARCH_ONLY grant while a later independent fetch consumes this separate,
    explicitly bounded grant.
    """

    admissions = list(
        SearchProviderAdmission.objects.filter(
            organization_id=organization_id,
            provider_binding_id=provider_binding_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_scope="PUBLIC_READ",
            max_source_fetches__gte=1,
            max_source_fetches__lte=5,
            issued_at__lte=checked_at,
            expires_at__gt=checked_at,
            customer_side_effects=False,
            customer_write_operations=False,
        ).order_by("id")[:2]
    )
    if not admissions:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_MISSING_ACTIVE")
    if len(admissions) > 1:
        raise MarketResearchConflict("SEARCH_PROVIDER_ADMISSION_NOT_UNIQUE_ACTIVE")
    return admissions[0]


def _production_attempt_projection(attempt: SearchAttempt) -> dict[str, Any]:
    return {
        "attempt_ordinal": attempt.attempt_ordinal,
        "page_ordinal": attempt.page_ordinal,
        "provider_id": attempt.provider_id,
        "provider_version": attempt.provider_version,
        "query_hash": attempt.query_hash,
        "quota_window_id": str(attempt.quota_window_id),
        "request_cursor": attempt.request_cursor,
        "reservation_key": attempt.reservation_key,
        "reserved_at": attempt.reserved_at.isoformat(),
        "reserved_cost_micros": attempt.reserved_cost_micros,
        "search_run_id": str(attempt.search_run_id),
        "source_id": attempt.source_id,
        "source_policy_hash": attempt.source_policy_hash,
    }


@transaction.atomic
def _reserve_production_search_attempt(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
    operation_kind: str = SearchOperationKind.BUYER_EVIDENCE_SEARCH,
) -> tuple[SearchAttempt, SearchExecutionGrant]:
    """Internal no-socket compatibility primitive; public LIVE callers use dispatch."""

    if operation_kind not in SearchOperationKind.values:
        raise MarketResearchConflict("SEARCH_ATTEMPT_OPERATION_KIND_INVALID")
    organization_id = _set_live_shadow_organization_context(organization_id)
    now = _database_now()
    try:
        preliminary_run = SearchRun.objects.get(
            id=search_run_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SearchRun.DoesNotExist as error:
        raise MarketResearchScopeError("SearchRun is outside LIVE organization scope") from error
    if preliminary_run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2:
        raise MarketResearchConflict("ACCOUNT_DISCOVERY_V2_PRODUCTION_DISPATCH_NOT_ADMITTED")
    # The frozen V1 research scope is the run-level query for both operation
    # kinds; the operation discriminator lives on the attempt (operation_kind,
    # operation key prefix, execution contract, trigger) so a run never
    # silently changes contract while attempts stay exactly typed.
    if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
        operation_key = canonical_account_discovery_operation_key(
            search_run_id=preliminary_run.id,
            page_ordinal=page_ordinal,
            attempt_ordinal=attempt_ordinal,
        )
    else:
        operation_key = canonical_search_operation_key(
            search_run_id=preliminary_run.id,
            page_ordinal=page_ordinal,
            attempt_ordinal=attempt_ordinal,
        )
    existing = SearchAttempt.objects.filter(
        organization_id=organization_id,
        operation_key=operation_key,
    ).first()
    if existing is not None:
        if (
            existing.search_run_id != preliminary_run.id
            or existing.page_ordinal != page_ordinal
            or existing.attempt_ordinal != attempt_ordinal
            or existing.request_cursor != request_cursor
        ):
            raise MarketResearchConflict("SEARCH_OPERATION_KEY_CONFLICT")
        locked_attempt, locked_grant, *_locked_lineage = _locked_production_attempt(
            organization_id=organization_id,
            operation_key=operation_key,
        )
        return locked_attempt, locked_grant
    admission = _active_production_admission(
        organization_id=organization_id,
        provider_binding_id=preliminary_run.provider_binding_id,
        checked_at=now,
    )
    _lock_production_search_associations(
        organization_id=organization_id,
        search_run_id=preliminary_run.id,
        provider_admission_id=admission.id,
    )
    run = SearchRun.objects.select_for_update(of=("self",)).get(id=preliminary_run.id)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    # The association lock may have waited behind a concurrent pause/expiry
    # transaction. Re-read the authoritative clock only after every mutable
    # authorization row is locked, then validate the freshly loaded rows.
    now = _database_now()
    active_admission = _active_production_admission(
        organization_id=organization_id,
        provider_binding_id=run.provider_binding_id,
        checked_at=now,
    )
    if active_admission.id != admission.id:
        raise MarketResearchConflict("SEARCH_PRODUCTION_ADMISSION_DRIFTED")
    admission = SearchProviderAdmission.objects.get(id=active_admission.id)
    _assert_live_shadow_preflight(study, checked_at=now)
    if (
        run.status != SearchRunStatus.RUNNING
        or run.provider_binding_id != admission.provider_binding_id
        or admission.binding_fingerprint
        != search_provider_binding_fingerprint(run.provider_binding)
        or not admission.issued_at <= now < admission.expires_at
        or admission.max_source_fetches != 0
    ):
        raise MarketResearchConflict("SEARCH_PRODUCTION_ADMISSION_DRIFTED")
    existing = SearchAttempt.objects.filter(
        organization_id=organization_id,
        operation_key=operation_key,
    ).first()
    if existing is not None:
        if (
            existing.search_run_id == run.id
            and existing.page_ordinal == page_ordinal
            and existing.attempt_ordinal == attempt_ordinal
            and existing.request_cursor == request_cursor
            and existing.provider_admission_id == admission.id
        ):
            return existing, SearchExecutionGrant.objects.get(search_attempt=existing)
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_CONFLICT")
    if page_ordinal != run.page_count + 1:
        raise MarketResearchConflict("SEARCH_ATTEMPT_PAGE_ORDINAL_GAP")
    expected_cursor = run.initial_cursor if page_ordinal == 1 else run.output_cursor
    if request_cursor != expected_cursor:
        raise MarketResearchConflict("SEARCH_ATTEMPT_CURSOR_DISCONTINUITY")
    if SearchAttempt.objects.filter(
        search_run=run,
        page_ordinal=page_ordinal,
        status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
    ).exists():
        raise MarketResearchConflict("SEARCH_ATTEMPT_ALREADY_ACTIVE")

    quota_window_start = now.replace(second=0, microsecond=0)
    quota_window_end = quota_window_start + timedelta(minutes=1)
    quota, _ = LiveProviderQuotaWindow.objects.get_or_create(
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        provider_id=run.provider_id,
        provider_version=run.provider_version,
        source_id=run.source_id,
        source_policy_hash=run.source_policy_hash,
        window_start=quota_window_start,
        window_end=quota_window_end,
        defaults={
            "request_limit": admission.request_limit_per_minute,
            "cost_limit_micros": admission.cost_limit_micros_per_minute,
        },
    )
    quota = LiveProviderQuotaWindow.objects.select_for_update().get(id=quota.id)
    reserved_cost = admission.max_cost_micros_per_request
    if (
        quota.request_limit != admission.request_limit_per_minute
        or quota.cost_limit_micros != admission.cost_limit_micros_per_minute
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_LIMIT_CONFLICT")
    if quota.reserved_request_count + quota.consumed_request_count >= quota.request_limit:
        raise MarketResearchConflict("SEARCH_GLOBAL_REQUEST_QUOTA_EXHAUSTED")
    if (
        quota.reserved_cost_micros + quota.charged_cost_micros + reserved_cost
        > quota.cost_limit_micros
    ):
        raise MarketResearchConflict("SEARCH_GLOBAL_COST_QUOTA_EXHAUSTED")
    if study.reserved_cost_micros + study.charged_cost_micros + reserved_cost > (
        study.budget_limit_micros
    ):
        raise MarketResearchConflict("LIVE_SHADOW_STUDY_BUDGET_EXHAUSTED")
    reservation_expires_at = min(
        now + timedelta(seconds=admission.reservation_ttl_seconds),
        quota_window_end,
        admission.expires_at,
        study.expires_at,
    )
    if reservation_expires_at - now < _LIVE_SHADOW_MIN_DISPATCH_ISSUANCE_HEADROOM:
        raise MarketResearchConflict("SEARCH_RESERVATION_WINDOW_UNAVAILABLE")

    quota.reserved_request_count += 1
    quota.reserved_cost_micros += reserved_cost
    quota.full_clean()
    quota.save(update_fields=["reserved_request_count", "reserved_cost_micros", "updated_at"])
    study.reserved_cost_micros += reserved_cost
    study.full_clean()
    study.save(update_fields=["reserved_cost_micros", "updated_at"])

    attempt = SearchAttempt(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        search_run=run,
        quota_window=quota,
        reservation_key=operation_key,
        provider_admission=admission,
        operation_key=operation_key,
        operation_kind=operation_kind,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=request_cursor,
        query_hash=run.query_hash,
        provider_id=run.provider_id,
        provider_version=run.provider_version,
        source_id=run.source_id,
        source_policy_hash=run.source_policy_hash,
        reserved_cost_micros=reserved_cost,
        reserved_at=now,
        reservation_expires_at=reservation_expires_at,
        status=SearchAttemptStatus.RESERVED,
        customer_side_effects=False,
    )
    projection = _production_attempt_projection(attempt)
    request_nonce = provider_canonical_sha256(
        {
            "operation_key": operation_key,
            "reservation_projection_hash": canonical_sha256(projection),
            "search_attempt_ref": str(attempt.id),
        }
    )
    attempt.request_nonce = request_nonce
    attempt.reservation_document = {**projection, "request_nonce": request_nonce}
    attempt.reservation_hash = canonical_sha256(attempt.reservation_document)
    frozen_query = _validated_buyer_evidence_execution_query(
        query_document=run.query_document,
        query_contract_version=run.query_contract_version,
    )
    if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
        execution_request = LiveAccountDiscoveryExecutionRequestV1(
            search_attempt_ref=str(attempt.id),
            provider_binding_ref=str(run.provider_binding_id),
            request_nonce=request_nonce,
            provider_capabilities_hash=run.provider_binding.capability_hash,
            query_hash=run.query_hash,
            query=frozen_query,
        )
    else:
        execution_request = LiveSearchExecutionRequestV1(
            search_attempt_ref=str(attempt.id),
            provider_binding_ref=str(run.provider_binding_id),
            request_nonce=request_nonce,
            provider_capabilities_hash=run.provider_binding.capability_hash,
            query_hash=run.query_hash,
            query=frozen_query,
        )
    attempt.execution_request_document = execution_request.model_dump(mode="json")
    attempt.execution_request_hash = canonical_sha256(attempt.execution_request_document)
    _clean_save(attempt)

    capability_id = f"search-grant:{attempt.id}:v1"
    capability_document = {
        "capability_id": capability_id,
        "execution_request_hash": attempt.execution_request_hash,
        "expires_at": reservation_expires_at.isoformat(),
        "operation_key": operation_key,
        "organization_id": str(organization_id),
        "provider_admission_hash": admission.admission_hash,
        "search_attempt_id": str(attempt.id),
    }
    grant = _clean_save(
        SearchExecutionGrant(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=attempt.correlation_id,
            search_attempt=attempt,
            provider_admission=admission,
            operation_key=operation_key,
            capability_id=capability_id,
            capability_document=capability_document,
            capability_hash=canonical_sha256(capability_document),
            issued_at=now,
            expires_at=reservation_expires_at,
            status=SearchExecutionGrantStatus.ISSUED,
            customer_side_effects=False,
        )
    )
    return attempt, grant


def _reconciled_production_dispatch(
    *,
    attempt: SearchAttempt,
    grant: SearchExecutionGrant,
    ledger_worker_identity: str,
) -> ReservedProductionSearchDispatch | None:
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        # Terminal retry: the attempt already produced its frozen page
        # receipt, so the caller must not replay the broker sequence.  The
        # subsequent commit short-circuits idempotently on that receipt.
        if not SearchPageReceipt.objects.filter(search_attempt=attempt).exists():
            return None
        return ReservedProductionSearchDispatch(
            attempt=attempt,
            execution_grant=grant,
            dispatch_lease=None,
            state="ALREADY_COMMITTED",
        )
    # grant.consumed_by_worker 记录的是 broker START 写入的网络 worker
    # 身份（0012 growth_broker_start_network_dispatch_v2），与重试发起者的
    # ledger worker 身份是两种不同角色，恒不相等——「同一发起者重试」的
    # 权威判定由下方 audit 的 worker_identity 匹配完成，这里只确认
    # attempt 已进入 RUNNING 且 grant 已 CONSUMED。
    if not (
        attempt.status == SearchAttemptStatus.RUNNING
        and grant.status == SearchExecutionGrantStatus.CONSUMED
    ):
        return None
    consumed_scope = LiveShadowTenantScopeAudit.objects.filter(
        organization_id=attempt.organization_id,
        search_attempt_id=attempt.id,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
        worker_identity=ledger_worker_identity,
    ).exists()
    if not consumed_scope:
        raise MarketResearchConflict("LIVE_SHADOW_DISPATCH_RECONCILIATION_MISSING")
    return ReservedProductionSearchDispatch(
        attempt=attempt,
        execution_grant=grant,
        dispatch_lease=None,
        state="ALREADY_DISPATCHED",
    )


def _lock_existing_dispatch_reservation(
    *,
    organization_id: UUID,
    search_run_id: UUID | str,
    operation_key: str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
) -> (
    tuple[
        SearchAttempt,
        SearchExecutionGrant,
        SearchProviderAdmission,
        SearchRun,
        LiveShadowStudy,
        LiveProviderQuotaWindow,
    ]
    | None
):
    existing = SearchAttempt.objects.filter(
        organization_id=organization_id,
        operation_key=operation_key,
    ).first()
    if existing is None:
        return None
    if (
        str(existing.search_run_id) != str(search_run_id)
        or existing.page_ordinal != page_ordinal
        or existing.attempt_ordinal != attempt_ordinal
        or existing.request_cursor != request_cursor
        or existing.provider_admission_id is None
    ):
        raise MarketResearchConflict("SEARCH_OPERATION_KEY_CONFLICT")
    # One global order is shared with capability consumption:
    # associations -> quota -> Attempt -> Lease -> Grant/audit.
    _lock_production_search_associations(
        organization_id=organization_id,
        search_run_id=existing.search_run_id,
        provider_admission_id=existing.provider_admission_id,
    )
    admission = SearchProviderAdmission.objects.get(id=existing.provider_admission_id)
    run = SearchRun.objects.select_for_update(of=("self",)).get(id=existing.search_run_id)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    quota = LiveProviderQuotaWindow.objects.select_for_update().get(id=existing.quota_window_id)
    attempt = SearchAttempt.objects.select_for_update(of=("self",)).get(id=existing.id)
    grant = SearchExecutionGrant.objects.get(search_attempt_id=attempt.id)
    return attempt, grant, admission, run, study, quota


@transaction.atomic(durable=True)
def reserve_production_search_dispatch(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    page_ordinal: int,
    attempt_ordinal: int,
    request_cursor: str | None,
    ledger_worker_identity: str,
    dispatch_lease_ttl_seconds: int = 30,
    operation_kind: str = SearchOperationKind.BUYER_EVIDENCE_SEARCH,
) -> ReservedProductionSearchDispatch:
    """Commit reservation, one-time grant and initial exact lease as one unit.

    This is an independent control-plane issuer boundary. ``durable=True``
    rejects nesting so neither the raw token nor the return object can escape
    before the database commit succeeds. Ledger/network roles cannot call it.
    ``operation_kind`` freezes the exact operation contract on the attempt.
    """

    if operation_kind not in SearchOperationKind.values:
        raise MarketResearchConflict("SEARCH_ATTEMPT_OPERATION_KIND_INVALID")
    _assert_tenant_capability_control_plane_identity()
    ledger_worker_identity = _validated_ledger_identifier(
        ledger_worker_identity,
        error_code="LIVE_SHADOW_TENANT_WORKER_IDENTITY_INVALID",
        max_length=128,
    )
    organization_id = _set_live_shadow_organization_context(organization_id)
    operation_key = (
        canonical_account_discovery_operation_key(
            search_run_id=search_run_id,
            page_ordinal=page_ordinal,
            attempt_ordinal=attempt_ordinal,
        )
        if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
        else canonical_search_operation_key(
            search_run_id=search_run_id,
            page_ordinal=page_ordinal,
            attempt_ordinal=attempt_ordinal,
        )
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_acquire_search_reservation_lock_v2(%s, %s, %s, %s, %s)",
            [
                organization_id,
                search_run_id,
                operation_key,
                page_ordinal,
                attempt_ordinal,
            ],
        )
    existing = _lock_existing_dispatch_reservation(
        organization_id=organization_id,
        search_run_id=search_run_id,
        operation_key=operation_key,
        page_ordinal=page_ordinal,
        attempt_ordinal=attempt_ordinal,
        request_cursor=request_cursor,
    )
    if existing is None:
        attempt, grant = _reserve_production_search_attempt(
            organization_id=organization_id,
            search_run_id=search_run_id,
            page_ordinal=page_ordinal,
            attempt_ordinal=attempt_ordinal,
            request_cursor=request_cursor,
            operation_kind=operation_kind,
        )
    else:
        attempt, grant, _admission, _run, _study, _quota = existing
    reconciled = _reconciled_production_dispatch(
        attempt=attempt,
        grant=grant,
        ledger_worker_identity=ledger_worker_identity,
    )
    if reconciled is not None:
        return reconciled
    if (
        attempt.status != SearchAttemptStatus.RESERVED
        or grant.status != SearchExecutionGrantStatus.ISSUED
    ):
        raise MarketResearchConflict("LIVE_SHADOW_DISPATCH_RECONCILIATION_REQUIRED")

    locked = _lock_existing_dispatch_reservation(
        organization_id=attempt.organization_id,
        search_run_id=attempt.search_run_id,
        operation_key=attempt.operation_key,
        page_ordinal=attempt.page_ordinal,
        attempt_ordinal=attempt.attempt_ordinal,
        request_cursor=attempt.request_cursor,
    )
    if locked is None:  # pragma: no cover - row is owned by this transaction
        raise MarketResearchConflict("LIVE_SHADOW_DISPATCH_RESERVATION_DISAPPEARED")
    attempt, grant, admission, run, study, _quota = locked
    checked_at = _database_now()
    active_admission = _active_production_admission(
        organization_id=attempt.organization_id,
        provider_binding_id=run.provider_binding_id,
        checked_at=checked_at,
    )
    _assert_live_shadow_preflight(study, checked_at=checked_at)
    if (
        active_admission.id != admission.id
        or run.status != SearchRunStatus.RUNNING
        or attempt.status != SearchAttemptStatus.RESERVED
        or grant.status != SearchExecutionGrantStatus.ISSUED
        or not admission.issued_at <= checked_at < admission.expires_at
    ):
        raise MarketResearchConflict("SEARCH_PRODUCTION_ADMISSION_DRIFTED")
    try:
        dispatch_lease = issue_live_shadow_tenant_access_lease(
            organization_id=attempt.organization_id,
            worker_identity=ledger_worker_identity,
            purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
            operation_ref=attempt.operation_key,
            operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
            search_attempt_id=attempt.id,
            ttl_seconds=dispatch_lease_ttl_seconds,
            _rotate_active_unconsumed=True,
        )
    except MarketResearchConflict as error:
        if str(error) not in {
            "LIVE_SHADOW_TENANT_OPERATION_PHASE_ALREADY_CONSUMED",
            "LIVE_SHADOW_TENANT_OPERATION_PHASE_STATE_INVALID",
        }:
            raise
        locked = _lock_existing_dispatch_reservation(
            organization_id=attempt.organization_id,
            search_run_id=attempt.search_run_id,
            operation_key=attempt.operation_key,
            page_ordinal=attempt.page_ordinal,
            attempt_ordinal=attempt.attempt_ordinal,
            request_cursor=attempt.request_cursor,
        )
        if locked is None:  # pragma: no cover - immutable ledger row
            raise
        attempt, grant, *_locked_lineage = locked
        reconciled = _reconciled_production_dispatch(
            attempt=attempt,
            grant=grant,
            ledger_worker_identity=ledger_worker_identity,
        )
        if reconciled is None:
            # 在途 dispatch 窗口：BEGIN scope 已提交（lease 已被 consume）但
            # broker START 尚未落账（attempt 仍 RESERVED）。此时既不能旋转
            # 旧 lease（dispatch 可能正在使用它）也不能裁决为已 dispatch；
            # 抛专门的冲突码，调用方幂等重试直到 START 收敛。
            if attempt.status == SearchAttemptStatus.RESERVED and (
                grant.status == SearchExecutionGrantStatus.ISSUED
            ):
                raise MarketResearchConflict("LIVE_SHADOW_DISPATCH_IN_FLIGHT") from None
            raise
        return reconciled
    return ReservedProductionSearchDispatch(
        attempt=attempt,
        execution_grant=grant,
        dispatch_lease=dispatch_lease,
        state="LEASE_ISSUED",
    )


def _locked_production_attempt(
    *,
    organization_id: UUID,
    operation_key: str,
) -> tuple[
    SearchAttempt,
    SearchExecutionGrant,
    SearchProviderAdmission,
    SearchRun,
    LiveShadowStudy,
    LiveProviderQuotaWindow,
]:
    try:
        preliminary = SearchAttempt.objects.get(
            organization_id=organization_id,
            operation_key=operation_key,
        )
    except SearchAttempt.DoesNotExist as error:
        raise MarketResearchScopeError(
            "SearchAttempt is outside LIVE organization scope"
        ) from error
    if preliminary.provider_admission_id is None:
        raise MarketResearchConflict("SEARCH_ATTEMPT_NOT_PRODUCTION_SHAPE")
    _lock_production_search_associations(
        organization_id=organization_id,
        search_run_id=preliminary.search_run_id,
        provider_admission_id=preliminary.provider_admission_id,
    )
    admission = SearchProviderAdmission.objects.get(id=preliminary.provider_admission_id)
    run = SearchRun.objects.select_for_update(of=("self",)).get(id=preliminary.search_run_id)
    study = _bound_study_queryset().select_for_update(of=("self",)).get(id=run.study_id)
    quota = LiveProviderQuotaWindow.objects.select_for_update().get(id=preliminary.quota_window_id)
    attempt = SearchAttempt.objects.select_for_update(of=("self",)).get(id=preliminary.id)
    grant = SearchExecutionGrant.objects.select_for_update(of=("self",)).get(search_attempt=attempt)
    attempt.search_run = run
    attempt.quota_window = quota
    attempt.provider_admission = admission
    grant.search_attempt = attempt
    grant.provider_admission = admission
    return attempt, grant, admission, run, study, quota


def begin_production_search_attempt(
    *,
    organization_id: UUID | str,
    operation_key: str,
    network_worker_identity: str,
) -> tuple[SearchAttempt, SearchExecutionGrant]:
    del organization_id, operation_key, network_worker_identity
    raise MarketResearchConflict("LEGACY_PRODUCTION_SEARCH_START_DISABLED_USE_V2")


@transaction.atomic
def fail_production_search_attempt(
    *,
    organization_id: UUID | str,
    operation_key: str,
    status: str,
    error_code: str,
) -> SearchAttempt:
    if status not in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
    }:
        raise MarketResearchConflict("SEARCH_ATTEMPT_FAILURE_STATUS_INVALID")
    error_code = _validated_reason_code(
        error_code,
        error_code="SEARCH_ATTEMPT_FAILURE_CODE_INVALID",
    )
    organization_id = _set_live_shadow_organization_context(organization_id)
    attempt, grant, _admission, _run, study, quota = _locked_production_attempt(
        organization_id=organization_id,
        operation_key=operation_key,
    )
    if attempt.status == status and attempt.error_code == error_code:
        return attempt
    if (
        attempt.status != SearchAttemptStatus.RUNNING
        or grant.status != SearchExecutionGrantStatus.CONSUMED
        or grant.consumed_at is None
    ):
        raise MarketResearchConflict("SEARCH_ATTEMPT_NOT_RUNNING")
    if (
        quota.reserved_request_count < 1
        or quota.reserved_cost_micros < attempt.reserved_cost_micros
        or study.reserved_cost_micros < attempt.reserved_cost_micros
    ):
        raise MarketResearchConflict("SEARCH_QUOTA_LEDGER_INCONSISTENT")
    now = _database_now()
    charge = attempt.reserved_cost_micros
    quota.reserved_request_count -= 1
    quota.reserved_cost_micros -= charge
    quota.consumed_request_count += 1
    quota.charged_cost_micros += charge
    study.reserved_cost_micros -= charge
    study.charged_cost_micros += charge
    quota.full_clean()
    study.full_clean()
    quota.save(
        update_fields=[
            "reserved_request_count",
            "consumed_request_count",
            "reserved_cost_micros",
            "charged_cost_micros",
            "updated_at",
        ]
    )
    study.save(update_fields=["reserved_cost_micros", "charged_cost_micros", "updated_at"])
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = now
    attempt.ledger_completed_at = now
    attempt.charged_cost_micros = charge
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "status",
            "error_code",
            "completed_at",
            "ledger_completed_at",
            "charged_cost_micros",
            "updated_at",
        ]
    )
    return attempt


@transaction.atomic
def finalize_production_search_round(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    error_code: str,
) -> tuple[SearchRun, LiveShadowStrategyDecision]:
    """Finalize a bounded no-socket round and persist its deterministic decision."""

    # 空串表示成功 finalize（与 ``complete_search_run`` 同一约定：非空
    # error_code 才代表失败）；仅非空时按 reason code 校验。
    if error_code:
        error_code = _validated_reason_code(
            error_code,
            error_code="SEARCH_RUN_ERROR_CODE_INVALID",
        )
    organization_id = _set_live_shadow_organization_context(organization_id)
    now = _database_now()
    run = _get_scoped(SearchRun, organization_id=organization_id, object_id=search_run_id)
    if SearchAttempt.objects.filter(
        search_run=run,
        operation_key__isnull=False,
        status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
    ).exists():
        raise MarketResearchConflict("SEARCH_RUN_HAS_ACTIVE_ATTEMPT")
    run = complete_search_run(
        organization_id=organization_id,
        search_run_id=run.id,
        completed_at=now,
        error_code=error_code,
    )
    terminal = SearchAttempt.objects.filter(
        search_run=run,
        operation_key__isnull=False,
        status__in=[SearchAttemptStatus.FAILED_TERMINAL, SearchAttemptStatus.AMBIGUOUS],
    ).exists()
    action = LiveShadowStrategyAction.STOP if terminal else LiveShadowStrategyAction.INCONCLUSIVE
    reasons = (
        ["LIVE_NETWORK_ATTEMPT_TERMINAL_OR_AMBIGUOUS"]
        if terminal
        else ["SEARCH_ATTEMPTS_EXHAUSTED"]
    )
    decision = record_live_shadow_strategy_decision(
        organization_id=organization_id,
        search_run_id=run.id,
        action=action,
        reason_codes=reasons,
        decision_input_document={
            "active_buyer_signal_count": 0,
            "duplicate_candidate_count": 0,
            "evidence_gap_count": 0,
            "new_candidate_count": 0,
            "provider_has_more": False,
            "query_strategy_hash": run.query_strategy_hash,
            "verified_direct_account_count": 0,
        },
        evaluated_at=now,
    )
    return run, decision


__all__ = [
    "EvidenceAuthorizationBasis",
    "MarketResearchConflict",
    "MarketResearchLedgerError",
    "MarketResearchQualificationError",
    "MarketResearchScopeError",
    "SourceAccessMethod",
    "IssuedLiveShadowTenantAccessLease",
    "ReservedProductionSearchDispatch",
    "begin_live_shadow_tenant_scope",
    "begin_search_attempt_network",
    "canonical_search_operation_key",
    "cancel_search_attempt_without_network",
    "commit_search_page_receipt",
    "complete_search_run",
    "create_live_shadow_study",
    "create_search_provider_binding",
    "derive_shadow_qualification",
    "evaluate_shadow_qualification",
    "fail_search_attempt",
    "fail_production_search_attempt",
    "finalize_production_search_round",
    "issue_search_provider_admission",
    "issue_live_shadow_tenant_access_lease",
    "load_frozen_search_execution_request",
    "live_shadow_organization_scope",
    "record_buyer_signal",
    "record_candidate_observation",
    "record_live_shadow_strategy_decision",
    "record_search_page",
    "record_source_evidence_snapshot",
    "resolve_legal_entity",
    "reserve_search_attempt",
    "reserve_production_search_dispatch",
    "revoke_live_shadow_tenant_access_lease",
    "start_production_search_run",
    "start_search_run",
]


@transaction.atomic
def record_downstream_match(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    verdict: str,
    rationale: str,
    model: str,
    model_version: str,
    prompt_version: str,
    input_refs: Sequence[str],
    produced_at: datetime,
    receipt_hash: str,
) -> DownstreamMatchReceipt:
    """Persist a model-judged downstream classification receipt.

    The verdict is closed-validated via the pure deterministic module (a model
    judgment is evidence, never a fact); the candidate is organization-scoped;
    the receipt is read-only with zero customer side effects.  The target-account
    decision is derived later by the deterministic three-AND gate, never by the
    model itself.
    """
    verdict_value = parse_downstream_verdict(verdict).value
    if produced_at.tzinfo is None:
        raise MarketResearchQualificationError("DOWNSTREAM_MATCH_TIME_MUST_BE_AWARE")
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    receipt = DownstreamMatchReceipt(
        organization_id=organization_id,
        candidate_observation=candidate,
        verdict=verdict_value,
        rationale=rationale,
        model=model,
        model_version=model_version,
        prompt_version=prompt_version,
        input_refs=list(input_refs),
        produced_at=produced_at.astimezone(UTC),
        receipt_hash=receipt_hash,
    )
    receipt.full_clean()
    receipt.save()
    return receipt


@transaction.atomic
def evaluate_downstream_target_account(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    verdict: str,
    rationale: str,
    model: str,
    model_version: str,
    prompt_version: str,
    input_refs: Sequence[str],
    produced_at: datetime,
    receipt_hash: str,
    entity_outcome: GateOutcome,
    reachable_outcome: GateOutcome,
) -> tuple[DownstreamMatchReceipt, TargetAccountDecision, tuple[str, ...]]:
    """Persist a downstream-match receipt and derive the deterministic target decision.

    This ties the model-judged downstream receipt to the three-AND gate.  The
    entity / reachable outcomes must be derived deterministically by the
    evidence layer (website attribution / B2B directory record); until that
    evidence is committed, callers pass UNKNOWN and the
    decision fails closed to UNKNOWN.  The model verdict never fabricates a PASS.
    """
    receipt = record_downstream_match(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        verdict=verdict,
        rationale=rationale,
        model=model,
        model_version=model_version,
        prompt_version=prompt_version,
        input_refs=input_refs,
        produced_at=produced_at,
        receipt_hash=receipt_hash,
    )
    downstream_outcome = downstream_outcome_from_verdict(parse_downstream_verdict(receipt.verdict))
    decision, reason_codes = derive_target_decision(
        entity=entity_outcome,
        downstream=downstream_outcome,
        reachable=reachable_outcome,
    )
    return receipt, decision, reason_codes


@transaction.atomic
def record_b2b_directory_evidence(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    platform: str,
    company_name: str,
    industry_tags: Sequence[str],
    public_contact: Sequence[dict],
    profile_url: str,
    fetched_at: datetime,
    source_hash: str,
    removed_contact_count: int = 0,
) -> B2bDirectoryEvidence:
    """Persist a redacted public B2B directory evidence snapshot.

    personal_data_present is always False (fail-closed): only public corporate
    channels (company landline / address / website) are retained; any removed
    personal contact counts are recorded in removed_contact_count.
    """
    if fetched_at.tzinfo is None:
        raise MarketResearchQualificationError("B2B_EVIDENCE_TIME_MUST_BE_AWARE")
    if platform not in B2bDirectoryPlatform.values:
        raise MarketResearchQualificationError("INVALID_B2B_DIRECTORY_PLATFORM")
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    evidence = B2bDirectoryEvidence(
        organization_id=organization_id,
        candidate_observation=candidate,
        platform=platform,
        company_name=company_name,
        industry_tags=list(industry_tags),
        public_contact=list(public_contact),
        profile_url=profile_url,
        fetched_at=fetched_at.astimezone(UTC),
        source_hash=source_hash,
        removed_contact_count=removed_contact_count,
    )
    evidence.full_clean()
    evidence.save()
    return evidence


@transaction.atomic
def record_website_attribution_evidence(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    official_domain: str,
    attribution_basis: str,
    product_lines: Sequence[str],
    public_channels: Sequence[dict],
    fetched_at: datetime,
    source_hash: str,
    removed_contact_count: int = 0,
) -> WebsiteAttributionEvidence:
    """Persist a website-attribution evidence snapshot (official-domain + corporate channels)."""
    if fetched_at.tzinfo is None:
        raise MarketResearchQualificationError("WEBSITE_EVIDENCE_TIME_MUST_BE_AWARE")
    if attribution_basis not in WebsiteAttributionBasis.values:
        raise MarketResearchQualificationError("INVALID_WEBSITE_ATTRIBUTION_BASIS")
    candidate = _get_scoped(
        SearchCandidateObservation,
        organization_id=organization_id,
        object_id=candidate_observation_id,
    )
    evidence = WebsiteAttributionEvidence(
        organization_id=organization_id,
        candidate_observation=candidate,
        official_domain=official_domain,
        attribution_basis=attribution_basis,
        product_lines=list(product_lines),
        public_channels=list(public_channels),
        fetched_at=fetched_at.astimezone(UTC),
        source_hash=source_hash,
        removed_contact_count=removed_contact_count,
    )
    evidence.full_clean()
    evidence.save()
    return evidence


@transaction.atomic
def record_b2b_directory_evidence_from_page(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    platform: str,
    company_name: str,
    page_text: str,
    profile_url: str,
    fetched_at: datetime,
    source_hash: str,
) -> B2bDirectoryEvidence:
    """Parse a fetched public B2B page and persist redacted canonical evidence.

    Ties parse (industry tags + corporate channels) -> personal-data redaction ->
    record_b2b_directory_evidence.  The HTTP GET itself lives in the fetch
    adapter (b2b_directory_fetch.fetch_public_page) behind the Network gate.
    """
    parsed = parse_b2b_directory_page(page_text, company_name=company_name)
    return record_b2b_directory_evidence(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        platform=platform,
        company_name=company_name,
        industry_tags=parsed.industry_tags,
        public_contact=parsed.public_contact,
        profile_url=profile_url,
        fetched_at=fetched_at,
        source_hash=source_hash,
        removed_contact_count=parsed.removed_contact_count,
    )


def read_committed_downstream_target_result(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> (
    tuple[B2bDirectoryEvidence, DownstreamMatchReceipt, TargetAccountDecision, tuple[str, ...]]
    | None
):
    """Return the already-committed downstream-target chain result, or None.

    Temporal executes activities at-least-once: a committed attempt may be
    re-delivered after the Worker loses the response.  The deterministic chain
    commits its B2B evidence and match receipt in one transaction, so the
    presence of the receipt is the linearization signal; this read recomputes
    the three-AND decision from the committed rows without re-writing them.
    """
    receipt = (
        DownstreamMatchReceipt.objects.filter(
            organization_id=organization_id,
            candidate_observation_id=candidate_observation_id,
        )
        .order_by("-produced_at", "-id")
        .first()
    )
    if receipt is None:
        return None
    evidence = (
        B2bDirectoryEvidence.objects.filter(
            organization_id=organization_id,
            candidate_observation_id=candidate_observation_id,
        )
        .order_by("-fetched_at", "-id")
        .first()
    )
    if evidence is None:
        # Inconsistent partial state (receipt without evidence) cannot happen
        # under the chain's single transaction; fail through to the create path.
        return None
    entity_outcome = GateOutcome.PASS if evidence.company_name else GateOutcome.UNKNOWN
    reachable_outcome = GateOutcome.PASS if evidence.public_contact else GateOutcome.FAIL
    downstream_outcome = downstream_outcome_from_verdict(parse_downstream_verdict(receipt.verdict))
    decision, reason_codes = derive_target_decision(
        entity=entity_outcome,
        downstream=downstream_outcome,
        reachable=reachable_outcome,
    )
    return evidence, receipt, decision, reason_codes


@transaction.atomic
def run_downstream_target_chain(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    platform: str,
    company_name: str,
    page_text: str,
    profile_url: str,
    fetched_at: datetime,
    source_hash: str,
    verdict: str,
    rationale: str,
    model: str,
    model_version: str,
    prompt_version: str,
    receipt_hash: str,
) -> tuple[B2bDirectoryEvidence, DownstreamMatchReceipt, TargetAccountDecision, tuple[str, ...]]:
    """Run the full downstream-target chain for one candidate.

    page_text is fetched by the network adapter (fetch_public_page) and injected;
    verdict is produced by the agent adapter (generate_downstream_match) and
    injected.  entity / reachable outcomes are derived deterministically from the
    committed B2B evidence: a directory record = entity PASS, non-empty corporate
    channels = reachable PASS.  Then the three-AND gate runs.
    """
    evidence = record_b2b_directory_evidence_from_page(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        platform=platform,
        company_name=company_name,
        page_text=page_text,
        profile_url=profile_url,
        fetched_at=fetched_at,
        source_hash=source_hash,
    )
    entity_outcome = GateOutcome.PASS if evidence.company_name else GateOutcome.UNKNOWN
    reachable_outcome = GateOutcome.PASS if evidence.public_contact else GateOutcome.FAIL
    receipt, decision, reason_codes = evaluate_downstream_target_account(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        verdict=verdict,
        rationale=rationale,
        model=model,
        model_version=model_version,
        prompt_version=prompt_version,
        input_refs=[evidence.profile_url],
        produced_at=fetched_at,
        receipt_hash=receipt_hash,
        entity_outcome=entity_outcome,
        reachable_outcome=reachable_outcome,
    )
    return evidence, receipt, decision, reason_codes


@transaction.atomic
def run_downstream_target_chain_from_fetched(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    platform: str,
    company_name: str,
    profile_url: str,
    source_hash: str,
    industry_tags: Sequence[str],
    public_contact: Sequence[dict],
    removed_contact_count: int,
    fetched_at: datetime,
    verdict: str,
    rationale: str,
    model: str,
    model_version: str,
    prompt_version: str,
    receipt_hash: str,
) -> tuple[B2bDirectoryEvidence, DownstreamMatchReceipt, TargetAccountDecision, tuple[str, ...]]:
    """Persist the deterministic gate from already-fetched + already-judged inputs.

    Unlike ``run_downstream_target_chain`` (which parses an injected page text),
    this path consumes the structured fetch result produced by the fetch Activity,
    so the page is parsed exactly once in the Workflow and never re-parsed here.
    """
    evidence = record_b2b_directory_evidence(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        platform=platform,
        company_name=company_name,
        industry_tags=industry_tags,
        public_contact=public_contact,
        profile_url=profile_url,
        fetched_at=fetched_at,
        source_hash=source_hash,
        removed_contact_count=removed_contact_count,
    )
    entity_outcome = GateOutcome.PASS if evidence.company_name else GateOutcome.UNKNOWN
    reachable_outcome = GateOutcome.PASS if evidence.public_contact else GateOutcome.FAIL
    receipt, decision, reason_codes = evaluate_downstream_target_account(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        verdict=verdict,
        rationale=rationale,
        model=model,
        model_version=model_version,
        prompt_version=prompt_version,
        input_refs=[evidence.profile_url],
        produced_at=fetched_at,
        receipt_hash=receipt_hash,
        entity_outcome=entity_outcome,
        reachable_outcome=reachable_outcome,
    )
    return evidence, receipt, decision, reason_codes


@transaction.atomic
def record_research_source_admission(
    *,
    organization_id: UUID | str,
    proposal: object,
    admitted_at: datetime | None = None,
) -> ResearchSourceAdmission:
    """持久化一条经确定性准入的来源提案（发掘/维护）。

    调用方必须先通过 admit_research_source_proposal 确定性准入（重复/越界 fail-closed），
    本服务只落账已准入提案（幂等：同一 organization + proposed_source_id 重复落账返回既有）。
    只读、客户侧副作用为 0。
    """
    from providers.contracts import canonical_sha256

    resolved_at = (admitted_at or timezone.now()).astimezone(UTC)
    admission_hash = canonical_sha256(proposal)
    existing = ResearchSourceAdmission.objects.filter(
        organization_id=organization_id,
        proposed_source_id=proposal.proposed_source_id,
    ).first()
    if existing is not None:
        if existing.admission_hash != admission_hash:
            raise MarketResearchConflict("RESEARCH_SOURCE_ADMISSION_HASH_CONFLICT")
        return existing
    admission = ResearchSourceAdmission(
        organization_id=organization_id,
        proposed_source_id=proposal.proposed_source_id,
        display_name=proposal.display_name,
        source_type=proposal.source_type.value,
        source_types=[proposal.source_type.value],
        access_method=proposal.access_method.value,
        provider_id="",
        industries=list(proposal.industries),
        regions=list(proposal.regions),
        terms_uri=proposal.terms_uri,
        justification=proposal.justification,
        admission_hash=admission_hash,
        admitted_at=resolved_at,
    )
    admission.full_clean()
    admission.save()
    return admission


def _research_source_provider_registration(
    *,
    provider_id: str,
    provider_registry_snapshot: ProviderRegistrySnapshot,
    provider_version: str | None,
) -> ProviderRegistrationRecord:
    """Fail-closed authority check for binding an admitted source to a provider.

    A source admission becomes executable only when the platform binds it to a
    provider slot that already exists in a sealed LIVE Shadow registry.  The
    registry snapshot is the in-memory trust root: it must be sealed, read-only,
    LIVE, and hash-consistent with the exact registry that produced it.
    """

    if type(provider_registry_snapshot) is not ProviderRegistrySnapshot:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_REGISTRY_INVALID")
    if not provider_registry_snapshot.sealed:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_REGISTRY_UNSEALED")
    if (
        provider_registry_snapshot.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
        or provider_registry_snapshot.execution_mode.value != ExecutionMode.LIVE
        or provider_registry_snapshot.live_send_enabled
    ):
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_REGISTRY_SCOPE_INVALID")
    registry_document = {
        "execution_mode": provider_registry_snapshot.execution_mode.value,
        "live_send_enabled": provider_registry_snapshot.live_send_enabled,
        "sealed": provider_registry_snapshot.sealed,
        "registrations": [
            item.model_dump(mode="json") for item in provider_registry_snapshot.registrations
        ],
        "registry_purpose": provider_registry_snapshot.registry_purpose.value,
        "source_policy_set_hash": provider_registry_snapshot.source_policy_set_hash,
        "source_fetch_policy_set_hash": (provider_registry_snapshot.source_fetch_policy_set_hash),
        "source_fetch_admission_set_hash": (
            provider_registry_snapshot.source_fetch_admission_set_hash
        ),
        "network_policy_hash": provider_registry_snapshot.network_policy_hash,
    }
    if provider_canonical_sha256(registry_document) != provider_registry_snapshot.content_hash:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_REGISTRY_HASH_MISMATCH")
    matches = [
        item for item in provider_registry_snapshot.registrations if item.provider_id == provider_id
    ]
    if not matches:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_NOT_REGISTERED")
    if len(matches) != 1:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_REGISTRATION_AMBIGUOUS")
    registration = matches[0]
    if registration.provider_kind is not ProviderKind.SEARCH:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_KIND_MISMATCH")
    if provider_version is not None:
        provider_version = _validated_ledger_identifier(
            provider_version,
            error_code="RESEARCH_SOURCE_PROVIDER_VERSION_INVALID",
        )
        if registration.provider_version != provider_version:
            raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_VERSION_MISMATCH")
    return registration


@transaction.atomic
def bind_research_source_provider(
    *,
    organization_id: UUID | str,
    proposed_source_id: str,
    provider_id: str,
    provider_registry_snapshot: ProviderRegistrySnapshot,
    provider_version: str | None = None,
) -> ResearchSourceAdmission:
    """Bind one admitted source to an already-deployed Provider id.

    Source admission alone never makes a source executable.  This platform-only
    binding step is the minimal gateway between the ledger and the source
    directory loader: only rows with a non-empty ``provider_id`` are projected
    into the executable tenant directory.

    The target provider must already be present in the supplied sealed LIVE
    Shadow registry snapshot; arbitrary free-form provider ids are rejected.
    """

    provider_id = _validated_ledger_identifier(
        provider_id,
        error_code="RESEARCH_SOURCE_PROVIDER_ID_INVALID",
    )
    _research_source_provider_registration(
        provider_id=provider_id,
        provider_registry_snapshot=provider_registry_snapshot,
        provider_version=provider_version,
    )
    admission = ResearchSourceAdmission.objects.select_for_update().get(
        organization_id=organization_id,
        proposed_source_id=proposed_source_id,
    )
    if admission.provider_id and admission.provider_id != provider_id:
        raise MarketResearchConflict("RESEARCH_SOURCE_PROVIDER_ALREADY_BOUND")
    admission.provider_id = provider_id
    admission.full_clean()
    admission.save(update_fields=["provider_id", "updated_at"])
    return admission
