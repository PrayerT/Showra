from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from django.db import models
from django.db.models import Q, QuerySet

from teams.models import ExecutionMode

from .models import (
    DownstreamMatchReceipt,
    DownstreamVerdict,
    LegalEntityAlias,
    LegalEntityIdentity,
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    ShadowQualificationDecision,
    SourceEvidenceSnapshot,
)

OrganizationId = UUID | str


def list_live_shadow_studies(*, organization_id: OrganizationId) -> QuerySet[LiveShadowStudy]:
    return (
        LiveShadowStudy.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        .select_related("product_snapshot", "mandate", "runtime_binding")
        .order_by("-admitted_at", "-id")
    )


def list_search_runs(*, organization_id: OrganizationId) -> QuerySet[SearchRun]:
    return (
        SearchRun.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        .select_related("provider_binding")
        .order_by("-started_at", "-id")
    )


def list_run_candidates(
    *,
    organization_id: OrganizationId,
    search_run_id: UUID | str,
) -> QuerySet[SearchCandidateObservation]:
    return (
        SearchCandidateObservation.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            search_run_id=search_run_id,
        )
        .select_related("page_receipt", "resolved_identity")
        .prefetch_related("source_evidence_snapshots")
        .order_by("page_receipt__page_ordinal", "provider_candidate_ref", "id")
    )


def list_search_attempts(
    *,
    organization_id: OrganizationId,
    search_run_id: UUID | str,
) -> QuerySet[SearchAttempt]:
    return (
        SearchAttempt.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            search_run_id=search_run_id,
        )
        .select_related("search_run", "quota_window")
        .order_by("page_ordinal", "attempt_ordinal", "id")
    )


def list_study_strategy_decisions(
    *,
    organization_id: OrganizationId,
    study_id: UUID | str,
) -> QuerySet[LiveShadowStrategyDecision]:
    return (
        LiveShadowStrategyDecision.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            study_id=study_id,
        )
        .select_related("study", "search_run")
        .order_by("round_number", "id")
    )


def find_legal_entities_by_stable_keys(
    *,
    organization_id: OrganizationId,
    jurisdiction: str,
    registration_identifier: str | None,
    official_domain: str | None,
    normalized_aliases: Iterable[str] = (),
) -> QuerySet[LegalEntityIdentity]:
    keys = Q()
    if registration_identifier:
        keys |= Q(registration_identifier=registration_identifier)
    if official_domain:
        keys |= Q(official_domain=official_domain)
    alias_values = tuple(dict.fromkeys(normalized_aliases))
    if alias_values:
        alias_entity_ids = LegalEntityAlias.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            jurisdiction=jurisdiction,
            normalized_alias__in=alias_values,
        ).values("legal_entity_id")
        keys |= Q(id__in=alias_entity_ids)
    if not keys:
        return LegalEntityIdentity.objects.none()
    return (
        LegalEntityIdentity.objects.filter(
            keys,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            jurisdiction=jurisdiction,
        )
        .select_related("verification_evidence")
        .order_by("id")
    )


def latest_qualification_decisions(
    *,
    organization_id: OrganizationId,
) -> QuerySet[ShadowQualificationDecision]:
    latest_versions = ShadowQualificationDecision.objects.filter(
        organization_id=organization_id,
        legal_entity_id=models.OuterRef("legal_entity_id"),
    ).order_by("-decision_version")
    return (
        ShadowQualificationDecision.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            decision_version=models.Subquery(latest_versions.values("decision_version")[:1]),
        )
        .select_related("search_run", "legal_entity", "buyer_signal")
        .prefetch_related("evidence_links__evidence_snapshot")
        .order_by("legal_entity_id")
    )


def list_downstream_targets(*, organization_id: OrganizationId) -> QuerySet[DownstreamMatchReceipt]:
    """Return candidates model-judged as downstream (the read-only shortlist).

    The full target-account gate (entity + reachable) is applied on top once the
    website/B2B evidence is committed; this selector returns the downstream-match
    leg only.
    """
    return (
        DownstreamMatchReceipt.objects.filter(
            organization_id=organization_id,
            verdict=DownstreamVerdict.DOWNSTREAM,
        )
        .select_related("candidate_observation")
        .order_by("-produced_at", "-id")
    )


def get_live_research_summary(*, organization_id: OrganizationId) -> dict:
    """Read-only counts for the LIVE research ledger shown in the console.

    These are the actual research outputs (search runs, attempts, candidate
    observations, source evidence and verified identities), not the
    customer-facing prospect journeys.
    """
    live = dict(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    )
    search_runs = SearchRun.objects.filter(**live).aggregate(
        total=models.Count("id"),
        running=models.Count("id", filter=Q(status=SearchRunStatus.RUNNING)),
        completed=models.Count("id", filter=Q(status=SearchRunStatus.COMPLETED)),
        failed=models.Count("id", filter=Q(status=SearchRunStatus.FAILED)),
    )
    search_attempts = SearchAttempt.objects.filter(**live).aggregate(
        total=models.Count("id"),
        running=models.Count("id", filter=Q(status=SearchAttemptStatus.RUNNING)),
        succeeded=models.Count("id", filter=Q(status=SearchAttemptStatus.SUCCEEDED)),
        failed_retryable=models.Count(
            "id", filter=Q(status=SearchAttemptStatus.FAILED_RETRYABLE)
        ),
        failed_terminal=models.Count(
            "id", filter=Q(status=SearchAttemptStatus.FAILED_TERMINAL)
        ),
        ambiguous=models.Count("id", filter=Q(status=SearchAttemptStatus.AMBIGUOUS)),
    )
    return {
        "search_runs": search_runs,
        "search_attempts": search_attempts,
        "candidate_observations": SearchCandidateObservation.objects.filter(**live).count(),
        "source_evidence_snapshots": SourceEvidenceSnapshot.objects.filter(**live).count(),
        "legal_entity_identities": LegalEntityIdentity.objects.filter(**live).count(),
        "live_shadow_studies": LiveShadowStudy.objects.filter(**live).count(),
    }
