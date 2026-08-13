"""Controlled Catalog preview for one canonical private-review case.

This lane is deliberately parallel to Campaign/Journey.  It consumes the
immutable Study-bound research-review projection and a separate Mandate page
authority, then creates only a private Catalog preview ledger.  It never
creates or authorizes a Campaign, Journey, Channel, Message, DeliveryAttempt,
buyer label, or customer-side action.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1,
    CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
    CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1,
    CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
    ControlledPrivatePageAuthorityV1,
    assert_controlled_private_page_mandate_limits_v1,
    resolve_controlled_private_page_authority_v1,
)
from providers.contracts import (
    ControlledPrivatePageCreateRequestV1,
    ControlledPrivatePageProvider,
    ControlledPrivatePageVersionResultV1,
    PageCapabilities,
    PageModule,
    PageValidationResult,
    ProviderKind,
    PublishedPage,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import PageStatus as ProviderPageStatus
from team_runtime.models import (
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .canonical_account_supplements import (
    CanonicalAccountSupplementError,
    CanonicalSupplementEvidenceReviewProjectionV1,
    CanonicalSupplementResearchReviewProjectionV1,
    project_canonical_supplement_evidence_review,
    project_canonical_supplement_research_review,
)
from .models import (
    CanonicalAccountQualificationSupplement,
    ControlledPrivatePageAdmissionClass,
    ControlledPrivatePageCase,
    ControlledPrivatePageDisableOutbox,
    ControlledPrivatePageDisableStatus,
    ControlledPrivatePagePreviewVersion,
    PageStatus,
)
from .preparation_services import _audit_content

if TYPE_CHECKING:
    from .controlled_private_page_content_services import (
        AcceptedControlledPrivatePageContentPlanV1,
    )

CONTROLLED_PRIVATE_PAGE_CASE_SCHEMA_V1 = "showra.growth.controlled-private-page-case.v1"
CONTROLLED_PRIVATE_PAGE_OPERATION_V1 = "CONTROLLED_PRIVATE_PAGE_MATERIALIZE_V1"
CONTROLLED_PRIVATE_PAGE_MODULE_KEY_V1 = "research-review"
CONTROLLED_PRIVATE_PAGE_LEASE = timedelta(minutes=10)
CONTROLLED_PRIVATE_PAGE_DISABLE_LEASE = timedelta(minutes=10)
CONTROLLED_PRIVATE_PAGE_MAX_VALIDITY = timedelta(days=30)
CONTROLLED_PRIVATE_PAGE_MIN_VALIDITY = timedelta(hours=1)
CONTROLLED_PRIVATE_PAGE_CLOCK_SKEW = timedelta(minutes=5)
CONTROLLED_PRIVATE_PAGE_RESEARCH_DISCLOSURE_ZH = (
    "产品仅为候选方案，应用适配尚未确认。必须基于客户泵体、介质、图纸与寿命要求"
    "完成工程评审；本页不构成真实买家判断、联系或发送授权。"
)
CONTROLLED_PRIVATE_PAGE_EVIDENCE_DISCLOSURE_ZH = (
    "产品仅为候选方案；企业账户类型、应用技术适配与排除项均尚未核实。必须基于"
    "官方企业资料以及客户泵体、介质、图纸与寿命要求继续评审；本页不构成真实买家"
    "判断、联系、交互或发送授权。"
)
# Backward-compatible name for existing strict research-review callers.
CONTROLLED_PRIVATE_PAGE_DISCLOSURE_ZH = CONTROLLED_PRIVATE_PAGE_RESEARCH_DISCLOSURE_ZH

PrivatePageReviewProjectionV1 = (
    CanonicalSupplementResearchReviewProjectionV1 | CanonicalSupplementEvidenceReviewProjectionV1
)

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_CONTROLLED_PREVIEW_REF = re.compile(r"^/s/[A-Za-z0-9_-]{20,200}$")
_DISABLE_REASONS = frozenset(
    {
        "MANDATE_PAUSED",
        "MANDATE_REVOKED",
        "PAGE_EXPIRED",
        "PROVIDER_RECONCILIATION",
        "RUNTIME_STOPPED",
        "OPERATOR_DISABLED",
    }
)


class ControlledPrivatePageError(ValueError):
    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        provider_call_count: int = 0,
    ) -> None:
        self.reason_code = reason_code
        self.provider_call_count = provider_call_count
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise ControlledPrivatePageError(reason_code, message)


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageCaseResult:
    case_id: UUID
    case_content_hash: str
    qualification_projection_hash: str
    admission_class: str
    six_gate_outcome: str
    created: bool


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageMaterializationResult:
    case_id: UUID
    preview_version_id: UUID
    provider_page_version_ref: str
    content_ref: str
    content_hash: str
    status: str
    public_access: bool
    delivery_authorization: str
    buyer_label_authorization: str
    customer_side_effects: bool
    created: bool


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageDisableResult:
    preview_version_id: UUID
    outbox_id: UUID
    local_status: str
    provider_disabled: bool


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageOrphanReconciliationResult:
    case_id: UUID
    provider_page_version_ref: str
    provider_disabled: bool


def _uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_INPUT_INVALID",
            f"{field_name} must be a UUID",
        ) from exc


def _authority_for_mandate(mandate) -> ControlledPrivatePageAuthorityV1:
    try:
        authority = resolve_controlled_private_page_authority_v1(mandate.portfolio_scope)
        if authority is None:
            raise ValueError("page authority is absent")
        assert_controlled_private_page_mandate_limits_v1(
            authority,
            allowed_regions=mandate.allowed_regions,
            allowed_account_types=mandate.allowed_account_types,
            allowed_channels=mandate.allowed_channels,
            daily_delivery_limit=mandate.daily_delivery_limit,
            total_budget=mandate.total_budget,
            max_followups=mandate.max_followups,
            allowed_claim_policy=mandate.allowed_claim_policy,
            allow_auto_create_experiment=mandate.allow_auto_create_experiment,
            allow_auto_promote=mandate.allow_auto_promote,
            max_active_experiments=mandate.max_active_experiments,
            max_active_programs=mandate.max_active_programs,
            experiment_budget_cap=mandate.experiment_budget_cap,
            program_budget_cap=mandate.program_budget_cap,
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_AUTHORITY_INVALID",
            "Mandate does not carry the exact zero-send private-page authority",
        ) from exc
    return authority


def _assert_current_runtime(*, supplement, authority, now: datetime) -> None:
    study = supplement.study
    mandate = study.mandate
    binding = study.runtime_binding
    team = binding.team
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.version != study.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != study.runtime_activation_epoch
        or binding.generation != study.runtime_generation
        or study.budget_limit_micros != 0
        or study.reserved_cost_micros != 0
        or study.charged_cost_micros != 0
        or now < study.admitted_at
        or now >= study.expires_at
        or authority.public_access
        or authority.public_page_publish_limit != 0
        or authority.channel_write_limit != 0
        or authority.message_write_limit != 0
        or authority.delivery_attempt_limit != 0
        or authority.campaign_delivery_authorization_limit != 0
        or authority.market_experiment_write_limit != 0
        or authority.campaign_write_limit != 0
        or authority.journey_write_limit != 0
        or authority.live_admission_limit != 0
        or authority.buyer_label_grant_limit != 0
        or authority.provider_send_limit != 0
        or authority.third_party_write_limit != 0
        or authority.customer_side_effect_limit != 0
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_RUNTIME_NOT_CURRENT",
            "research, runtime, budget, or zero-effect authority is not current",
        )


def _load_review_projection(
    supplement: CanonicalAccountQualificationSupplement,
    *,
    admission_class: str,
) -> PrivatePageReviewProjectionV1:
    try:
        if admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW:
            return project_canonical_supplement_research_review(supplement)
        if admission_class == ControlledPrivatePageAdmissionClass.EVIDENCE_REVIEW:
            return project_canonical_supplement_evidence_review(supplement)
        raise ValueError("unsupported private-page admission")
    except CanonicalAccountSupplementError as exc:
        raise ControlledPrivatePageError(
            f"CONTROLLED_PRIVATE_PAGE_{admission_class}_INVALID",
            "canonical supplement is not the exact safe private-review shape",
        ) from exc
    except ValueError as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_ADMISSION_INVALID",
            "private-page admission class is unsupported",
        ) from exc


def _unknown_gate_codes(admission_class: str) -> tuple[str, ...]:
    if admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW:
        return ("APPLICATION_TECHNICAL_FIT",)
    if admission_class == ControlledPrivatePageAdmissionClass.EVIDENCE_REVIEW:
        return ("ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION")
    _fail(
        "CONTROLLED_PRIVATE_PAGE_ADMISSION_INVALID",
        "private-page admission class is unsupported",
    )


def _fixed_disclosure_ref(admission_class: str) -> str:
    if admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW:
        return "controlled-private-page-disclosure:research-review:zh-CN:v1"
    if admission_class == ControlledPrivatePageAdmissionClass.EVIDENCE_REVIEW:
        return "controlled-private-page-disclosure:evidence-review:zh-CN:v1"
    _fail(
        "CONTROLLED_PRIVATE_PAGE_ADMISSION_INVALID",
        "private-page admission class is unsupported",
    )


def _approved_claims(product) -> dict[str, Mapping[str, object]]:
    if not isinstance(product.approved_claims, list):
        return {}
    return {
        str(item["claim_id"]): item
        for item in product.approved_claims
        if isinstance(item, Mapping)
        and isinstance(item.get("claim_id"), str)
        and _IDENTIFIER.fullmatch(str(item["claim_id"])) is not None
        and item.get("approval_scope") == "OUTBOUND"
        and isinstance(item.get("text"), str)
        and bool(str(item["text"]).strip())
        and isinstance(item.get("evidence_ids"), list)
        and bool(item["evidence_ids"])
    }


def _assert_claim_projection(case: ControlledPrivatePageCase) -> dict[str, Mapping[str, object]]:
    claims = _approved_claims(case.product_snapshot)
    if not case.approved_claim_refs or any(ref not in claims for ref in case.approved_claim_refs):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CLAIM_INVALID",
            "case references a missing or non-OUTBOUND Catalog Claim",
        )
    product_evidence = {
        str(item["evidence_id"])
        for item in case.product_snapshot.evidence_refs
        if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
    }
    selected_evidence = {
        str(value) for ref in case.approved_claim_refs for value in claims[ref]["evidence_ids"]
    }
    if (
        not selected_evidence
        or not selected_evidence.issubset(product_evidence)
        or len(selected_evidence) > 16
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CLAIM_EVIDENCE_INVALID",
            "selected Claim evidence is not a bounded ProductSnapshot subset",
        )
    return claims


def _review_module(
    case: ControlledPrivatePageCase,
    plan: AcceptedControlledPrivatePageContentPlanV1,
) -> tuple[PageModule, ...]:
    claims = _assert_claim_projection(case)
    proposal = plan.proposal
    selected_claim_refs = tuple(proposal.selected_claim_refs)
    if (
        not selected_claim_refs
        or selected_claim_refs != tuple(sorted(set(selected_claim_refs)))
        or any(ref not in case.approved_claim_refs for ref in selected_claim_refs)
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_INVALID",
            "accepted ContentSpecialist plan selected an invalid Claim subset",
        )
    claim_text = " ".join(str(claims[ref]["text"]).strip() for ref in selected_claim_refs)
    evidence_refs = tuple(
        sorted({str(value) for ref in selected_claim_refs for value in claims[ref]["evidence_ids"]})
    )
    heading_by_emphasis = {
        ("RESEARCH_REVIEW", "DFM_REVIEW"): "候选产品与图纸评审边界",
        (
            "RESEARCH_REVIEW",
            "EVIDENCE_TRACEABILITY",
        ): "候选产品、证据与图纸评审边界",
        ("EVIDENCE_REVIEW", "DFM_REVIEW"): "候选产品与三项未知评审边界",
        (
            "EVIDENCE_REVIEW",
            "EVIDENCE_TRACEABILITY",
        ): "候选产品、证据缺口与图纸评审边界",
    }
    heading = heading_by_emphasis.get((case.admission_class, str(proposal.page_emphasis)))
    disclosure = (
        CONTROLLED_PRIVATE_PAGE_RESEARCH_DISCLOSURE_ZH
        if case.admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW
        else CONTROLLED_PRIVATE_PAGE_EVIDENCE_DISCLOSURE_ZH
    )
    if (
        heading is None
        or proposal.admission_class != case.admission_class
        or proposal.unknown_codes != _unknown_gate_codes(case.admission_class)
        or str(proposal.cta_intent) != "DRAWING_REVIEW"
        or str(proposal.unknown_disclosure) != "EXPLICIT_BOTH"
        or proposal.disclosure_code != "DRAWING_REVIEW_REQUIRED"
        or proposal.fixed_disclosure_ref != _fixed_disclosure_ref(case.admission_class)
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_INVALID",
            "accepted ContentSpecialist semantics crossed research-review policy",
        )
    modules = (
        PageModule(
            module_key=CONTROLLED_PRIVATE_PAGE_MODULE_KEY_V1,
            heading=heading,
            body=(f"{case.product_snapshot.product_name}：{claim_text} {disclosure}"),
            evidence_refs=evidence_refs,
        ),
    )
    audit = _audit_content(
        product_snapshot=case.product_snapshot,
        approved_claim_refs=selected_claim_refs,
        page_modules=modules,
        message_subject="",
        message_body="",
    )
    if not audit.content_audit_passed or audit.contains_restricted_commitment:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CONTENT_AUDIT_FAILED",
            "research-review copy failed deterministic Claim audit",
        )
    return modules


def _normalized_account_key(entity) -> str:
    stable_key = entity.registration_identifier or entity.official_domain
    if not stable_key or not entity.jurisdiction:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_ENTITY_INVALID",
            "legal entity has no stable canonical account key",
        )
    return f"legal-entity:{entity.jurisdiction}:{stable_key}"


@transaction.atomic
def prepare_controlled_private_page_case(
    *,
    organization_id: UUID | str,
    supplement_id: UUID | str,
    expected_supplement_hash: str,
    expected_authority_hash: str,
    admission_class: str = ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW,
) -> ControlledPrivatePageCaseResult:
    """Create/replay one immutable private-review page subject.

    The function creates no Experiment, Campaign, Journey, channel, message,
    delivery object, or Provider call.  The positive allocation is an internal
    page quota only; Study research accounting must remain exact zero.
    """

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    supplement_uuid = _uuid(supplement_id, field_name="supplement_id")
    if admission_class not in ControlledPrivatePageAdmissionClass.values:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_ADMISSION_INVALID",
            "private-page admission class is unsupported",
        )
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(expected_supplement_hash)) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", str(expected_authority_hash)
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_INPUT_INVALID",
            "expected supplement and authority hashes must be canonical",
        )
    try:
        supplement = (
            CanonicalAccountQualificationSupplement.objects.select_for_update(of=("self",))
            .select_related(
                "qualification_decision__legal_entity__verification_evidence",
                "study__mandate__company_growth_team",
                "study__runtime_binding__team",
                "study__portfolio_snapshot",
                "study__product_snapshot",
                "study__product_promotion_assessment",
                "study__product_market_hypothesis",
                "product_snapshot",
                "product_promotion_assessment",
                "product_market_hypothesis",
            )
            .get(id=supplement_uuid, organization_id=organization_uuid)
        )
    except CanonicalAccountQualificationSupplement.DoesNotExist as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_SUPPLEMENT_NOT_FOUND",
            "canonical supplement is unavailable in this organization",
        ) from exc
    if supplement.supplement_hash != expected_supplement_hash:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_SUPPLEMENT_HASH_MISMATCH",
            "canonical supplement hash fence changed",
        )
    review = _load_review_projection(
        supplement,
        admission_class=admission_class,
    )
    study = supplement.study
    mandate = study.mandate
    authority = _authority_for_mandate(mandate)
    now = timezone.now()
    _assert_current_runtime(supplement=supplement, authority=authority, now=now)
    if authority.content_hash != expected_authority_hash:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_AUTHORITY_HASH_MISMATCH",
            "controlled private-page authority hash fence changed",
        )
    entity = supplement.qualification_decision.legal_entity
    if (
        review.account_region != entity.jurisdiction
        or review.account_region not in authority.allowed_regions
        or (
            admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW
            and review.account_type not in authority.allowed_account_types
        )
        or (
            admission_class == ControlledPrivatePageAdmissionClass.EVIDENCE_REVIEW
            and review.account_type != "UNKNOWN"
        )
        or len(review.approved_claim_refs) > 32
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_REVIEW_OUTSIDE_AUTHORITY",
            "canonical account region, type, or Claim set is outside page authority",
        )
    existing = (
        ControlledPrivatePageCase.objects.select_for_update()
        .filter(
            qualification_supplement=supplement,
            case_version=1,
        )
        .first()
    )
    if existing is not None:
        existing.full_clean()
        if (
            existing.authority_hash != authority.content_hash
            or existing.qualification_projection_hash != review.projection_hash
            or existing.admission_class != admission_class
        ):
            _fail(
                "CONTROLLED_PRIVATE_PAGE_CASE_REPLAY_DRIFT",
                "existing page case does not match the current frozen inputs",
            )
        return ControlledPrivatePageCaseResult(
            case_id=existing.id,
            case_content_hash=existing.case_content_hash,
            qualification_projection_hash=existing.qualification_projection_hash,
            admission_class=existing.admission_class,
            six_gate_outcome="REVIEW",
            created=False,
        )
    rolling_day_start = now - timedelta(days=1)
    case_rows = ControlledPrivatePageCase.objects.select_for_update().filter(
        organization_id=organization_uuid,
        mandate=mandate,
    )
    total_count = case_rows.count()
    daily_count = case_rows.filter(created_at__gte=rolling_day_start).count()
    allocated = case_rows.aggregate(total=Sum("internal_budget_allocation_micros"))["total"] or 0
    allocation = CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1
    if (
        total_count >= authority.max_private_pages_total
        or daily_count >= authority.daily_private_page_limit
        or allocated + allocation > authority.internal_budget_limit_micros
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_QUOTA_EXHAUSTED",
            "private-page total, daily, or internal budget quota is exhausted",
        )
    expires_at = min(review.valid_until, now + CONTROLLED_PRIVATE_PAGE_MAX_VALIDITY)
    if expires_at < now + CONTROLLED_PRIVATE_PAGE_MIN_VALIDITY:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_VALIDITY_TOO_SHORT",
            "research-review evidence has less than one hour of validity",
        )
    normalized_key = _normalized_account_key(entity)
    claims = list(review.approved_claim_refs)
    case_document = {
        "schema_version": CONTROLLED_PRIVATE_PAGE_CASE_SCHEMA_V1,
        "case_version": 1,
        "admission_class": admission_class,
        "authority_ref": authority.authority_ref,
        "authority_hash": authority.content_hash,
        "qualification_projection_hash": review.projection_hash,
        "qualification_supplement_id": str(supplement.id),
        "qualification_supplement_hash": supplement.supplement_hash,
        "study_id": str(study.id),
        "study_scope_hash": study.research_scope_hash,
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
        "runtime_binding_id": str(study.runtime_binding_id),
        "activation_epoch": study.runtime_activation_epoch,
        "binding_generation": study.runtime_generation,
        "product_snapshot_id": str(study.product_snapshot_id),
        "product_snapshot_hash": study.product_snapshot.content_hash,
        "product_market_hypothesis_id": str(study.product_market_hypothesis_id),
        "product_market_hypothesis_hash": study.product_market_hypothesis.content_hash,
        "legal_entity_id": str(entity.id),
        "legal_entity_identity_hash": entity.identity_hash,
        "normalized_account_key": normalized_key,
        "account_region": review.account_region,
        "account_type": review.account_type,
        "approved_claim_refs": claims,
        "six_gate_outcome": "REVIEW",
        "unknown_gate_codes": list(_unknown_gate_codes(admission_class)),
        "application_technical_fit": "UNKNOWN",
        "disclosure_codes": (
            ["DRAWING_REVIEW_REQUIRED"]
            if admission_class == ControlledPrivatePageAdmissionClass.RESEARCH_REVIEW
            else [
                "ACCOUNT_TYPE_UNVERIFIED",
                "DRAWING_REVIEW_REQUIRED",
                "EXCLUSION_UNVERIFIED",
            ]
        ),
        "review_intent": "DRAWING_REVIEW",
        "qualification_grant": False,
        "active_buyer_signal_required": False,
        "buyer_signal_authorization": "NONE",
        "buyer_label_authorization": "NONE",
        "delivery_authorization": "NONE",
        "interaction_authorization": "NONE",
        "public_access": False,
        "customer_side_effects": False,
        "expires_at": expires_at.isoformat(),
    }
    page_case = ControlledPrivatePageCase(
        organization_id=organization_uuid,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=study.correlation_id,
        simulation=False,
        scenario_id=None,
        mandate=mandate,
        mandate_version=mandate.version,
        runtime_binding=study.runtime_binding,
        activation_epoch=study.runtime_activation_epoch,
        binding_generation=study.runtime_generation,
        study=study,
        qualification_supplement=supplement,
        portfolio_snapshot=study.portfolio_snapshot,
        product_snapshot=study.product_snapshot,
        product_promotion_assessment=study.product_promotion_assessment,
        product_market_hypothesis=study.product_market_hypothesis,
        legal_entity=entity,
        case_version=1,
        admission_class=admission_class,
        authority_ref=authority.authority_ref,
        authority_hash=authority.content_hash,
        qualification_projection_hash=review.projection_hash,
        internal_budget_allocation_micros=allocation,
        approved_claim_refs=claims,
        normalized_account_key=normalized_key,
        recipient_name=entity.legal_name,
        recipient_label="",
        account_region=review.account_region,
        account_type=review.account_type,
        case_document=case_document,
        case_content_hash=canonical_sha256(case_document),
        expires_at=expires_at,
    )
    try:
        page_case.save()
    except IntegrityError as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_CASE_CONFLICT",
            "a concurrent writer created the same page case",
        ) from exc
    if settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        organization_ref = str(page_case.organization_id)
        case_ref = str(page_case.id)

        def dispatch_content_specialist() -> None:
            from growth_runtime.tasks import (
                dispatch_controlled_private_page_content_task,
            )

            dispatch_controlled_private_page_content_task.delay(
                organization_ref,
                case_ref,
            )

        transaction.on_commit(dispatch_content_specialist)
    return ControlledPrivatePageCaseResult(
        case_id=page_case.id,
        case_content_hash=page_case.case_content_hash,
        qualification_projection_hash=page_case.qualification_projection_hash,
        admission_class=page_case.admission_class,
        six_gate_outcome="REVIEW",
        created=True,
    )


def _normalize_preview_origin(value: str) -> str:
    if not isinstance(value, str) or value != value.strip():
        _fail("CONTROLLED_PRIVATE_PAGE_ORIGIN_INVALID", "preview origin is invalid")
    try:
        parsed = urlparse(value)
        hostname_value = parsed.hostname
        port_value = parsed.port
    except ValueError as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_ORIGIN_INVALID",
            "preview origin is invalid",
        ) from exc
    if (
        parsed.scheme != "https"
        or not hostname_value
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.params
        or parsed.path not in {"", "/"}
    ):
        _fail("CONTROLLED_PRIVATE_PAGE_ORIGIN_INVALID", "preview origin must be HTTPS")
    hostname = hostname_value.rstrip(".").lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
        (".localhost", ".invalid", ".test")
    ):
        _fail("CONTROLLED_PRIVATE_PAGE_ORIGIN_INVALID", "preview origin is not routable")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            _fail("CONTROLLED_PRIVATE_PAGE_ORIGIN_INVALID", "preview origin is not public")
    port = "" if port_value in {None, 443} else f":{port_value}"
    normalized = f"https://{hostname}{port}"
    configured = str(getattr(settings, "GROWTH_SHOWROOM_PUBLIC_ORIGIN", "")).rstrip("/")
    if normalized != configured:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_ORIGIN_MISMATCH",
            "preview origin differs from the configured Showroom authority",
        )
    return normalized


def _provider_admission(
    provider: ControlledPrivatePageProvider,
    *,
    authority: ControlledPrivatePageAuthorityV1,
) -> tuple[PageCapabilities, str]:
    if not isinstance(provider, ControlledPrivatePageProvider):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_PROVIDER_INVALID",
            "Provider does not implement the controlled private-page protocol",
        )
    try:
        capabilities = provider.capabilities()
    except Exception as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_PROVIDER_INVALID",
            "Provider capabilities are unavailable",
        ) from exc
    descriptor = capabilities.descriptor
    if (
        authority.page_provider_id != CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1
        or authority.page_provider_version != CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1
        or authority.page_template_version != CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1
        or descriptor.provider_kind is not ProviderKind.SHOWRA_PAGE
        or descriptor.provider_id != authority.page_provider_id
        or descriptor.provider_version != authority.page_provider_version
        or descriptor.supported_modes != (ProviderExecutionMode.LIVE,)
        or descriptor.simulation
        or descriptor.customer_side_effects
        or not descriptor.network_access
        or not capabilities.supports_create
        or not capabilities.supports_validate
        or not capabilities.supports_disable
        or capabilities.supports_public_publish
        or not capabilities.supports_controlled_preview
        or authority.page_template_version not in capabilities.templates
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_PROVIDER_INVALID",
            "Provider is not the exact zero-effect LIVE Catalog binding",
        )
    return capabilities, f"{descriptor.provider_id}@{descriptor.provider_version}"


def _case_queryset():
    return ControlledPrivatePageCase.objects.select_related(
        "mandate__company_growth_team",
        "runtime_binding__team",
        "study__runtime_binding__team",
        "study__mandate__company_growth_team",
        "qualification_supplement__qualification_decision__legal_entity__verification_evidence",
        "qualification_supplement__study",
        "portfolio_snapshot",
        "product_snapshot",
        "product_promotion_assessment",
        "product_market_hypothesis",
        "legal_entity",
    )


def _assert_case_current(case: ControlledPrivatePageCase) -> ControlledPrivatePageAuthorityV1:
    now = timezone.now()
    try:
        case.full_clean()
    except Exception as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_CASE_NOT_CURRENT",
            "private-page case lineage no longer validates",
        ) from exc
    authority = _authority_for_mandate(case.mandate)
    _assert_current_runtime(
        supplement=case.qualification_supplement,
        authority=authority,
        now=now,
    )
    review = _load_review_projection(
        case.qualification_supplement,
        admission_class=case.admission_class,
    )
    if (
        case.expires_at <= now
        or case.authority_hash != authority.content_hash
        or case.qualification_projection_hash != review.projection_hash
        or case.account_region != case.legal_entity.jurisdiction
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_CASE_NOT_CURRENT",
            "private-page authority, projection, region, or validity drifted",
        )
    return authority


def _build_request(
    case: ControlledPrivatePageCase,
    modules: tuple[PageModule, ...],
    plan: AcceptedControlledPrivatePageContentPlanV1,
):
    logical_operation_id = f"controlled-private-page-case:{case.id}"
    idempotency_key = f"controlled-private-page:{case.id}:v{case.case_version}"
    request = ControlledPrivatePageCreateRequestV1(
        organization_id=str(case.organization_id),
        subject_id=str(case.id),
        subject_version=case.case_version,
        subject_content_hash=case.case_content_hash,
        authority_ref=case.authority_ref,
        authority_hash=case.authority_hash,
        study_ref=f"live-shadow-study:{case.study_id}",
        study_research_scope_hash=case.study.research_scope_hash,
        qualification_supplement_ref=(
            f"canonical-account-supplement:{case.qualification_supplement_id}"
        ),
        qualification_supplement_hash=case.qualification_supplement.supplement_hash,
        content_plan_artifact_ref=f"agent-artifact:{plan.artifact.id}",
        content_plan_artifact_hash=f"sha256:{plan.artifact.content_hash}",
        content_plan_application_ref=f"artifact-application:{plan.application.id}",
        content_plan_application_hash=f"sha256:{plan.application_content_hash}",
        admission_class=case.admission_class,
        unknown_gate_codes=_unknown_gate_codes(case.admission_class),
        review_intent="DRAWING_REVIEW",
        application_fit_gate_outcome="UNKNOWN",
        product_snapshot_id=str(case.product_snapshot_id),
        template_version=CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
        approved_claim_refs=tuple(plan.proposal.selected_claim_refs),
        modules=modules,
        logical_operation_id=logical_operation_id,
        action_version=1,
        idempotency_key=idempotency_key,
        recipient_name=case.recipient_name,
        recipient_label=case.recipient_label,
        language="zh-CN",
        public_access=False,
        delivery_authorization="NONE",
        buyer_label_authorization="NONE",
        customer_side_effects=False,
        interaction_authorization="NONE",
        expires_at=case.expires_at,
    )
    return (
        request,
        logical_operation_id,
        idempotency_key,
        canonical_sha256(request.model_dump(mode="json")),
    )


def _materialization_result(
    preview: ControlledPrivatePagePreviewVersion,
    *,
    created: bool,
) -> ControlledPrivatePageMaterializationResult:
    return ControlledPrivatePageMaterializationResult(
        case_id=preview.page_case_id,
        preview_version_id=preview.id,
        provider_page_version_ref=preview.provider_page_version_ref,
        content_ref=preview.content_ref,
        content_hash=preview.content_hash,
        status=preview.status,
        public_access=preview.public_access,
        delivery_authorization=preview.delivery_authorization,
        buyer_label_authorization=preview.buyer_label_authorization,
        customer_side_effects=preview.customer_side_effects,
        created=created,
    )


@transaction.atomic
def _claim_materialization(
    *,
    case_id: UUID,
    request_hash: str,
    logical_operation_id: str,
    idempotency_key: str,
) -> ControlledPrivatePageMaterializationResult | None:
    case = _case_queryset().select_for_update(of=("self",)).get(id=case_id)
    _assert_case_current(case)
    existing = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=case.organization_id,
            idempotency_key=idempotency_key,
        )
        .first()
    )
    if existing is not None:
        if (
            existing.operation_type != CONTROLLED_PRIVATE_PAGE_OPERATION_V1
            or existing.logical_operation_id != logical_operation_id
            or existing.action_version != 1
            or existing.request_hash != request_hash
            or existing.target_entity_type != "ControlledPrivatePagePreviewVersion"
        ):
            _fail(
                "CONTROLLED_PRIVATE_PAGE_IDEMPOTENCY_CONFLICT",
                "idempotency record belongs to different input",
            )
        if existing.status == IdempotencyStatus.SUCCEEDED:
            if existing.target_entity_id is None:
                _fail(
                    "CONTROLLED_PRIVATE_PAGE_REPLAY_DRIFT",
                    "successful operation has no preview target",
                )
            preview = ControlledPrivatePagePreviewVersion.objects.select_related("page_case").get(
                id=existing.target_entity_id, page_case=case
            )
            if preview.status != PageStatus.READY or preview.expires_at <= timezone.now():
                _fail(
                    "CONTROLLED_PRIVATE_PAGE_REPLAY_DRIFT",
                    "persisted preview is not READY and current",
                )
            return _materialization_result(preview, created=False)
        _fail(
            "CONTROLLED_PRIVATE_PAGE_RECOVERY_REQUIRED",
            "prior Provider outcome must be disabled or reconciled",
        )
    if ControlledPrivatePagePreviewVersion.objects.filter(page_case=case).exists():
        _fail(
            "CONTROLLED_PRIVATE_PAGE_PREVIEW_EXISTS",
            "case already owns its only private preview version",
        )
    try:
        IdempotencyRecord.objects.create(
            organization_id=case.organization_id,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=case.correlation_id,
            simulation=False,
            scenario_id=None,
            logical_operation_id=logical_operation_id,
            action_version=1,
            idempotency_key=idempotency_key,
            operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
            target_entity_type="ControlledPrivatePagePreviewVersion",
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
            started_at=timezone.now(),
            expires_at=timezone.now() + CONTROLLED_PRIVATE_PAGE_LEASE,
        )
    except IntegrityError as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_IN_PROGRESS",
            "concurrent materialization already claimed this case",
        ) from exc
    return None


@transaction.atomic
def _fence_provider_call(
    *,
    case_id: UUID,
    idempotency_key: str,
    request_hash: str,
    attempt: int,
    operation: str,
) -> ControlledPrivatePageCase:
    case = _case_queryset().select_for_update(of=("self",)).get(id=case_id)
    _assert_case_current(case)
    updated = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=case.organization_id,
            idempotency_key=idempotency_key,
            operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .update(
            error_code=f"PRIVATE_PAGE_IO_{attempt}_{operation}"[:120],
            expires_at=timezone.now() + CONTROLLED_PRIVATE_PAGE_LEASE,
            updated_at=timezone.now(),
        )
    )
    if updated != 1:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_IDEMPOTENCY_DRIFT",
            "Provider call lost its durable idempotency claim",
        )
    return case


def _validate_created(
    created: ControlledPrivatePageVersionResultV1,
    *,
    request: ControlledPrivatePageCreateRequestV1,
) -> None:
    now = timezone.now()
    if (
        created.provider_id != CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1
        or created.subject_id != request.subject_id
        or created.subject_version != request.subject_version
        or created.subject_content_hash != request.subject_content_hash
        or created.authority_hash != request.authority_hash
        or created.study_research_scope_hash != request.study_research_scope_hash
        or created.qualification_supplement_hash != request.qualification_supplement_hash
        or created.content_plan_artifact_ref != request.content_plan_artifact_ref
        or created.content_plan_artifact_hash != request.content_plan_artifact_hash
        or created.content_plan_application_ref != request.content_plan_application_ref
        or created.content_plan_application_hash != request.content_plan_application_hash
        or created.admission_class != request.admission_class
        or created.unknown_gate_codes != request.unknown_gate_codes
        or created.review_intent != "DRAWING_REVIEW"
        or created.application_fit_gate_outcome != "UNKNOWN"
        or created.status is not ProviderPageStatus.GENERATED
        or created.public_access
        or created.delivery_authorization != "NONE"
        or created.buyer_label_authorization != "NONE"
        or created.customer_side_effects
        or created.interaction_authorization != "NONE"
        or created.simulation
        or created.created_at > now + CONTROLLED_PRIVATE_PAGE_CLOCK_SKEW
        or _CONTROLLED_PREVIEW_REF.fullmatch(created.controlled_preview_ref) is None
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_RESULT_DRIFT",
            "Catalog create result crossed the page-case or zero-effect contract",
        )


@transaction.atomic
def _persist_created_preview(
    *,
    case_id: UUID,
    provider_binding_version: str,
    origin: str,
    created: ControlledPrivatePageVersionResultV1,
    idempotency_key: str,
    request_hash: str,
    plan: AcceptedControlledPrivatePageContentPlanV1,
) -> ControlledPrivatePagePreviewVersion:
    case = _case_queryset().select_for_update(of=("self",)).get(id=case_id)
    content_ref = f"{origin}{created.controlled_preview_ref}"
    preview = ControlledPrivatePagePreviewVersion(
        organization_id=case.organization_id,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=case.correlation_id,
        simulation=False,
        scenario_id=None,
        page_case=case,
        product_snapshot=case.product_snapshot,
        version=1,
        subject_version=case.case_version,
        subject_content_hash=case.case_content_hash,
        authority_hash=case.authority_hash,
        content_plan_artifact_ref=f"agent-artifact:{plan.artifact.id}",
        content_plan_artifact_hash=f"sha256:{plan.artifact.content_hash}",
        content_plan_application_ref=f"artifact-application:{plan.application.id}",
        content_plan_application_hash=f"sha256:{plan.application_content_hash}",
        provider_binding_version=provider_binding_version,
        provider_page_version_ref=created.page_version_id,
        template_version=CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
        approved_claim_refs=list(plan.proposal.selected_claim_refs),
        content_ref=content_ref,
        content_hash=created.content_hash,
        public_access=False,
        delivery_authorization="NONE",
        buyer_label_authorization="NONE",
        customer_side_effects=False,
        token_digest=canonical_sha256(
            {
                "provider_page_version_ref": created.page_version_id,
                "content_ref": content_ref,
            }
        ),
        status=PageStatus.GENERATED,
        expires_at=case.expires_at,
    )
    preview.full_clean()
    preview.save()
    updated = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=case.organization_id,
            idempotency_key=idempotency_key,
            operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .update(
            target_entity_id=preview.id,
            result_ref=f"catalog-page-version:{created.page_version_id}",
            expires_at=timezone.now() + CONTROLLED_PRIVATE_PAGE_LEASE,
            updated_at=timezone.now(),
        )
    )
    if updated != 1:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_IDEMPOTENCY_DRIFT",
            "created Catalog target could not be bound to its durable preview",
        )
    return preview


@transaction.atomic
def _record_created_provider_target(
    *,
    case_id: UUID,
    idempotency_key: str,
    request_hash: str,
    created: ControlledPrivatePageVersionResultV1,
) -> None:
    """Persist the Provider ref before any local preview construction can fail."""

    case = ControlledPrivatePageCase.objects.only("organization_id").get(id=case_id)
    updated = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=case.organization_id,
            idempotency_key=idempotency_key,
            operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .update(
            result_ref=f"catalog-page-version:{created.page_version_id}",
            error_code="PRIVATE_PAGE_IO_1_CREATE_RECORDED",
            expires_at=timezone.now() + CONTROLLED_PRIVATE_PAGE_LEASE,
            updated_at=timezone.now(),
        )
    )
    if updated != 1:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_IDEMPOTENCY_DRIFT",
            "created Catalog target could not be durably recorded",
        )


def _validate_published(
    created: ControlledPrivatePageVersionResultV1,
    published: PublishedPage,
) -> None:
    now = timezone.now()
    if (
        published.provider_id != created.provider_id
        or published.page_version_id != created.page_version_id
        or published.status is not ProviderPageStatus.VALIDATING
        or published.public_access
        or published.simulation
        or published.content_hash != created.content_hash
        or published.controlled_preview_ref != created.controlled_preview_ref
        or published.published_at < created.created_at
        or published.published_at > now + CONTROLLED_PRIVATE_PAGE_CLOCK_SKEW
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_RESULT_DRIFT",
            "Catalog controlled-publish result drifted",
        )


def _validate_ready(
    created: ControlledPrivatePageVersionResultV1,
    published: PublishedPage,
    validated: PageValidationResult,
) -> None:
    now = timezone.now()
    controlled_ref = getattr(
        validated,
        "controlled_preview_ref",
        published.controlled_preview_ref,
    )
    if (
        validated.provider_id != created.provider_id
        or validated.page_version_id != created.page_version_id
        or validated.status is not ProviderPageStatus.READY
        or not validated.reachable
        or validated.public_access
        or validated.content_hash != created.content_hash
        or controlled_ref != created.controlled_preview_ref
        or validated.validated_at < published.published_at
        or validated.validated_at > now + CONTROLLED_PRIVATE_PAGE_CLOCK_SKEW
    ):
        _fail(
            "CONTROLLED_PRIVATE_PAGE_RESULT_DRIFT",
            "Catalog controlled-preview validation result drifted",
        )


@transaction.atomic
def _mark_validating(*, preview_id: UUID) -> None:
    preview = ControlledPrivatePagePreviewVersion.objects.select_for_update().get(id=preview_id)
    if preview.status != PageStatus.GENERATED:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_PREVIEW_DRIFT",
            "local preview is not in GENERATED state",
        )
    preview.status = PageStatus.VALIDATING
    preview.save(update_fields=["status", "updated_at"])


@transaction.atomic
def _commit_ready(
    *,
    case_id: UUID,
    preview_id: UUID,
    idempotency_key: str,
    request_hash: str,
    validated: PageValidationResult,
) -> ControlledPrivatePageMaterializationResult:
    case = _case_queryset().select_for_update(of=("self",)).get(id=case_id)
    _assert_case_current(case)
    preview = ControlledPrivatePagePreviewVersion.objects.select_for_update().get(
        id=preview_id,
        page_case=case,
    )
    if preview.status != PageStatus.VALIDATING or preview.expires_at <= validated.validated_at:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_PREVIEW_DRIFT",
            "local preview is not valid for READY transition",
        )
    preview.status = PageStatus.READY
    preview.ready_at = validated.validated_at
    preview.save(update_fields=["status", "ready_at", "updated_at"])
    updated = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=case.organization_id,
            idempotency_key=idempotency_key,
            operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .update(
            status=IdempotencyStatus.SUCCEEDED,
            target_entity_id=preview.id,
            result_ref=f"controlled-private-page-preview:{preview.id}",
            error_code="",
            completed_at=timezone.now(),
            expires_at=None,
            updated_at=timezone.now(),
        )
    )
    if updated != 1:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_IDEMPOTENCY_DRIFT",
            "READY preview lost its durable idempotency claim",
        )
    return _materialization_result(preview, created=True)


@transaction.atomic
def close_controlled_private_page_preview(
    *,
    organization_id: UUID | str,
    preview_version_id: UUID | str,
    reason_code: str,
    enqueue: bool = True,
) -> ControlledPrivatePageDisableResult:
    """Close local eligibility first and persist a recoverable disable outbox."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    preview_uuid = _uuid(preview_version_id, field_name="preview_version_id")
    if reason_code not in _DISABLE_REASONS:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_DISABLE_REASON_INVALID",
            "disable reason is not approved",
        )
    try:
        preview = ControlledPrivatePagePreviewVersion.objects.select_for_update().get(
            id=preview_uuid,
            organization_id=organization_uuid,
        )
    except ControlledPrivatePagePreviewVersion.DoesNotExist as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_PREVIEW_NOT_FOUND",
            "private preview is unavailable in this organization",
        ) from exc
    now = timezone.now()
    if preview.status != PageStatus.DISABLED:
        if preview.status != PageStatus.BLOCKED:
            preview.status = PageStatus.BLOCKED
            preview.save(update_fields=["status", "updated_at"])
        outbox, _created = ControlledPrivatePageDisableOutbox.objects.get_or_create(
            preview_version=preview,
            defaults={
                "organization_id": preview.organization_id,
                "execution_mode": ExecutionMode.LIVE,
                "correlation_id": preview.correlation_id,
                "simulation": False,
                "scenario_id": None,
                "page_case_id": preview.page_case_id,
                "provider_page_version_ref": preview.provider_page_version_ref,
                "reason_code": reason_code,
                "status": ControlledPrivatePageDisableStatus.PENDING,
                "attempt_count": 0,
                "requested_at": now,
                "next_attempt_at": now,
            },
        )
        outbox.full_clean()
    else:
        try:
            outbox = preview.disable_outbox
        except ControlledPrivatePageDisableOutbox.DoesNotExist as exc:
            raise ControlledPrivatePageError(
                "CONTROLLED_PRIVATE_PAGE_DISABLE_LEDGER_MISSING",
                "disabled preview has no durable disable ledger",
            ) from exc

    outbox_ref = str(outbox.id)

    def enqueue_disable() -> None:
        from growth_runtime.tasks import (
            drain_controlled_private_page_disable_outbox_task,
        )

        drain_controlled_private_page_disable_outbox_task.delay(outbox_ref)

    if enqueue:
        transaction.on_commit(enqueue_disable)
    return ControlledPrivatePageDisableResult(
        preview_version_id=preview.id,
        outbox_id=outbox.id,
        local_status=preview.status,
        provider_disabled=(outbox.status == ControlledPrivatePageDisableStatus.SUCCEEDED),
    )


@transaction.atomic
def close_controlled_private_page_previews_for_mandate(
    *,
    organization_id: UUID | str,
    mandate_id: UUID | str,
    reason_code: str,
) -> tuple[UUID, ...]:
    """Transactionally revoke every locally eligible preview for a Mandate."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    mandate_uuid = _uuid(mandate_id, field_name="mandate_id")
    if reason_code not in _DISABLE_REASONS:
        _fail(
            "CONTROLLED_PRIVATE_PAGE_DISABLE_REASON_INVALID",
            "disable reason is not approved",
        )
    preview_ids = tuple(
        ControlledPrivatePagePreviewVersion.objects.select_for_update()
        .filter(
            organization_id=organization_uuid,
            page_case__mandate_id=mandate_uuid,
            status__in=[PageStatus.GENERATED, PageStatus.VALIDATING, PageStatus.READY],
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    for preview_id in preview_ids:
        close_controlled_private_page_preview(
            organization_id=organization_uuid,
            preview_version_id=preview_id,
            reason_code=reason_code,
        )
    return preview_ids


def drain_controlled_private_page_disable_outbox(
    *,
    outbox_id: UUID | str,
    page_provider: ControlledPrivatePageProvider,
) -> ControlledPrivatePageDisableResult:
    """Perform one bounded disable attempt; failures remain replayable."""

    outbox_uuid = _uuid(outbox_id, field_name="outbox_id")
    now = timezone.now()
    with transaction.atomic():
        try:
            outbox = (
                ControlledPrivatePageDisableOutbox.objects.select_for_update()
                .select_related("preview_version", "page_case__mandate")
                .get(id=outbox_uuid)
            )
        except ControlledPrivatePageDisableOutbox.DoesNotExist as exc:
            raise ControlledPrivatePageError(
                "CONTROLLED_PRIVATE_PAGE_DISABLE_OUTBOX_NOT_FOUND",
                "disable outbox row is unavailable",
            ) from exc
        if outbox.status == ControlledPrivatePageDisableStatus.SUCCEEDED:
            return ControlledPrivatePageDisableResult(
                preview_version_id=outbox.preview_version_id,
                outbox_id=outbox.id,
                local_status=outbox.preview_version.status,
                provider_disabled=True,
            )
        if outbox.status == ControlledPrivatePageDisableStatus.IN_PROGRESS:
            if (
                outbox.claimed_at is None
                or outbox.claimed_at > now - CONTROLLED_PRIVATE_PAGE_DISABLE_LEASE
            ):
                _fail(
                    "CONTROLLED_PRIVATE_PAGE_DISABLE_IN_PROGRESS",
                    "disable outbox is already claimed",
                )
            # Provider disable is idempotent.  Reclaim only after the durable
            # lease expires so a worker crash cannot strand a private preview.
            outbox.status = ControlledPrivatePageDisableStatus.PENDING
            outbox.claimed_at = None
            outbox.next_attempt_at = now
            outbox.last_error_code = "STALE_DISABLE_LEASE_RECLAIMED"
            outbox.save(
                update_fields=[
                    "status",
                    "claimed_at",
                    "next_attempt_at",
                    "last_error_code",
                    "updated_at",
                ]
            )
        if outbox.next_attempt_at > now or outbox.attempt_count >= 100:
            _fail(
                "CONTROLLED_PRIVATE_PAGE_DISABLE_NOT_DUE",
                "disable outbox is not due or exhausted",
            )
        authority = _authority_for_mandate(outbox.page_case.mandate)
        _provider_admission(page_provider, authority=authority)
        outbox.status = ControlledPrivatePageDisableStatus.IN_PROGRESS
        outbox.attempt_count += 1
        outbox.claimed_at = now
        outbox.last_error_code = ""
        outbox.save(
            update_fields=[
                "status",
                "attempt_count",
                "claimed_at",
                "last_error_code",
                "updated_at",
            ]
        )
        provider_page_ref = outbox.provider_page_version_ref
        reason = outbox.reason_code
        preview_id = outbox.preview_version_id
        organization_id = outbox.organization_id
    try:
        page_provider.disable(provider_page_ref, reason)
    except Exception as exc:
        error_code = str(getattr(exc, "code", type(exc).__name__))[:120]
        with transaction.atomic():
            outbox = ControlledPrivatePageDisableOutbox.objects.select_for_update().get(
                id=outbox_uuid
            )
            if outbox.status == ControlledPrivatePageDisableStatus.IN_PROGRESS:
                outbox.status = ControlledPrivatePageDisableStatus.PENDING
                outbox.next_attempt_at = timezone.now() + timedelta(
                    seconds=min(300, 2 ** min(outbox.attempt_count, 8))
                )
                outbox.last_error_code = error_code
                outbox.save(
                    update_fields=[
                        "status",
                        "next_attempt_at",
                        "last_error_code",
                        "updated_at",
                    ]
                )
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_DISABLE_FAILED",
            f"Catalog disable failed closed ({error_code})",
            provider_call_count=1,
        ) from exc
    with transaction.atomic():
        outbox = ControlledPrivatePageDisableOutbox.objects.select_for_update().get(
            id=outbox_uuid,
            organization_id=organization_id,
        )
        preview = ControlledPrivatePagePreviewVersion.objects.select_for_update().get(
            id=preview_id,
            organization_id=organization_id,
        )
        completed_at = timezone.now()
        preview.status = PageStatus.DISABLED
        preview.disabled_at = completed_at
        preview.save(update_fields=["status", "disabled_at", "updated_at"])
        outbox.status = ControlledPrivatePageDisableStatus.SUCCEEDED
        outbox.completed_at = completed_at
        outbox.last_error_code = ""
        outbox.save(
            update_fields=[
                "status",
                "completed_at",
                "last_error_code",
                "updated_at",
            ]
        )
        return ControlledPrivatePageDisableResult(
            preview_version_id=preview.id,
            outbox_id=outbox.id,
            local_status=preview.status,
            provider_disabled=True,
        )


def select_due_controlled_private_page_disable_outbox_ids(
    *,
    limit: int = 50,
    now: datetime | None = None,
) -> tuple[UUID, ...]:
    """Select pending or stale-claimed disable intents for bounded replay."""

    checked_at = now or timezone.now()
    bounded_limit = max(1, min(int(limit), 200))
    return tuple(
        ControlledPrivatePageDisableOutbox.objects.filter(attempt_count__lt=100)
        .filter(
            Q(
                status=ControlledPrivatePageDisableStatus.PENDING,
                next_attempt_at__lte=checked_at,
            )
            | Q(
                status=ControlledPrivatePageDisableStatus.IN_PROGRESS,
                claimed_at__lte=(checked_at - CONTROLLED_PRIVATE_PAGE_DISABLE_LEASE),
            )
        )
        .order_by("next_attempt_at", "id")
        .values_list("id", flat=True)[:bounded_limit]
    )


@transaction.atomic
def controlled_private_page_preview_url(
    *,
    organization_id: UUID | str,
    preview_version_id: UUID | str,
) -> str | None:
    """Return a preview URL only while every mutable authority fence is current."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    preview_uuid = _uuid(preview_version_id, field_name="preview_version_id")
    preview = (
        ControlledPrivatePagePreviewVersion.objects.select_for_update()
        .select_related("page_case")
        .filter(id=preview_uuid, organization_id=organization_uuid)
        .first()
    )
    if (
        preview is None
        or preview.status != PageStatus.READY
        or preview.expires_at <= timezone.now()
    ):
        return None
    try:
        case = _case_queryset().select_for_update(of=("self",)).get(id=preview.page_case_id)
        _assert_case_current(case)
    except ControlledPrivatePageError:
        close_controlled_private_page_preview(
            organization_id=organization_uuid,
            preview_version_id=preview.id,
            reason_code="PROVIDER_RECONCILIATION",
        )
        return None
    return preview.content_ref


def _mark_failed_operation(
    *,
    organization_id: UUID,
    idempotency_key: str,
    request_hash: str,
    error_code: str,
    unknown: bool,
) -> None:
    IdempotencyRecord.objects.filter(
        organization_id=organization_id,
        idempotency_key=idempotency_key,
        operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
        request_hash=request_hash,
        status=IdempotencyStatus.IN_PROGRESS,
    ).update(
        status=IdempotencyStatus.UNKNOWN if unknown else IdempotencyStatus.FAILED,
        error_code=error_code[:120],
        completed_at=timezone.now(),
        expires_at=None,
        updated_at=timezone.now(),
    )


def materialize_controlled_private_page(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
    page_provider: ControlledPrivatePageProvider,
    controlled_preview_origin: str,
) -> ControlledPrivatePageMaterializationResult:
    """Create, controlled-publish, and validate one private review page."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    case_uuid = _uuid(case_id, field_name="case_id")
    origin = _normalize_preview_origin(controlled_preview_origin)
    try:
        case = _case_queryset().get(id=case_uuid, organization_id=organization_uuid)
    except ControlledPrivatePageCase.DoesNotExist as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_CASE_NOT_FOUND",
            "private-page case is unavailable in this organization",
        ) from exc
    authority = _assert_case_current(case)
    _capabilities, provider_binding_version = _provider_admission(
        page_provider,
        authority=authority,
    )
    from .controlled_private_page_content_services import (
        load_accepted_controlled_private_page_content_plan,
    )

    plan = load_accepted_controlled_private_page_content_plan(case=case)
    modules = _review_module(case, plan)
    request, logical_operation_id, idempotency_key, request_hash = _build_request(
        case,
        modules,
        plan,
    )
    replay = _claim_materialization(
        case_id=case.id,
        request_hash=request_hash,
        logical_operation_id=logical_operation_id,
        idempotency_key=idempotency_key,
    )
    if replay is not None:
        return replay
    created: ControlledPrivatePageVersionResultV1 | None = None
    preview: ControlledPrivatePagePreviewVersion | None = None
    provider_call_count = 0
    try:
        _fence_provider_call(
            case_id=case.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            attempt=1,
            operation="CREATE",
        )
        provider_call_count = 1
        created = ControlledPrivatePageVersionResultV1.model_validate(
            page_provider.create_controlled_private_page(request)
        )
        _validate_created(created, request=request)
        _record_created_provider_target(
            case_id=case.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            created=created,
        )
        preview = _persist_created_preview(
            case_id=case.id,
            provider_binding_version=provider_binding_version,
            origin=origin,
            created=created,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            plan=plan,
        )
        _fence_provider_call(
            case_id=case.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            attempt=2,
            operation="CONTROLLED_PUBLISH",
        )
        provider_call_count = 2
        published = PublishedPage.model_validate(page_provider.publish(created.page_version_id))
        _validate_published(created, published)
        _mark_validating(preview_id=preview.id)
        _fence_provider_call(
            case_id=case.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            attempt=3,
            operation="VALIDATE",
        )
        provider_call_count = 3
        validated = PageValidationResult.model_validate(
            page_provider.validate(created.page_version_id)
        )
        _validate_ready(created, published, validated)
        return _commit_ready(
            case_id=case.id,
            preview_id=preview.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            validated=validated,
        )
    except Exception as exc:
        reason_code = str(getattr(exc, "reason_code", getattr(exc, "code", type(exc).__name__)))
        disabled = False
        if preview is not None:
            closed = close_controlled_private_page_preview(
                organization_id=organization_uuid,
                preview_version_id=preview.id,
                reason_code="PROVIDER_RECONCILIATION",
            )
            try:
                provider_call_count = min(provider_call_count + 1, 4)
                drained = drain_controlled_private_page_disable_outbox(
                    outbox_id=closed.outbox_id,
                    page_provider=page_provider,
                )
                disabled = drained.provider_disabled
            except ControlledPrivatePageError:
                disabled = False
        elif created is not None:
            # A valid CREATE response can precede a local validation/insert
            # failure.  The Provider ref was durably recorded above; make one
            # bounded compensation attempt now and retain UNKNOWN for replayed
            # reconciliation if it fails.
            try:
                provider_call_count = min(provider_call_count + 1, 4)
                page_provider.disable(
                    created.page_version_id,
                    "PROVIDER_RECONCILIATION",
                )
                disabled = True
            except Exception:
                disabled = False
        _mark_failed_operation(
            organization_id=organization_uuid,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            error_code=reason_code,
            unknown=(created is not None and not disabled),
        )
        if isinstance(exc, ControlledPrivatePageError):
            exc.provider_call_count = provider_call_count
            raise
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_PROVIDER_FAILED",
            f"Catalog page Provider failed closed ({reason_code})",
            provider_call_count=provider_call_count,
        ) from exc


def reconcile_orphaned_controlled_private_page(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
    page_provider: ControlledPrivatePageProvider,
) -> ControlledPrivatePageOrphanReconciliationResult:
    """Disable a CREATE target whose local Preview insert never committed."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    case_uuid = _uuid(case_id, field_name="case_id")
    idempotency_key = f"controlled-private-page:{case_uuid}:v1"
    with transaction.atomic():
        try:
            case = (
                _case_queryset()
                .select_for_update(of=("self",))
                .get(
                    id=case_uuid,
                    organization_id=organization_uuid,
                )
            )
            record = IdempotencyRecord.objects.select_for_update().get(
                organization_id=organization_uuid,
                idempotency_key=idempotency_key,
                operation_type=CONTROLLED_PRIVATE_PAGE_OPERATION_V1,
                target_entity_id__isnull=True,
                status=IdempotencyStatus.UNKNOWN,
            )
        except (ControlledPrivatePageCase.DoesNotExist, IdempotencyRecord.DoesNotExist) as exc:
            raise ControlledPrivatePageError(
                "CONTROLLED_PRIVATE_PAGE_ORPHAN_NOT_FOUND",
                "no unreconciled Catalog CREATE target exists for this case",
            ) from exc
        prefix = "catalog-page-version:"
        if not record.result_ref.startswith(prefix):
            _fail(
                "CONTROLLED_PRIVATE_PAGE_ORPHAN_LEDGER_INVALID",
                "orphan idempotency ledger does not preserve the Provider ref",
            )
        provider_ref = record.result_ref[len(prefix) :]
        if not provider_ref or _IDENTIFIER.fullmatch(provider_ref) is None:
            _fail(
                "CONTROLLED_PRIVATE_PAGE_ORPHAN_LEDGER_INVALID",
                "orphan Provider ref is invalid",
            )
        authority = _authority_for_mandate(case.mandate)
        _provider_admission(page_provider, authority=authority)
    try:
        page_provider.disable(provider_ref, "PROVIDER_RECONCILIATION")
    except Exception as exc:
        raise ControlledPrivatePageError(
            "CONTROLLED_PRIVATE_PAGE_DISABLE_FAILED",
            "orphan Catalog preview disable failed closed",
            provider_call_count=1,
        ) from exc
    with transaction.atomic():
        updated = IdempotencyRecord.objects.filter(
            id=record.id,
            organization_id=organization_uuid,
            target_entity_id__isnull=True,
            status=IdempotencyStatus.UNKNOWN,
            result_ref=f"catalog-page-version:{provider_ref}",
        ).update(
            status=IdempotencyStatus.FAILED,
            error_code="PRIVATE_PAGE_ORPHAN_DISABLED",
            completed_at=timezone.now(),
            updated_at=timezone.now(),
        )
        if updated != 1:
            _fail(
                "CONTROLLED_PRIVATE_PAGE_ORPHAN_LEDGER_DRIFT",
                "orphan ledger changed during Provider reconciliation",
            )
    return ControlledPrivatePageOrphanReconciliationResult(
        case_id=case_uuid,
        provider_page_version_ref=provider_ref,
        provider_disabled=True,
    )


__all__ = [
    "CONTROLLED_PRIVATE_PAGE_CASE_SCHEMA_V1",
    "CONTROLLED_PRIVATE_PAGE_DISCLOSURE_ZH",
    "CONTROLLED_PRIVATE_PAGE_OPERATION_V1",
    "ControlledPrivatePageCaseResult",
    "ControlledPrivatePageDisableResult",
    "ControlledPrivatePageError",
    "ControlledPrivatePageMaterializationResult",
    "ControlledPrivatePageOrphanReconciliationResult",
    "close_controlled_private_page_preview",
    "close_controlled_private_page_previews_for_mandate",
    "controlled_private_page_preview_url",
    "drain_controlled_private_page_disable_outbox",
    "materialize_controlled_private_page",
    "prepare_controlled_private_page_case",
    "reconcile_orphaned_controlled_private_page",
    "select_due_controlled_private_page_disable_outbox_ids",
]
