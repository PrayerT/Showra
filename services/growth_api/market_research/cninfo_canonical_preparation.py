"""Pre-I/O canonical Binding/Admission/Study preparation for CNInfo Search.

The operation accepts only an existing deterministic research-only
``ProductMarketHypothesis``.  It never materializes or edits a hypothesis,
never starts a SearchAttempt and never invokes the Provider.  V1 preserves
the immutable one-round replay contract; V2 freezes exactly one source round
plus one observation-bound target follow-up.  Both return refs/hashes only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import transaction

from market_research.models import SearchProviderBinding, canonical_sha256
from market_research.services import (
    MarketResearchConflict,
    create_live_shadow_study,
    create_search_provider_binding,
    issue_search_provider_admission,
    search_provider_binding_fingerprint,
)
from portfolio.live_hypothesis_services import (
    LIVE_RESEARCH_HYPOTHESIS_SCORE_EFFECT,
    NO_OUTBOUND_CHANNEL,
)
from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
)
from providers.cninfo_canonical_search import (
    CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
    CninfoCanonicalSearchProviderV1,
)
from providers.contracts import ExecutionMode
from providers.registry import ProviderRegistry, RegistryPurpose
from team_runtime.models import RuntimeObservedState, TeamRuntimeBinding
from teams.models import GrowthMandate


class CninfoCanonicalPreparationConflict(MarketResearchConflict):
    """Stable pre-I/O failure code."""


@dataclass(frozen=True, slots=True)
class CninfoCanonicalPreparationRefsV1:
    organization_id: UUID
    provider_binding_id: UUID
    provider_binding_fingerprint: str
    provider_registry_hash: str
    provider_capabilities_hash: str
    source_policy_hash: str
    network_policy_hash: str
    provider_admission_id: UUID
    provider_admission_hash: str
    study_id: UUID
    study_key: str
    study_research_scope_hash: str
    study_schedule_hash: str
    study_planned_round_count: int
    study_multiround_authority_hash: str
    product_snapshot_id: UUID
    product_snapshot_hash: str
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: str
    product_market_hypothesis_id: UUID
    product_market_hypothesis_hash: str
    runtime_binding_id: UUID
    runtime_activation_epoch: int
    runtime_generation: int
    mandate_id: UUID
    mandate_version: int
    provider_call_count: int = 0
    source_fetch_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


def _fail(code: str) -> None:
    raise CninfoCanonicalPreparationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _aware(value: datetime, *, code: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        _fail(code)
    return value


def _assert_selected_lineage(
    *,
    organization_id: UUID,
    product_snapshot_id: UUID,
    product_snapshot_hash: str,
    product_promotion_assessment_id: UUID,
    product_promotion_assessment_hash: str,
    product_market_hypothesis_id: UUID,
    product_market_hypothesis_hash: str,
    mandate_id: UUID,
    mandate_version: int,
    runtime_binding_id: UUID,
    runtime_activation_epoch: int,
    runtime_generation: int,
) -> tuple[
    ProductSnapshot,
    ProductPromotionAssessment,
    ProductMarketHypothesis,
    GrowthMandate,
]:
    try:
        product = ProductSnapshot.objects.select_related("portfolio_snapshot__team_run").get(
            id=product_snapshot_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE.value,
            simulation=False,
        )
        assessment = ProductPromotionAssessment.objects.get(
            id=product_promotion_assessment_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE.value,
            simulation=False,
        )
        hypothesis = ProductMarketHypothesis.objects.get(
            id=product_market_hypothesis_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE.value,
            simulation=False,
        )
        mandate = GrowthMandate.objects.get(
            id=mandate_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE.value,
        )
        runtime = TeamRuntimeBinding.objects.get(
            id=runtime_binding_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE.value,
            simulation=False,
        )
    except (
        ProductSnapshot.DoesNotExist,
        ProductPromotionAssessment.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
    ):
        _fail("CNINFO_CANONICAL_PREPARATION_LINEAGE_NOT_FOUND")

    rationale = hypothesis.selection_rationale
    source_run = product.portfolio_snapshot.team_run
    if (
        product.content_hash != product_snapshot_hash
        or assessment.content_hash != product_promotion_assessment_hash
        or hypothesis.content_hash != product_market_hypothesis_hash
        or assessment.status != ProductPromotionStatus.READY
        or assessment.rule_bundle_version != "STRICT_V2"
        or assessment.product_snapshot_id != product.id
        or hypothesis.status != ProductMarketHypothesisStatus.SELECTED
        or hypothesis.stale_reason_codes != []
        or hypothesis.product_snapshot_id != product.id
        or hypothesis.product_promotion_assessment_id != assessment.id
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate_version
        or mandate.version != mandate_version
        or hypothesis.preferred_channel != NO_OUTBOUND_CHANNEL
        or not isinstance(rationale, dict)
        or rationale.get("decision_authority") != "DETERMINISTIC_LIVE_RESEARCH_SELECTION_SERVICE"
        or rationale.get("research_only") is not True
        or rationale.get("customer_side_effects") is not False
        or rationale.get("delivery_authorization") != "NONE"
        or rationale.get("score_effect") != LIVE_RESEARCH_HYPOTHESIS_SCORE_EFFECT
        or source_run.runtime_binding_id != runtime.id
        or source_run.mandate_id != mandate.id
        or source_run.mandate_version != mandate_version
        or runtime.mandate_id != mandate.id
        or runtime.mandate_version != mandate_version
        or runtime.activation_epoch != runtime_activation_epoch
        or runtime.generation != runtime_generation
        or runtime.desired_state != "RUNNING"
        or runtime.observed_state != RuntimeObservedState.RUNNING
    ):
        _fail("CNINFO_CANONICAL_PREPARATION_LINEAGE_MISMATCH")
    return product, assessment, hypothesis, mandate


def _prepare_cninfo_canonical_search_study(
    *,
    organization_id: UUID | str,
    provider: CninfoCanonicalSearchProviderV1,
    binding_version: str,
    binding_admitted_at: datetime,
    binding_expires_at: datetime,
    admission_key: str,
    admission_issuer_id: str,
    admission_expires_at: datetime,
    study_key: str,
    study_admitted_at: datetime,
    study_expires_at: datetime,
    scheduled_rounds: tuple[datetime, ...],
    multiround_authority_document: dict[str, object] | None,
    multiround_authority_hash: str,
    multiround_authority_template_document: dict[str, object] | None,
    multiround_authority_template_hash: str,
    initial_query_strategy_hash: str,
    product_snapshot_id: UUID | str,
    product_snapshot_hash: str,
    product_promotion_assessment_id: UUID | str,
    product_promotion_assessment_hash: str,
    product_market_hypothesis_id: UUID | str,
    product_market_hypothesis_hash: str,
    mandate_id: UUID | str,
    mandate_version: int,
    runtime_binding_id: UUID | str,
    runtime_activation_epoch: int,
    runtime_generation: int,
    approved_query_plan_scope: dict[str, object] | None,
    request_limit_per_minute: int = 10,
    reservation_ttl_seconds: int = 30,
    budget_limit_micros: int = 0,
) -> CninfoCanonicalPreparationRefsV1:
    """Persist the official Search authority graph without any Provider call."""

    if not isinstance(provider, CninfoCanonicalSearchProviderV1):
        _fail("CNINFO_CANONICAL_PREPARATION_PROVIDER_INVALID")
    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_CANONICAL_PREPARATION_ORGANIZATION_INVALID",
    )
    product_uuid = _uuid(
        product_snapshot_id,
        code="CNINFO_CANONICAL_PREPARATION_PRODUCT_INVALID",
    )
    assessment_uuid = _uuid(
        product_promotion_assessment_id,
        code="CNINFO_CANONICAL_PREPARATION_ASSESSMENT_INVALID",
    )
    hypothesis_uuid = _uuid(
        product_market_hypothesis_id,
        code="CNINFO_CANONICAL_PREPARATION_HYPOTHESIS_INVALID",
    )
    mandate_uuid = _uuid(
        mandate_id,
        code="CNINFO_CANONICAL_PREPARATION_MANDATE_INVALID",
    )
    runtime_uuid = _uuid(
        runtime_binding_id,
        code="CNINFO_CANONICAL_PREPARATION_RUNTIME_INVALID",
    )
    for timestamp, code in (
        (binding_admitted_at, "CNINFO_CANONICAL_BINDING_ADMITTED_AT_INVALID"),
        (binding_expires_at, "CNINFO_CANONICAL_BINDING_EXPIRES_AT_INVALID"),
        (admission_expires_at, "CNINFO_CANONICAL_ADMISSION_EXPIRES_AT_INVALID"),
        (study_admitted_at, "CNINFO_CANONICAL_STUDY_ADMITTED_AT_INVALID"),
        (study_expires_at, "CNINFO_CANONICAL_STUDY_EXPIRES_AT_INVALID"),
        *(
            (scheduled_for, "CNINFO_CANONICAL_SCHEDULED_FOR_INVALID")
            for scheduled_for in scheduled_rounds
        ),
    ):
        _aware(timestamp, code=code)
    if (
        not scheduled_rounds
        or len(scheduled_rounds) > 2
        or len(set(scheduled_rounds)) != len(scheduled_rounds)
        or tuple(sorted(scheduled_rounds)) != scheduled_rounds
        or binding_admitted_at > study_admitted_at
        or binding_expires_at < study_expires_at
        or admission_expires_at < study_expires_at
        or any(
            not study_admitted_at <= scheduled_for < study_expires_at
            for scheduled_for in scheduled_rounds
        )
        or budget_limit_micros != 0
        or (
            len(scheduled_rounds) == 1
            and any(
                (
                    multiround_authority_document is not None,
                    bool(multiround_authority_hash),
                    multiround_authority_template_document is not None,
                    bool(multiround_authority_template_hash),
                )
            )
        )
        or (
            len(scheduled_rounds) == 2
            and (
                (multiround_authority_document is None)
                == (multiround_authority_template_document is None)
                or bool(multiround_authority_hash) != (multiround_authority_document is not None)
                or bool(multiround_authority_template_hash)
                != (multiround_authority_template_document is not None)
            )
        )
    ):
        _fail("CNINFO_CANONICAL_PREPARATION_AUTHORITY_WINDOW_MISMATCH")

    product, assessment, hypothesis, mandate = _assert_selected_lineage(
        organization_id=organization_uuid,
        product_snapshot_id=product_uuid,
        product_snapshot_hash=product_snapshot_hash,
        product_promotion_assessment_id=assessment_uuid,
        product_promotion_assessment_hash=product_promotion_assessment_hash,
        product_market_hypothesis_id=hypothesis_uuid,
        product_market_hypothesis_hash=product_market_hypothesis_hash,
        mandate_id=mandate_uuid,
        mandate_version=mandate_version,
        runtime_binding_id=runtime_uuid,
        runtime_activation_epoch=runtime_activation_epoch,
        runtime_generation=runtime_generation,
    )

    capabilities = provider.capabilities()
    if (
        capabilities.descriptor.provider_id != CNINFO_CANONICAL_SEARCH_PROVIDER_ID
        or capabilities.customer_write_operations
        or not capabilities.descriptor.network_access
        or capabilities.descriptor.customer_side_effects
        or len(capabilities.source_policies) != 1
    ):
        _fail("CNINFO_CANONICAL_PREPARATION_CAPABILITY_MISMATCH")
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=provider.network_policy_hash(),
    )
    registry.register_live_search(provider)
    snapshot = registry.seal()
    source_policy = capabilities.source_policies[0]
    binding: SearchProviderBinding = create_search_provider_binding(
        organization_id=organization_uuid,
        registry_snapshot=snapshot,
        registration=snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=source_policy,
        binding_version=binding_version,
        admitted_at=binding_admitted_at,
        expires_at=binding_expires_at,
    )
    admission = issue_search_provider_admission(
        organization_id=organization_uuid,
        provider_binding_id=binding.id,
        admission_key=admission_key,
        issuer_id=admission_issuer_id,
        expires_at=admission_expires_at,
        request_limit_per_minute=request_limit_per_minute,
        cost_limit_micros_per_minute=0,
        max_cost_micros_per_request=0,
        reservation_ttl_seconds=reservation_ttl_seconds,
    )
    if len(scheduled_rounds) == 2 and multiround_authority_template_document is not None:
        template = multiround_authority_template_document
        template_schema = template.get("schema_version") if isinstance(template, dict) else None
        if (
            not isinstance(template, dict)
            or canonical_sha256(template) != multiround_authority_template_hash
            or template_schema
            not in {
                "showra.growth.live-research-study-schedule-template.v3",
                "showra.growth.live-research-study-schedule-template.v4",
            }
            or not isinstance(template.get("preparation_provider_snapshot_hash"), str)
            or not isinstance(template.get("canonical_study_provider_plan_hash"), str)
        ):
            _fail("CNINFO_CANONICAL_MULTIROUND_TEMPLATE_INVALID")
        if template_schema == "showra.growth.live-research-study-schedule-template.v4":
            frozen_query_scope = template.get("approved_query_plan_scope_document")
            frozen_query_scope_hash = template.get("approved_query_plan_scope_hash")
            if (
                not isinstance(frozen_query_scope, dict)
                or not isinstance(frozen_query_scope_hash, str)
                or canonical_sha256(frozen_query_scope) != frozen_query_scope_hash
                or approved_query_plan_scope != frozen_query_scope
                or frozen_query_scope.get("query_plan_ref") != template.get("query_plan_ref")
                or frozen_query_scope.get("query_plan_hash") != template.get("query_plan_hash")
            ):
                _fail("CNINFO_CANONICAL_QUERY_PLAN_SCOPE_INVALID")
        elif approved_query_plan_scope is not None:
            # Old V3 templates retain their original scope-v1/hash semantics.
            _fail("CNINFO_CANONICAL_QUERY_PLAN_SCOPE_VERSION_INVALID")
        authority = {
            key: value
            for key, value in template.items()
            if key
            not in {
                "preparation_provider_snapshot_hash",
                "canonical_study_provider_plan_hash",
            }
        }
        authority.update(
            {
                "schema_version": "showra.growth.live-research-study-schedule-extension.v2",
                "provider_binding_ref": f"search-provider-binding:{binding.id}",
                "provider_binding_fingerprint": search_provider_binding_fingerprint(binding),
                "source_policy_hash": binding.source_policy_hash,
                "network_policy_hash": binding.network_policy_hash,
            }
        )
        multiround_authority_document = authority
        multiround_authority_hash = canonical_sha256(authority)
    if len(scheduled_rounds) == 2:
        authority = multiround_authority_document
        expected_keys = {
            "schema_version",
            "authority_ref",
            "base_exact_preparation_ref",
            "base_exact_preparation_receipt_hash",
            "base_exact_preparation_request_hash",
            "base_study_plan_ref",
            "base_study_plan_hash",
            "mandate_ref",
            "mandate_version",
            "mandate_content_hash",
            "official_research_cycle_authority_ref",
            "official_research_cycle_authority_hash",
            "official_research_cycle_authority_document",
            "query_plan_ref",
            "query_plan_hash",
            "query_plan_artifact_ref",
            "query_plan_artifact_hash",
            "query_plan_application_ref",
            "query_plan_application_hash",
            "query_plan_application_service_version",
            "query_plan_application_policy_version",
            "risk_review_artifact_ref",
            "risk_review_hash",
            "risk_review_application_ref",
            "risk_review_application_hash",
            "risk_review_application_service_version",
            "risk_review_application_policy_version",
            "product_snapshot_ref",
            "product_snapshot_hash",
            "provider_binding_ref",
            "provider_binding_fingerprint",
            "source_policy_hash",
            "network_policy_hash",
            "geographic_regions",
            "planned_round_count",
            "scheduled_rounds",
            "followup_round_count",
            "followup_operation_kind",
            "followup_query_authority",
            "followup_region_policy",
            "followup_product_policy",
            "followup_provider_policy",
            "max_followup_pages",
            "budget_limit_micros",
            "customer_side_effect_count",
            "external_write_count",
        }
        if approved_query_plan_scope is not None:
            expected_keys.update(
                {
                    "approved_query_plan_scope_document",
                    "approved_query_plan_scope_hash",
                }
            )
        cycle_document = mandate.portfolio_scope.get("official_research_cycle")
        cycle_hash = (
            canonical_sha256(cycle_document).removeprefix("sha256:")
            if isinstance(cycle_document, dict)
            else ""
        )
        if (
            not isinstance(authority, dict)
            or set(authority) != expected_keys
            or canonical_sha256(authority) != multiround_authority_hash
            or authority.get("schema_version")
            != "showra.growth.live-research-study-schedule-extension.v2"
            or authority.get("planned_round_count") != 2
            or authority.get("mandate_ref") != f"growth-mandate:{mandate.id}:v{mandate.version}"
            or authority.get("mandate_version") != mandate.version
            or authority.get("official_research_cycle_authority_document") != cycle_document
            or authority.get("official_research_cycle_authority_hash") != cycle_hash
            or authority.get("official_research_cycle_authority_ref")
            != f"official-research-cycle-authority:{cycle_hash[:32]}"
            or not isinstance(cycle_document, dict)
            or cycle_document.get("enabled") is not True
            or cycle_document.get("research_lane") != "CNINFO_OFFICIAL_DISCLOSURE_ONLY"
            or cycle_document.get("max_rounds", 0) < 2
            or cycle_document.get("max_search_calls_total", 0) < 2
            or cycle_document.get("monetary_cost_limit_micros") != 0
            or cycle_document.get("qualification_grant_limit") != 0
            or cycle_document.get("provider_send_limit") != 0
            or cycle_document.get("customer_side_effect_limit") != 0
            or cycle_document.get("external_write_limit") != 0
            or authority.get("scheduled_rounds")
            != [item.isoformat().replace("+00:00", "Z") for item in scheduled_rounds]
            or authority.get("product_snapshot_hash")
            != product.content_hash.removeprefix("sha256:")
            or authority.get("provider_binding_ref") != f"search-provider-binding:{binding.id}"
            or authority.get("provider_binding_fingerprint")
            != search_provider_binding_fingerprint(binding)
            or authority.get("source_policy_hash") != binding.source_policy_hash
            or authority.get("network_policy_hash") != binding.network_policy_hash
            or authority.get("geographic_regions") != [hypothesis.geographic_region]
            or authority.get("followup_round_count") != 1
            or authority.get("followup_operation_kind")
            != "RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"
            or authority.get("followup_query_authority")
            != "DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"
            or authority.get("followup_region_policy") != "SAME_FROZEN_STUDY_REGION"
            or authority.get("followup_product_policy") != "SAME_FROZEN_PRODUCT_TERMS"
            or authority.get("followup_provider_policy") != "SAME_FROZEN_OFFICIAL_PROVIDER"
            or authority.get("max_followup_pages") != 1
            or authority.get("budget_limit_micros") != 0
            or authority.get("customer_side_effect_count") != 0
            or authority.get("external_write_count") != 0
            or (
                approved_query_plan_scope is not None
                and (
                    authority.get("approved_query_plan_scope_document") != approved_query_plan_scope
                    or canonical_sha256(approved_query_plan_scope)
                    != authority.get("approved_query_plan_scope_hash")
                )
            )
        ):
            _fail("CNINFO_CANONICAL_MULTIROUND_AUTHORITY_INVALID")
    study = create_live_shadow_study(
        organization_id=organization_uuid,
        study_key=study_key,
        product_snapshot_id=product.id,
        product_promotion_assessment_id=assessment.id,
        product_market_hypothesis_id=hypothesis.id,
        provider_binding_id=binding.id,
        mandate_id=mandate_uuid,
        runtime_binding_id=runtime_uuid,
        planned_round_count=len(scheduled_rounds),
        schedule_document={
            "rounds": [
                {
                    "round_number": round_number,
                    "scheduled_for": scheduled_for.isoformat(),
                }
                for round_number, scheduled_for in enumerate(
                    scheduled_rounds,
                    start=1,
                )
            ]
        },
        multiround_authority_document=multiround_authority_document,
        multiround_authority_hash=multiround_authority_hash,
        initial_query_strategy_hash=initial_query_strategy_hash,
        budget_limit_micros=0,
        admitted_at=study_admitted_at,
        expires_at=study_expires_at,
        approved_query_plan_scope=approved_query_plan_scope,
    )
    return CninfoCanonicalPreparationRefsV1(
        organization_id=organization_uuid,
        provider_binding_id=binding.id,
        provider_binding_fingerprint=search_provider_binding_fingerprint(binding),
        provider_registry_hash=binding.registry_snapshot_hash,
        provider_capabilities_hash=binding.capability_hash,
        source_policy_hash=binding.source_policy_hash,
        network_policy_hash=binding.network_policy_hash,
        provider_admission_id=admission.id,
        provider_admission_hash=admission.admission_hash,
        study_id=study.id,
        study_key=study.study_key,
        study_research_scope_hash=study.research_scope_hash,
        study_schedule_hash=study.schedule_hash,
        study_planned_round_count=study.planned_round_count,
        study_multiround_authority_hash=study.multiround_authority_hash,
        product_snapshot_id=product.id,
        product_snapshot_hash=product.content_hash,
        product_promotion_assessment_id=assessment.id,
        product_promotion_assessment_hash=assessment.content_hash,
        product_market_hypothesis_id=hypothesis.id,
        product_market_hypothesis_hash=hypothesis.content_hash,
        runtime_binding_id=runtime_uuid,
        runtime_activation_epoch=runtime_activation_epoch,
        runtime_generation=runtime_generation,
        mandate_id=mandate_uuid,
        mandate_version=mandate_version,
    )


@transaction.atomic
def prepare_cninfo_canonical_search_study_v1(
    *,
    organization_id: UUID | str,
    provider: CninfoCanonicalSearchProviderV1,
    binding_version: str,
    binding_admitted_at: datetime,
    binding_expires_at: datetime,
    admission_key: str,
    admission_issuer_id: str,
    admission_expires_at: datetime,
    study_key: str,
    study_admitted_at: datetime,
    study_expires_at: datetime,
    scheduled_for: datetime,
    initial_query_strategy_hash: str,
    product_snapshot_id: UUID | str,
    product_snapshot_hash: str,
    product_promotion_assessment_id: UUID | str,
    product_promotion_assessment_hash: str,
    product_market_hypothesis_id: UUID | str,
    product_market_hypothesis_hash: str,
    mandate_id: UUID | str,
    mandate_version: int,
    runtime_binding_id: UUID | str,
    runtime_activation_epoch: int,
    runtime_generation: int,
    request_limit_per_minute: int = 10,
    reservation_ttl_seconds: int = 30,
    budget_limit_micros: int = 0,
) -> CninfoCanonicalPreparationRefsV1:
    """Compatibility factory: freeze exactly one Search round."""

    return _prepare_cninfo_canonical_search_study(
        organization_id=organization_id,
        provider=provider,
        binding_version=binding_version,
        binding_admitted_at=binding_admitted_at,
        binding_expires_at=binding_expires_at,
        admission_key=admission_key,
        admission_issuer_id=admission_issuer_id,
        admission_expires_at=admission_expires_at,
        study_key=study_key,
        study_admitted_at=study_admitted_at,
        study_expires_at=study_expires_at,
        scheduled_rounds=(scheduled_for,),
        multiround_authority_document=None,
        multiround_authority_hash="",
        multiround_authority_template_document=None,
        multiround_authority_template_hash="",
        initial_query_strategy_hash=initial_query_strategy_hash,
        product_snapshot_id=product_snapshot_id,
        product_snapshot_hash=product_snapshot_hash,
        product_promotion_assessment_id=product_promotion_assessment_id,
        product_promotion_assessment_hash=product_promotion_assessment_hash,
        product_market_hypothesis_id=product_market_hypothesis_id,
        product_market_hypothesis_hash=product_market_hypothesis_hash,
        mandate_id=mandate_id,
        mandate_version=mandate_version,
        runtime_binding_id=runtime_binding_id,
        runtime_activation_epoch=runtime_activation_epoch,
        runtime_generation=runtime_generation,
        approved_query_plan_scope=None,
        request_limit_per_minute=request_limit_per_minute,
        reservation_ttl_seconds=reservation_ttl_seconds,
        budget_limit_micros=budget_limit_micros,
    )


@transaction.atomic
def prepare_cninfo_canonical_search_study_v2(
    *,
    organization_id: UUID | str,
    provider: CninfoCanonicalSearchProviderV1,
    binding_version: str,
    binding_admitted_at: datetime,
    binding_expires_at: datetime,
    admission_key: str,
    admission_issuer_id: str,
    admission_expires_at: datetime,
    study_key: str,
    study_admitted_at: datetime,
    study_expires_at: datetime,
    scheduled_rounds: tuple[datetime, datetime],
    multiround_authority_document: dict[str, object],
    multiround_authority_hash: str,
    initial_query_strategy_hash: str,
    product_snapshot_id: UUID | str,
    product_snapshot_hash: str,
    product_promotion_assessment_id: UUID | str,
    product_promotion_assessment_hash: str,
    product_market_hypothesis_id: UUID | str,
    product_market_hypothesis_hash: str,
    mandate_id: UUID | str,
    mandate_version: int,
    runtime_binding_id: UUID | str,
    runtime_activation_epoch: int,
    runtime_generation: int,
    request_limit_per_minute: int = 10,
    reservation_ttl_seconds: int = 30,
    budget_limit_micros: int = 0,
) -> CninfoCanonicalPreparationRefsV1:
    """Freeze exactly two rounds before any Search or Provider I/O."""

    if len(scheduled_rounds) != 2:
        _fail("CNINFO_CANONICAL_MULTIROUND_SCHEDULE_INVALID")
    return _prepare_cninfo_canonical_search_study(
        organization_id=organization_id,
        provider=provider,
        binding_version=binding_version,
        binding_admitted_at=binding_admitted_at,
        binding_expires_at=binding_expires_at,
        admission_key=admission_key,
        admission_issuer_id=admission_issuer_id,
        admission_expires_at=admission_expires_at,
        study_key=study_key,
        study_admitted_at=study_admitted_at,
        study_expires_at=study_expires_at,
        scheduled_rounds=scheduled_rounds,
        multiround_authority_document=multiround_authority_document,
        multiround_authority_hash=multiround_authority_hash,
        multiround_authority_template_document=None,
        multiround_authority_template_hash="",
        initial_query_strategy_hash=initial_query_strategy_hash,
        product_snapshot_id=product_snapshot_id,
        product_snapshot_hash=product_snapshot_hash,
        product_promotion_assessment_id=product_promotion_assessment_id,
        product_promotion_assessment_hash=product_promotion_assessment_hash,
        product_market_hypothesis_id=product_market_hypothesis_id,
        product_market_hypothesis_hash=product_market_hypothesis_hash,
        mandate_id=mandate_id,
        mandate_version=mandate_version,
        runtime_binding_id=runtime_binding_id,
        runtime_activation_epoch=runtime_activation_epoch,
        runtime_generation=runtime_generation,
        approved_query_plan_scope=None,
        request_limit_per_minute=request_limit_per_minute,
        reservation_ttl_seconds=reservation_ttl_seconds,
        budget_limit_micros=budget_limit_micros,
    )


@transaction.atomic
def prepare_cninfo_canonical_search_study_v3(
    *,
    multiround_authority_template_document: dict[str, object],
    multiround_authority_template_hash: str,
    scheduled_rounds: tuple[datetime, datetime],
    approved_query_plan_scope: dict[str, object] | None = None,
    **kwargs: object,
) -> CninfoCanonicalPreparationRefsV1:
    """Create canonical authority from a hash-closed virtual-provider template."""

    if len(scheduled_rounds) != 2:
        _fail("CNINFO_CANONICAL_MULTIROUND_SCHEDULE_INVALID")
    return _prepare_cninfo_canonical_search_study(
        **kwargs,
        scheduled_rounds=scheduled_rounds,
        multiround_authority_document=None,
        multiround_authority_hash="",
        multiround_authority_template_document=multiround_authority_template_document,
        multiround_authority_template_hash=multiround_authority_template_hash,
        approved_query_plan_scope=approved_query_plan_scope,
    )


__all__ = [
    "CninfoCanonicalPreparationConflict",
    "CninfoCanonicalPreparationRefsV1",
    "prepare_cninfo_canonical_search_study_v1",
    "prepare_cninfo_canonical_search_study_v2",
    "prepare_cninfo_canonical_search_study_v3",
]
