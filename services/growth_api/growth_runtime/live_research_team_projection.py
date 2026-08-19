"""Deterministic PostgreSQL projections for Agent-led LIVE research.

This module is the only production adapter that turns immutable Growth truth
rows and accepted predecessor Artifacts into bounded PydanticAI inputs.  It
does not call a model, Search Provider, SourceFetch Provider, or customer-side
system, and it never upgrades a research hypothesis into a verified account.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable

from django.db.models import QuerySet

from portfolio.models import (
    LiveProductSnapshot,
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
)
from teams.models import ExecutionMode, GrowthMandate

from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    LiveResearchAgentLineageV2,
    MarketResearchFitV2,
    MarketResearchReviewV2,
    QueryPlanRiskReviewV2,
    RoundMetricsProjectionV2,
    SafeProductCandidateProjectionV2,
    canonical_live_research_agent_hash,
)
from .live_research_official_search import (
    LiveResearchOfficialSearchExecutionResultV1,
)
from .live_research_product_truth_contracts import LiveResearchProductTruthReceiptV1
from .live_research_team_agents import (
    LiveAccountResearcherInputV2,
    LiveExperimentManagerInputV2,
    LiveGrowthLeadInputV2,
    LiveMarketResearcherInputV2,
    LivePortfolioStrategistInputV2,
    LiveQueryPlanRiskReviewerInputV2,
    LiveResearchAgentExecutionInputV2,
    LiveResearchAgentInputLoadRequestV2,
    LiveResearchSearchStageReceiptV2,
    LiveSourceVerifierChildBridgeV2,
)
from .live_research_team_contracts import (
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
)
from .live_research_team_django_port import (
    LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1,
    LIVE_RESEARCH_DOUBAO_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
    LiveResearchAgentInputProjectionServiceV2,
    LiveResearchTeamPersistenceConflict,
    ResolvedLiveResearchSubjectV1,
    _deterministic_query_plan_gate,
    _pending_source_summary_ref,
)
from .pilot_official_evidence import PilotOfficialEvidenceBundleV1
from .source_verifier_contracts import SourceVerifierRunInputV3

_HASH_PATTERN = re.compile(r"^(?:sha256:)?([a-f0-9]{64})$")
_CJK_PATTERN = re.compile(r"[\u3400-\u9fff]")
_ONLY_CJK_PATTERN = re.compile(r"^[\u3400-\u9fff]+$")
_QUERY_TERM_SPLIT_PATTERN = re.compile(r"(?:以及|用于|及|与|和|用|[，,、；;。/])")
_QUERY_TERM_TRAILING_QUALIFIER_PATTERN = re.compile(r"[（(][^（）()]{1,24}[）)]$")
_QUERY_TERM_GENERIC_SUFFIXES = (
    "候选应用",
    "参考应用",
    "应用场景",
    "零部件",
    "产品族",
    "组件",
    "总成",
    "部件",
    "产品",
    "应用",
)
_LIVE_OPERATIONAL_MATERIALIZATION_SCHEMA = "live-operational-materialization-v1"


def _reject(reason_code: str, message: str) -> None:
    raise LiveResearchTeamPersistenceConflict(reason_code, message)


def _raw_hash(value: object, *, field: str) -> str:
    match = _HASH_PATTERN.fullmatch(str(value))
    if match is None:
        _reject("LIVE_RESEARCH_PROJECTION_HASH_INVALID", f"{field} is not sha256")
    return match.group(1)


def _uuid_from_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _reject("LIVE_RESEARCH_PROJECTION_REF_INVALID", f"{field} has the wrong prefix")
    candidate = value.removeprefix(marker).split(":", 1)[0]
    try:
        parsed = uuid.UUID(candidate)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PROJECTION_REF_INVALID",
            f"{field} has no canonical UUID",
        ) from exc
    if candidate != str(parsed):
        _reject("LIVE_RESEARCH_PROJECTION_REF_INVALID", f"{field} UUID is not canonical")
    return parsed


def _unique_texts(
    values: Iterable[object],
    *,
    limit: int,
    field: str,
    max_length: int = 240,
) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if not isinstance(value, str):
            _reject("LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID", f"{field} is not text")
        normalized = value.strip()
        if not normalized or len(normalized) > max_length:
            _reject("LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID", f"{field} is out of bounds")
        if normalized not in result:
            result.append(normalized)
        if len(result) == limit:
            break
    return tuple(result)


def _reference_values(
    values: Iterable[object],
    *,
    key: str,
    prefix: str,
    limit: int,
) -> tuple[str, ...]:
    refs: list[str] = []
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get(key), str):
            _reject(
                "LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID",
                f"Catalog {prefix} entry has no stable {key}",
            )
        raw = value[key]
        try:
            canonical = str(uuid.UUID(raw))
        except (AttributeError, TypeError, ValueError):
            # Catalog claim IDs are versioned stable references but older
            # contracts permit non-UUID identifiers.  Keep the value only when
            # it is already safe for the closed Reference grammar.
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,180}", raw):
                _reject(
                    "LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID",
                    f"Catalog {key} is not a stable reference",
                )
            canonical = raw
        ref = f"{prefix}:{canonical}"
        if ref not in refs:
            refs.append(ref)
        if len(refs) == limit:
            break
    return tuple(refs)


def _lineage(
    request: LiveResearchAgentInputLoadRequestV2,
    *,
    mandate: GrowthMandate,
) -> tuple[LiveResearchAgentLineageV2, TeamWorkItem, TeamRun]:
    work_item_id = _uuid_from_ref(
        request.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    team_run_id = _uuid_from_ref(request.team_run_id, prefix="team-run", field="team_run_id")
    try:
        work_item = TeamWorkItem.objects.select_related("team_run").get(
            id=work_item_id,
            team_run_id=team_run_id,
            organization_id=mandate.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            assigned_role=request.role.value,
        )
    except TeamWorkItem.DoesNotExist as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PROJECTION_WORK_ITEM_MISMATCH",
            "Agent projection WorkItem is outside the immutable TeamRun",
        ) from exc
    lineage = LiveResearchAgentLineageV2(
        organization_id=request.organization_id,
        team_run_id=request.team_run_id,
        work_item_ref=request.work_item_ref,
        mandate_ref=request.mandate_ref,
        mandate_content_hash=request.mandate_content_hash,
        subject_ref=request.subject_ref,
        subject_content_hash=request.subject_content_hash,
        prompt_bundle_version=work_item.prompt_version,
        model_bundle_version=work_item.model_snapshot,
        toolset_version=work_item.toolset_version,
        policy_bundle_version="live-research-agent-application.v2",
    )
    return lineage, work_item, work_item.team_run


def _candidate_from_assessment(assessment: object) -> SafeProductCandidateProjectionV2:
    product = assessment.product_snapshot
    if product is None:
        _reject("LIVE_RESEARCH_READY_PRODUCT_MISSING", "READY assessment has no snapshot")
    verified_values: list[object] = []
    inferred_values: list[object] = []
    for value in product.applications:
        if not isinstance(value, dict):
            _reject(
                "LIVE_RESEARCH_READY_PRODUCT_INVALID",
                "READY product has a malformed application projection",
            )
        epistemic_type = value.get("epistemic_type")
        if epistemic_type == "VERIFIED_FACT":
            verified_values.append(value.get("value"))
        elif epistemic_type == "SUPPORTED_INFERENCE":
            inferred_values.append(value.get("value"))
        else:
            _reject(
                "LIVE_RESEARCH_READY_PRODUCT_INVALID",
                "READY product application contains HYPOTHESIS, UNKNOWN, or an invalid type",
            )
    verified_application_facts = _unique_texts(
        verified_values,
        limit=8,
        field="verified application value",
    )
    inference_limit = 8 - len(verified_application_facts)
    supported_application_inferences = (
        _unique_texts(
            inferred_values,
            limit=inference_limit,
            field="supported application inference",
        )
        if inference_limit > 0
        else ()
    )
    if not verified_application_facts and not supported_application_inferences:
        _reject(
            "LIVE_RESEARCH_READY_PRODUCT_INVALID",
            "READY product has no verified or supported application",
        )
    approved_claim_refs = _reference_values(
        product.approved_claims,
        key="claim_id",
        prefix="catalog-approved-claim",
        limit=16,
    )
    evidence_refs = _reference_values(
        product.evidence_refs,
        key="evidence_id",
        prefix="catalog-evidence",
        limit=16,
    )
    if not evidence_refs:
        _reject("LIVE_RESEARCH_READY_PRODUCT_INVALID", "READY product has no evidence refs")
    category = product.category
    if not isinstance(category, str) or not category.strip() or len(category.strip()) > 240:
        _reject("LIVE_RESEARCH_READY_PRODUCT_INVALID", "READY product category is invalid")
    product_name = product.product_name
    if not isinstance(product_name, str) or not product_name.strip() or len(product_name) > 240:
        _reject("LIVE_RESEARCH_READY_PRODUCT_INVALID", "READY product name is invalid")
    return SafeProductCandidateProjectionV2(
        catalog_product_ref=f"catalog-product:{assessment.catalog_product_id}",
        product_snapshot_ref=f"growth-product-snapshot:{product.id}",
        product_snapshot_hash=_raw_hash(
            product.content_hash,
            field="product_snapshot.content_hash",
        ),
        promotion_assessment_ref=f"product-promotion-assessment:{assessment.id}",
        promotion_assessment_hash=_raw_hash(
            assessment.content_hash,
            field="promotion_assessment.content_hash",
        ),
        product_name=product_name.strip(),
        product_category=category.strip(),
        verified_application_facts=verified_application_facts,
        supported_application_inferences=supported_application_inferences,
        approved_claim_refs=approved_claim_refs,
        evidence_refs=evidence_refs,
    )


def _matches_blocked_industry(value: str, blocked_industries: Iterable[object]) -> bool:
    normalized_value = " ".join(value.casefold().split())
    for blocked in blocked_industries:
        if not isinstance(blocked, str):
            _reject(
                "LIVE_RESEARCH_MANDATE_SCOPE_INVALID",
                "blocked industry scope contains a non-text value",
            )
        normalized_blocked = " ".join(blocked.casefold().split())
        if normalized_blocked and (
            normalized_blocked in normalized_value or normalized_value in normalized_blocked
        ):
            return True
    return False


def _latest_by_product(rows: Iterable[object]) -> dict[str, object]:
    selected: dict[str, object] = {}
    for value in rows:
        key = str(value.catalog_product_id)
        if key in selected:
            _reject(
                "LIVE_RESEARCH_OPERATIONAL_MATERIALIZATION_INVALID",
                "one operational materialization contains duplicate product assessments",
            )
        selected[key] = value
    return selected


def _latest_operational_materialization_run(
    mandate: GrowthMandate,
    *,
    runtime_binding_id: uuid.UUID,
) -> TeamRun:
    source_run = (
        TeamRun.objects.filter(
            organization_id=mandate.organization_id,
            mandate=mandate,
            mandate_version=mandate.version,
            runtime_binding_id=runtime_binding_id,
            status=TeamRunStatus.COMPLETED,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            usage__schema=_LIVE_OPERATIONAL_MATERIALIZATION_SCHEMA,
        )
        .order_by("-completed_at", "-created_at", "-id")
        .first()
    )
    if source_run is None or source_run.portfolio_snapshot_id is None:
        _reject(
            "LIVE_RESEARCH_OPERATIONAL_MATERIALIZATION_REQUIRED",
            "current Binding has no completed operational product-truth materialization",
        )
    return source_run


def _operational_assessments(
    mandate: GrowthMandate,
    *,
    runtime_binding_id: uuid.UUID,
    receipt: LiveResearchProductTruthReceiptV1,
) -> QuerySet[ProductPromotionAssessment]:
    source_run = _latest_operational_materialization_run(
        mandate,
        runtime_binding_id=runtime_binding_id,
    )
    receipt_run_id = _uuid_from_ref(
        receipt.materialization_team_run_ref,
        prefix="team-run",
        field="materialization_team_run_ref",
    )
    portfolio_id = _uuid_from_ref(
        receipt.portfolio_snapshot_ref,
        prefix="portfolio-snapshot",
        field="portfolio_snapshot_ref",
    )
    portfolio = PortfolioSnapshot.objects.filter(
        id=portfolio_id,
        organization_id=mandate.organization_id,
        team_run=source_run,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id__isnull=True,
    ).first()
    if (
        source_run.id != receipt_run_id
        or source_run.portfolio_snapshot_id != portfolio_id
        or portfolio is None
        or _raw_hash(portfolio.content_hash, field="portfolio_snapshot.content_hash")
        != _raw_hash(receipt.portfolio_snapshot_hash, field="product_truth.portfolio_hash")
    ):
        _reject(
            "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_STALE",
            "product-truth receipt is not the latest exact materialization lineage",
        )
    assessment_ids = tuple(
        _uuid_from_ref(
            value.assessment_ref,
            prefix="product-promotion-assessment",
            field="product_truth.assessment_ref",
        )
        for value in receipt.assessments
    )
    return (
        ProductPromotionAssessment.objects.filter(
            id__in=assessment_ids,
            organization_id=mandate.organization_id,
            mandate=mandate,
            mandate_version=mandate.version,
            team_run=source_run,
            portfolio_snapshot_id=source_run.portfolio_snapshot_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            rule_bundle_version="STRICT_V2",
            catalog_product_id__in=mandate.allowed_product_ids,
        )
        .select_related("product_snapshot")
        .order_by("catalog_product_id", "id")
    )


def _portfolio_candidates(
    mandate: GrowthMandate,
    *,
    runtime_binding_id: uuid.UUID,
    receipt: LiveResearchProductTruthReceiptV1,
) -> tuple[SafeProductCandidateProjectionV2, ...]:
    allowed = tuple(str(value) for value in mandate.allowed_product_ids)
    rows = list(
        _operational_assessments(
            mandate,
            runtime_binding_id=runtime_binding_id,
            receipt=receipt,
        )
    )
    receipt_by_ref = {value.assessment_ref: value for value in receipt.assessments}
    if len(rows) != len(receipt.assessments):
        _reject(
            "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_MISMATCH",
            "not every frozen assessment can be resolved from the exact materialization",
        )
    for assessment in rows:
        frozen = receipt_by_ref.get(f"product-promotion-assessment:{assessment.id}")
        if frozen is None or (
            _raw_hash(assessment.content_hash, field="assessment.content_hash")
            != _raw_hash(frozen.content_hash, field="product_truth.assessment_hash")
            or assessment.status != frozen.status
        ):
            _reject(
                "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_MISMATCH",
                "assessment content or status drifted from the frozen receipt",
            )
    operational = _latest_by_product(rows)
    candidates: list[SafeProductCandidateProjectionV2] = []
    for product_id in allowed:
        assessment = operational.get(product_id)
        if assessment is None:
            _reject(
                "LIVE_RESEARCH_READY_PRODUCT_SET_INCOMPLETE",
                "latest materialization has no assessment for a Mandate product",
            )
        if assessment.status == ProductPromotionStatus.READY:
            if assessment.product_snapshot is None:
                _reject(
                    "LIVE_RESEARCH_READY_PRODUCT_MISSING",
                    "READY assessment has no immutable ProductSnapshot",
                )
            candidates.append(_candidate_from_assessment(assessment))
    if not candidates or len(candidates) > 50:
        _reject(
            "LIVE_RESEARCH_READY_PRODUCT_SET_INVALID",
            "latest materialization has no bounded STRICT_V2 READY product",
        )
    return tuple(candidates)


def _product_truth_receipt_for_team_run(team_run: TeamRun) -> LiveResearchProductTruthReceiptV1:
    try:
        run_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
            "TeamRun has no valid immutable input carrying product truth",
        ) from exc
    receipt = run_input.product_truth_receipt
    if receipt is None:
        _reject(
            "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
            "PortfolioStrategist cannot run before product-truth preparation",
        )
    return receipt


def _artifact_by_ref(
    value: str,
    *,
    team_run: TeamRun,
    role: LiveResearchTeamRoleV1,
) -> AgentArtifact:
    artifact_id = _uuid_from_ref(value, prefix="agent-artifact", field="artifact_ref")
    try:
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization_id=team_run.organization_id,
            team_run=team_run,
            producer_role=role.value,
            status=AgentArtifactStatus.ACCEPTED,
            simulation=False,
        )
    except AgentArtifact.DoesNotExist as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PROJECTION_ARTIFACT_MISMATCH",
            "selected predecessor Artifact is absent",
        ) from exc
    if not ArtifactApplication.objects.filter(
        organization_id=team_run.organization_id,
        artifact=artifact,
        simulation=False,
    ).exists():
        _reject(
            "LIVE_RESEARCH_PROJECTION_APPLICATION_MISSING",
            "selected predecessor Artifact has not been applied",
        )
    return artifact


def _selected_product_snapshot(
    hypothesis: LiveHypothesisProposalV2,
    *,
    mandate: GrowthMandate,
) -> LiveProductSnapshot | ProductSnapshot:
    prefix, separator, raw_id = hypothesis.product_snapshot_ref.partition(":")
    if not separator:
        _reject(
            "LIVE_RESEARCH_PRODUCT_SNAPSHOT_REF_INVALID",
            "selected hypothesis has no ProductSnapshot prefix",
        )
    try:
        snapshot_id = uuid.UUID(raw_id)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PRODUCT_SNAPSHOT_REF_INVALID",
            "selected hypothesis ProductSnapshot ref is not canonical",
        ) from exc
    model = {
        "live-product-snapshot": LiveProductSnapshot,
        "growth-product-snapshot": ProductSnapshot,
    }.get(prefix)
    if model is None:
        _reject(
            "LIVE_RESEARCH_PRODUCT_SNAPSHOT_REF_INVALID",
            "selected hypothesis ProductSnapshot source is not admitted",
        )
    try:
        snapshot = model.objects.get(
            id=snapshot_id,
            organization_id=mandate.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except model.DoesNotExist as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_PRODUCT_SNAPSHOT_MISSING",
            "selected ProductSnapshot is outside the supplier organization",
        ) from exc
    if _raw_hash(snapshot.content_hash, field="selected_product_snapshot.content_hash") != (
        hypothesis.product_snapshot_hash
    ):
        _reject(
            "LIVE_RESEARCH_PRODUCT_SNAPSHOT_HASH_MISMATCH",
            "selected ProductSnapshot hash drifted",
        )
    return snapshot


def _trim_query_term_qualifiers(value: str) -> str:
    normalized = _QUERY_TERM_TRAILING_QUALIFIER_PATTERN.sub("", value.strip()).strip()
    changed = True
    while changed:
        changed = False
        for suffix in _QUERY_TERM_GENERIC_SUFFIXES:
            if normalized.endswith(suffix) and len(normalized) - len(suffix) >= 2:
                normalized = normalized[: -len(suffix)].strip()
                changed = True
                break
    return normalized


def _catalog_derived_query_terms(
    values: Iterable[object],
    *,
    preferred_suffix_length: int,
    field: str,
    prefer_specific_cjk: bool = False,
) -> tuple[str, ...]:
    """Create bounded query aliases without promoting them to product facts.

    Every alias is a literal contiguous substring of an already frozen
    Catalog/selected-hypothesis string.  Splitting and generic suffix removal
    are deterministic and the result is used only as an Agent query-term
    allowlist; it never becomes evidence or a semantic grant.
    """

    derived: list[str] = []
    bases: list[str] = []
    originals: list[str] = []
    source_ordered: list[str] = []
    for value in values:
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            _reject("LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID", f"{field} is not text")
        original = value.strip()
        if not original or len(original) > 240:
            _reject("LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID", f"{field} is out of bounds")
        trimmed = _trim_query_term_qualifiers(original)
        segments = tuple(
            _trim_query_term_qualifiers(item)
            for item in _QUERY_TERM_SPLIT_PATTERN.split(trimmed)
            if item.strip()
        )
        for segment in segments or (trimmed,):
            if not 2 <= len(segment) <= 80:
                continue
            compact = re.sub(r"\s+", "", segment)
            if prefer_specific_cjk and segment not in source_ordered:
                source_ordered.append(segment)
            if (
                len(compact) > preferred_suffix_length
                and _ONLY_CJK_PATTERN.fullmatch(compact) is not None
            ):
                suffix = compact[-preferred_suffix_length:]
                if suffix not in derived:
                    derived.append(suffix)
                if prefer_specific_cjk and suffix not in source_ordered:
                    source_ordered.append(suffix)
            if segment not in bases:
                bases.append(segment)
        # Do not put a generic Catalog label such as ``...组件`` back into the
        # allowlist after deriving its bounded search phrase.  The original is
        # still admitted when qualifier trimming made no semantic change (for
        # example a stable English category/slug).
        if original == trimmed and len(original) <= 80 and original not in originals:
            originals.append(original)
            if prefer_specific_cjk and original not in source_ordered:
                source_ordered.append(original)
    candidates = (
        tuple(source_ordered)
        if prefer_specific_cjk
        else tuple(dict.fromkeys((*derived, *bases, *originals)))
    )
    if not candidates:
        _reject(
            "LIVE_RESEARCH_QUERY_TERM_CANDIDATES_REQUIRED",
            f"{field} produced no bounded query candidate",
        )
    return candidates[:8]


def _selected_query_terms(
    hypothesis: LiveHypothesisProposalV2,
    *,
    mandate: GrowthMandate,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    snapshot = _selected_product_snapshot(hypothesis, mandate=mandate)
    product_terms = _catalog_derived_query_terms(
        (snapshot.product_name, snapshot.category),
        preferred_suffix_length=4,
        field="query product term",
        prefer_specific_cjk=True,
    )
    catalog_application_values: list[str] = []
    for item in snapshot.applications or ():
        if not isinstance(item, dict):
            _reject(
                "LIVE_RESEARCH_PRODUCT_PROJECTION_INVALID",
                "Catalog application is not a typed fact",
            )
        # UNKNOWN/HYPOTHESIS values are intentionally excluded.  Supported
        # inference remains query context only and cannot become evidence.
        if item.get("epistemic_type") not in {
            "VERIFIED_FACT",
            "SUPPORTED_INFERENCE",
        }:
            continue
        value = item.get("value")
        if isinstance(value, str):
            catalog_application_values.append(value)
    application_terms = _catalog_derived_query_terms(
        (
            *catalog_application_values,
            hypothesis.application_scenario,
            hypothesis.downstream_industry,
        ),
        preferred_suffix_length=2,
        field="query application term",
    )
    return product_terms, application_terms


def _search_receipt(team_run: TeamRun, ref: str) -> LiveResearchSearchStageReceiptV2:
    rows = team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, [])
    if not isinstance(rows, list):
        _reject("LIVE_RESEARCH_SEARCH_STAGE_LEDGER_INVALID", "Search ledger is not a list")
    matches: list[LiveResearchSearchStageReceiptV2] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("receipt"), dict):
            _reject("LIVE_RESEARCH_SEARCH_STAGE_LEDGER_INVALID", "Search ledger row is invalid")
        receipt = LiveResearchSearchStageReceiptV2.model_validate(row["receipt"])
        if (
            receipt.organization_id != f"organization:{team_run.organization_id}"
            or receipt.team_run_id != f"team-run:{team_run.id}"
        ):
            _reject(
                "LIVE_RESEARCH_SEARCH_STAGE_RECEIPT_SCOPE_MISMATCH",
                "Search-stage receipt crossed its organization or TeamRun fence",
            )
        if receipt.search_stage_receipt_ref == ref:
            matches.append(receipt)
    if len(matches) != 1:
        _reject(
            "LIVE_RESEARCH_SEARCH_STAGE_RECEIPT_MISMATCH",
            "Search-stage receipt is absent or ambiguous",
        )
    return matches[0]


def _official_search_result(
    team_run: TeamRun,
    receipt: LiveResearchSearchStageReceiptV2,
    *,
    require_evidence: bool = True,
) -> LiveResearchOfficialSearchExecutionResultV1:
    rows = team_run.usage.get(LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1, [])
    if not isinstance(rows, list):
        _reject(
            "LIVE_RESEARCH_OFFICIAL_SEARCH_LEDGER_INVALID",
            "official Search result ledger is not a list",
        )
    matches: list[LiveResearchOfficialSearchExecutionResultV1] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("receipt"), dict):
            _reject(
                "LIVE_RESEARCH_OFFICIAL_SEARCH_LEDGER_INVALID",
                "official Search result row is invalid",
            )
        result = LiveResearchOfficialSearchExecutionResultV1.model_validate(row["receipt"])
        evidence = result.official_evidence
        scope_matches = (
            result.organization_id == f"organization:{team_run.organization_id}"
            and result.team_run_id == f"team-run:{team_run.id}"
        )
        evidence_matches = bool(
            evidence is not None
            and (evidence.evidence_index.search_run_ref,) == receipt.search_run_refs
            and (evidence.evidence_index.candidate_observation_ref,)
            == receipt.candidate_observation_refs
            and (evidence.evidence_index.evidence_index_ref,)
            == receipt.evidence_index_preparation_refs
        )
        no_evidence_matches = bool(
            not require_evidence
            and evidence is None
            and not receipt.candidate_observation_refs
            and not receipt.evidence_index_preparation_refs
        )
        if scope_matches and (evidence_matches or no_evidence_matches):
            matches.append(result)
    if len(matches) != 1:
        _reject(
            "LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_MISMATCH",
            "fetch-verified official evidence is absent or ambiguous",
        )
    return matches[0]


def _doubao_whole_web_candidate_count(team_run: TeamRun) -> int:
    rows = team_run.usage.get(LIVE_RESEARCH_DOUBAO_SEARCH_RESULTS_USAGE_KEY_V1, [])
    if not isinstance(rows, list):
        return 0
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("receipt"), dict):
            continue
        result = row["receipt"]
        if (
            result.get("organization_id") != f"organization:{team_run.organization_id}"
            or result.get("team_run_id") != f"team-run:{team_run.id}"
        ):
            continue
        discovery = result.get("discovery")
        if not isinstance(discovery, dict):
            continue
        candidates = discovery.get("candidates")
        if isinstance(candidates, list):
            return len(candidates)
    return 0


def _doubao_whole_web_has_evidence(team_run: TeamRun) -> bool:
    evidence = team_run.usage.get(LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1, [])
    return isinstance(evidence, list) and bool(evidence)


class DjangoLiveResearchAgentInputProjectionServiceV2(LiveResearchAgentInputProjectionServiceV2):
    """Load bounded LIVE inputs from immutable Growth rows and Artifacts."""

    def load(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
        *,
        mandate: GrowthMandate,
        subject: ResolvedLiveResearchSubjectV1,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> LiveResearchAgentExecutionInputV2:
        del subject
        lineage, work_item, team_run = _lineage(request, mandate=mandate)
        if request.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST:
            runtime_binding_id = _uuid_from_ref(
                request.runtime_binding_id,
                prefix="runtime-binding",
                field="runtime_binding_id",
            )
            product_truth_receipt = _product_truth_receipt_for_team_run(team_run)
            candidates = _portfolio_candidates(
                mandate,
                runtime_binding_id=runtime_binding_id,
                receipt=product_truth_receipt,
            )
            role_input = LivePortfolioStrategistInputV2(
                lineage=lineage,
                candidate_projections=candidates,
                candidate_projection_hashes=tuple(
                    canonical_live_research_agent_hash(value) for value in candidates
                ),
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                mandate_scope_codes=("READ_ONLY_RESEARCH_WITHIN_MANDATE",),
                mandate_unknown_codes=("ACCOUNT_DEMAND_UNKNOWN", "BUYER_SIGNAL_UNKNOWN"),
                safety_risk_codes=(
                    "LEGAL_ENTITY_REQUIRES_INDEPENDENT_VERIFICATION",
                    "MAKE_OR_BUY_REQUIRES_INDEPENDENT_VERIFICATION",
                ),
                required_exclusion_terms=(
                    "component supplier",
                    "trading company",
                    "零部件供应商",
                    "贸易公司",
                ),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                portfolio_strategist_input=role_input,
            )

        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER:
            if request.search_stage_receipt_ref is None:
                _reject(
                    "LIVE_RESEARCH_SOURCE_BRIDGE_RECEIPT_REQUIRED",
                    "SourceVerifier bridge requires the Search-stage receipt",
                )
            receipt = _search_receipt(team_run, request.search_stage_receipt_ref)
            if receipt.official_execution_admission_ref is None:
                # Doubao whole-web lane: consume the CNInfo-refetch evidence bundles
                # directly (no CNInfo official Search result exists for this lane).
                evidence_rows = team_run.usage.get(
                    LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1, []
                )
                if isinstance(evidence_rows, list) and evidence_rows:
                    bundle = PilotOfficialEvidenceBundleV1.model_validate(evidence_rows[0])
                    evidence_index = bundle.evidence_index
                    child_input = SourceVerifierRunInputV3(
                        organization_id=request.organization_id,
                        team_id=request.team_id,
                        runtime_binding_id=request.runtime_binding_id,
                        team_run_id=request.team_run_id,
                        activation_epoch=request.activation_epoch,
                        binding_generation=request.binding_generation,
                        mandate_ref=request.mandate_ref,
                        mandate_version=request.mandate_version,
                        mandate_content_hash=request.mandate_content_hash,
                        study_ref=f"doubao-whole-web:{bundle.provider_receipt_payload_hash[:32]}",
                        candidate_observation_ref=evidence_index.candidate_observation_ref,
                        search_run_ref=evidence_index.search_run_ref,
                        account_researcher_work_item_ref=(request.account_researcher_work_item_ref),
                        source_verifier_work_item_ref=request.work_item_ref,
                        evidence_index_ref=evidence_index.evidence_index_ref,
                        evidence_index_hash=evidence_index.evidence_index_hash,
                        source_policy_set_ref=evidence_index.source_policy_set_ref,
                        source_policy_set_hash=evidence_index.source_policy_set_hash,
                        prompt_bundle_version=work_item.prompt_version,
                        model_bundle_version=work_item.model_snapshot,
                    )
                    return LiveResearchAgentExecutionInputV2(
                        role=request.role,
                        source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                            lineage=lineage,
                            decision="READY",
                            search_stage_receipt_ref=request.search_stage_receipt_ref,
                            selected_search_run_ref=evidence_index.search_run_ref,
                            selected_candidate_observation_ref=(
                                evidence_index.candidate_observation_ref
                            ),
                            selected_evidence_index_preparation_ref=(
                                evidence_index.evidence_index_ref
                            ),
                            source_verifier_run_input=child_input,
                            reason_codes=("WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY",),
                        ),
                    )
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="DEFER",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        reason_codes=("SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX",),
                        wake_event_type="SOURCE_EVIDENCE_INDEX_READY",
                    ),
                )
            single_candidate_ready = (
                receipt.admitted
                and len(request.search_run_refs) == 1
                and len(request.candidate_observation_refs) == 1
                and len(request.evidence_index_preparation_refs) == 1
            )
            if single_candidate_ready:
                result = _official_search_result(team_run, receipt)
                evidence = result.official_evidence
                assert evidence is not None
                evidence_index = evidence.evidence_index
                child_input = SourceVerifierRunInputV3(
                    organization_id=request.organization_id,
                    team_id=request.team_id,
                    runtime_binding_id=request.runtime_binding_id,
                    team_run_id=request.team_run_id,
                    activation_epoch=request.activation_epoch,
                    binding_generation=request.binding_generation,
                    mandate_ref=request.mandate_ref,
                    mandate_version=request.mandate_version,
                    mandate_content_hash=request.mandate_content_hash,
                    study_ref=(
                        receipt.exact_search_preparation_ref
                        or f"official-search-preparation:{result.result_hash[:32]}"
                    ),
                    candidate_observation_ref=evidence_index.candidate_observation_ref,
                    search_run_ref=evidence_index.search_run_ref,
                    account_researcher_work_item_ref=(request.account_researcher_work_item_ref),
                    source_verifier_work_item_ref=request.work_item_ref,
                    evidence_index_ref=evidence_index.evidence_index_ref,
                    evidence_index_hash=evidence_index.evidence_index_hash,
                    source_policy_set_ref=evidence_index.source_policy_set_ref,
                    source_policy_set_hash=evidence_index.source_policy_set_hash,
                    prompt_bundle_version=work_item.prompt_version,
                    model_bundle_version=work_item.model_snapshot,
                )
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="READY",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        selected_search_run_ref=evidence_index.search_run_ref,
                        selected_candidate_observation_ref=(
                            evidence_index.candidate_observation_ref
                        ),
                        selected_evidence_index_preparation_ref=(evidence_index.evidence_index_ref),
                        source_verifier_run_input=child_input,
                        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_BRIDGE_READY",),
                    ),
                )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                    lineage=lineage,
                    decision="DEFER",
                    search_stage_receipt_ref=request.search_stage_receipt_ref,
                    reason_codes=(
                        "FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED"
                        if single_candidate_ready
                        else "SOURCE_VERIFIER_SINGLE_CANDIDATE_BRIDGE_NOT_READY",
                    ),
                    wake_event_type=(
                        "FETCH_VERIFIED_EVIDENCE_INDEX_READY"
                        if single_candidate_ready
                        else "SOURCE_VERIFIER_SINGLE_CANDIDATE_INPUT_READY"
                    ),
                ),
            )

        if request.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
            hypothesis_artifact = predecessor_artifacts[0]
            hypothesis = LiveHypothesisProposalV2.model_validate(
                hypothesis_artifact.structured_payload
            )
            role_input = LiveMarketResearcherInputV2(
                lineage=lineage,
                hypothesis_artifact_ref=f"agent-artifact:{hypothesis_artifact.id}",
                hypothesis_proposal=hypothesis,
                hypothesis_proposal_hash=canonical_live_research_agent_hash(hypothesis),
                research_policy_ceiling=MarketResearchFitV2.PROCEED,
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                catalog_application_evidence_refs=hypothesis.supporting_evidence_refs,
                policy_reason_codes=("READ_ONLY_MARKET_RESEARCH_WITHIN_MANDATE",),
                market_unknown_codes=(
                    "DIRECT_ACCOUNT_RELATIONSHIP_UNKNOWN",
                    "BUYER_SIGNAL_UNKNOWN",
                ),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                market_researcher_input=role_input,
            )

        if request.role == LiveResearchTeamRoleV1.GROWTH_LEAD:
            by_role = {value.producer_role: value for value in predecessor_artifacts}
            hypothesis_artifact = by_role[LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST.value]
            market_artifact = by_role[LiveResearchTeamRoleV1.MARKET_RESEARCHER.value]
            hypothesis = LiveHypothesisProposalV2.model_validate(
                hypothesis_artifact.structured_payload
            )
            market_review = MarketResearchReviewV2.model_validate(
                market_artifact.structured_payload
            )
            blocked_by_industry = _matches_blocked_industry(
                " ".join(
                    (
                        hypothesis.downstream_industry,
                        market_review.reviewed_downstream_industry,
                        hypothesis.application_scenario,
                    )
                ),
                mandate.blocked_industries,
            )
            scope_matches = (
                set(hypothesis.geographic_regions).issubset(set(mandate.allowed_regions))
                and market_review.recommended_target_account_type
                in set(mandate.allowed_account_types)
                and not blocked_by_industry
            )
            if market_review.research_fit == MarketResearchFitV2.BLOCK:
                decision = GrowthLeadDecisionV2.BLOCK
                reasons = ("MARKET_RESEARCH_DIRECTION_BLOCKED",)
            elif blocked_by_industry:
                decision = GrowthLeadDecisionV2.BLOCK
                reasons = ("MANDATE_BLOCKED_INDUSTRY",)
            elif market_review.research_fit == MarketResearchFitV2.PROCEED and scope_matches:
                decision = GrowthLeadDecisionV2.SELECT
                reasons = ("GROWTH_SELECTION_GATE_PASSED",)
            else:
                decision = GrowthLeadDecisionV2.REVIEW
                reasons = ("GROWTH_SELECTION_REQUIRES_REVIEW",)
            role_input = LiveGrowthLeadInputV2(
                lineage=lineage,
                hypothesis_artifact_ref=f"agent-artifact:{hypothesis_artifact.id}",
                hypothesis_proposal=hypothesis,
                hypothesis_proposal_hash=canonical_live_research_agent_hash(hypothesis),
                market_review_artifact_ref=f"agent-artifact:{market_artifact.id}",
                market_research_review=market_review,
                market_research_review_hash=canonical_live_research_agent_hash(market_review),
                deterministic_selection_decision=decision,
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                deterministic_reason_codes=reasons,
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                growth_lead_input=role_input,
            )

        if request.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
            growth_artifact = predecessor_artifacts[0]
            selection = GrowthLeadSelectionV2.model_validate(growth_artifact.structured_payload)
            if selection.selected_hypothesis_proposal_ref is None:
                _reject(
                    "LIVE_RESEARCH_SELECTED_HYPOTHESIS_REQUIRED",
                    "AccountResearcher cannot run without a selected research direction",
                )
            hypothesis_artifact = _artifact_by_ref(
                selection.source_artifact_refs[0],
                team_run=team_run,
                role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
            )
            hypothesis = LiveHypothesisProposalV2.model_validate(
                hypothesis_artifact.structured_payload
            )
            if (
                hypothesis.proposal_ref != selection.selected_hypothesis_proposal_ref
                or canonical_live_research_agent_hash(hypothesis)
                != selection.selected_hypothesis_proposal_hash
            ):
                _reject(
                    "LIVE_RESEARCH_SELECTED_HYPOTHESIS_MISMATCH",
                    "GrowthLead selection does not match its hypothesis Artifact",
                )
            product_terms, application_terms = _selected_query_terms(
                hypothesis,
                mandate=mandate,
            )
            account_role_terms = _unique_texts(
                (hypothesis.target_account_type, hypothesis.value_chain_position),
                limit=8,
                field="query account role term",
                max_length=80,
            )
            # The registered production provider has one exact official
            # Search call.  DIRECT_ACCOUNT_ROLE and MAKE_OR_BUY are evidence
            # goals inside that one Agent-owned variant, not extra calls.
            # When the approved whole-web (DashScope) discovery provider is
            # enabled, the same Agent may instead emit one bounded whole-web
            # discovery variant; it stays a single-variant, first-page,
            # one-call policy with a real monetary cost bound.
            from market_research.research_source_directory import (
                B2B_DIRECTORY_SOURCE_ID,
                CNINFO_DISCLOSURE_SOURCE_ID,
                DASHSCOPE_WEB_SEARCH_SOURCE_ID,
                DOUBAO_WEB_SEARCH_SOURCE_ID,
                select_research_sources,
            )
            from providers.doubao_loader import doubao_web_search_enabled

            whole_web_enabled = doubao_web_search_enabled()
            if whole_web_enabled:
                intent_codes = ("WHOLE_WEB_BUYER_DISCOVERY",)
                allowed_source_types = (
                    AccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
                    AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
                    AccountDiscoverySourceTypeV2.INDUSTRY_STANDARD,
                )
                allowed_source_ids = tuple(
                    entry.source_id
                    # LIVE Workers cannot read the control-plane-private tenant
                    # admission ledger.  Freeze only source adapters already
                    # deployed in the process registry into this role input;
                    # tenant proposals become executable only after a later
                    # control-plane bind and a new frozen runtime input.
                    for entry in select_research_sources(
                        industry=hypothesis.downstream_industry,
                    )
                    if entry.source_id
                    in {
                        DOUBAO_WEB_SEARCH_SOURCE_ID,
                        DASHSCOPE_WEB_SEARCH_SOURCE_ID,
                        B2B_DIRECTORY_SOURCE_ID,
                    }
                )
                max_cost_micros_per_variant = 2_000_000
            else:
                intent_codes = ("OFFICIAL_BUYER_EVIDENCE_DISCOVERY",)
                allowed_source_types = (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
                allowed_source_ids = (CNINFO_DISCLOSURE_SOURCE_ID,)
                max_cost_micros_per_variant = 0
            language = (
                "zh-CN"
                if _CJK_PATTERN.search(" ".join((*product_terms, *application_terms)))
                else "en"
            )
            role_input = LiveAccountResearcherInputV2(
                lineage=lineage,
                growth_lead_selection=selection,
                growth_lead_selection_hash=canonical_live_research_agent_hash(selection),
                selected_hypothesis_ref=hypothesis.proposal_ref,
                selected_hypothesis_hash=canonical_live_research_agent_hash(hypothesis),
                product_snapshot_ref=hypothesis.product_snapshot_ref,
                product_snapshot_hash=hypothesis.product_snapshot_hash,
                product_terms=product_terms,
                application_terms=application_terms,
                direct_account_role_terms=account_role_terms,
                negative_terms=hypothesis.exclusion_terms,
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_account_types=tuple(mandate.allowed_account_types),
                language=language,
                allowed_source_types=allowed_source_types,
                allowed_source_ids=allowed_source_ids,
                query_intent_codes=intent_codes,
                max_pages_per_variant=1,
                max_calls_per_variant=1,
                max_cost_micros_per_variant=max_cost_micros_per_variant,
                cursor_strategy="FIRST_PAGE_ONLY",
                evidence_goal_codes=(
                    "LEGAL_ENTITY_IDENTITY_EVIDENCE",
                    "DIRECT_ACCOUNT_RELATIONSHIP_EVIDENCE",
                    "MAKE_OR_BUY_EVIDENCE",
                    "ACTIVE_BUYER_SIGNAL_EVIDENCE",
                ),
                stop_condition_codes=(
                    "MANDATE_BUDGET_REACHED",
                    "NO_PROVIDER_CURSOR",
                    "SOURCE_POLICY_BLOCKED",
                ),
                expected_unknown_codes=(
                    "LEGAL_ENTITY_IDENTITY_UNKNOWN",
                    "DIRECT_ACCOUNT_RELATIONSHIP_UNKNOWN",
                    "MAKE_OR_BUY_UNKNOWN",
                    "ACTIVE_BUYER_SIGNAL_UNKNOWN",
                ),
                deduplication_key_version="legal-entity-domain-dedup-v2",
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                account_researcher_input=role_input,
            )

        if request.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
            query_artifact = predecessor_artifacts[0]
            query_plan = AccountDiscoveryQueryPlanV2.model_validate(
                query_artifact.structured_payload
            )
            run_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
            gate = _deterministic_query_plan_gate(
                plan=query_plan,
                mandate=mandate,
                run_input=run_input,
            )
            role_input = LiveQueryPlanRiskReviewerInputV2(
                lineage=lineage,
                query_plan=query_plan,
                query_plan_hash=canonical_live_research_agent_hash(query_plan),
                deterministic_gate_decision=gate.decision,
                deterministic_blocked_variant_ids=gate.blocked_variant_ids,
                deterministic_reason_codes=gate.reason_codes,
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                risk_reviewer_input=role_input,
            )

        if request.role != LiveResearchTeamRoleV1.EXPERIMENT_MANAGER:
            _reject("LIVE_RESEARCH_PROJECTION_ROLE_UNSUPPORTED", "role has no LIVE projection")
        by_role = {value.producer_role: value for value in predecessor_artifacts}
        account_artifact = by_role[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value]
        risk_artifact = by_role[LiveResearchTeamRoleV1.RISK_REVIEWER.value]
        source_artifact = by_role.get(LiveResearchTeamRoleV1.SOURCE_VERIFIER.value)
        QueryPlanRiskReviewV2.model_validate(risk_artifact.structured_payload)
        if request.search_stage_receipt_ref is None:
            _reject(
                "LIVE_RESEARCH_EXPERIMENT_SEARCH_RECEIPT_REQUIRED",
                "ExperimentManager requires a terminal Search-stage receipt",
            )
        receipt = _search_receipt(team_run, request.search_stage_receipt_ref)
        if not receipt.admitted and source_artifact is not None:
            _reject(
                "LIVE_RESEARCH_SOURCE_ARTIFACT_WITH_REJECTED_SEARCH",
                "a rejected Search stage cannot have a SourceVerifier Artifact",
            )
        unresolved = list(receipt.reason_codes)
        raw_candidate_count = 0
        verifier_terminal_count = 0
        if receipt.admitted:
            if receipt.official_execution_admission_ref is not None:
                official_result = _official_search_result(
                    team_run,
                    receipt,
                    require_evidence=False,
                )
                raw_candidate_count = official_result.discovery.official_document_target_count
                has_verified_evidence = official_result.official_evidence is not None
            else:
                # Doubao whole-web lane: count its own discovery candidates and
                # evidence bundles instead of the absent CNInfo official ledger.
                raw_candidate_count = _doubao_whole_web_candidate_count(team_run)
                has_verified_evidence = _doubao_whole_web_has_evidence(team_run)
            verifier_terminal_count = 1 if source_artifact is not None else 0
            unresolved.extend(
                (
                    "CANDIDATE_REGION_SCOPE_UNKNOWN",
                    "QUALIFICATION_REMAINS_UNVERIFIED",
                )
            )
            if not has_verified_evidence:
                unresolved.append("NO_FETCH_VERIFIED_EVIDENCE")
        else:
            unresolved.append("NO_FETCH_VERIFIED_EVIDENCE")
        charged_cost_micros = 0
        # A rejected stage has no exact Study/Quota reservation ledger.  Do not
        # present the Mandate ceiling as if it were a reconciled remaining
        # balance; only a future deterministic budget aggregator may raise it.
        remaining_cost_micros = 0
        metrics_values = {
            "round_number": 1,
            "raw_candidate_count": raw_candidate_count,
            "accepted_candidate_count": 0,
            "new_candidate_count": 0,
            "duplicate_candidate_count": 0,
            "verifier_terminal_count": verifier_terminal_count,
            "verified_direct_account_count": 0,
            "active_buyer_signal_count": 0,
            "charged_cost_micros": charged_cost_micros,
            "provider_has_more": False,
            "unresolved_gap_codes": tuple(dict.fromkeys(unresolved)),
        }
        metrics_document = {
            "search_stage_receipt_ref": receipt.search_stage_receipt_ref,
            **metrics_values,
        }
        metrics_hash = hashlib.sha256(
            json.dumps(
                metrics_document,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        metrics = RoundMetricsProjectionV2(
            metrics_ref=f"round-metrics:{team_run.id}:1",
            metrics_hash=metrics_hash,
            **metrics_values,
        )
        role_input = LiveExperimentManagerInputV2(
            lineage=lineage,
            metrics=metrics,
            query_plan_artifact_ref=f"agent-artifact:{account_artifact.id}",
            account_research_artifact_ref=f"agent-artifact:{account_artifact.id}",
            source_verification_summary_ref=(
                f"agent-artifact:{source_artifact.id}"
                if source_artifact
                else _pending_source_summary_ref(receipt.search_stage_receipt_ref)
            ),
            search_stage_receipt_ref=receipt.search_stage_receipt_ref,
            search_run_refs=receipt.search_run_refs,
            candidate_observation_refs=receipt.candidate_observation_refs,
            source_locator_refs=receipt.source_locator_refs,
            evidence_index_preparation_refs=receipt.evidence_index_preparation_refs,
            max_rounds=1,
            remaining_cost_micros=remaining_cost_micros,
        )
        return LiveResearchAgentExecutionInputV2(
            role=request.role,
            experiment_manager_input=role_input,
        )


def build_live_research_agent_input_projection_service_v2() -> (
    DjangoLiveResearchAgentInputProjectionServiceV2
):
    """Build the production-only deterministic projection service."""

    return DjangoLiveResearchAgentInputProjectionServiceV2()


__all__ = [
    "DjangoLiveResearchAgentInputProjectionServiceV2",
    "build_live_research_agent_input_projection_service_v2",
]
