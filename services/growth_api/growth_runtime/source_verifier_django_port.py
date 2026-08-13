"""Django/PostgreSQL port for the LIVE SourceVerifier V3 proposal lane.

The port never searches, fetches, qualifies an account, or performs a customer
write.  It re-reads and locks the exact Agent-led TeamRun graph, projects only
receipt-verified official evidence, persists one proposal Artifact, and records
one proposal-stage ArtifactApplication.  Qualification remains a separate
deterministic service.

The current ``SourceEvidenceSnapshot`` schema intentionally does *not* persist
the official-source verification receipt and bounded excerpt projection needed
by V3.  The default projector therefore returns a stable NOT_READY admission
instead of manufacturing those fields from ``sanitized_content``.  A future
evidence sink can add the hash-bound ``source_verifier_projection_v3`` document
described below without changing the Temporal contract.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from market_research.models import (
    PREDICATE_EVIDENCE_LEVELS,
    LiveShadowStudy,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    SourceEvidenceSnapshot,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

from .journey_contracts import canonical_payload_hash
from .live_research_supervisor_names import LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
from .portfolio_django_port import mandate_content_hash
from .source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SOURCE_VERIFICATION,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceRefV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierOfficialEvidenceExcerptV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
    assert_source_verifier_artifact_evidence_boundary_v3,
    source_verifier_evidence_index_hash_v3,
)

SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3 = "source_verifier_admission_v3"
SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3 = "source_verifier_artifacts_v3"
SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3 = "source_verifier_applications_v3"
SOURCE_VERIFIER_PERSISTENCE_SCHEMA_V3 = "showra.growth.source-verifier-django-port.v3"
SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3 = "showra.growth.source-verification-artifact.v3"
SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3 = "SOURCE_VERIFICATION_PROPOSAL"
SOURCE_VERIFIER_PROPOSAL_REJECTION_APPLICATION_TYPE_V3 = "SOURCE_VERIFICATION_PROPOSAL_REJECTION"
SOURCE_VERIFIER_PROPOSAL_TARGET_V3 = "SearchCandidateObservation"
SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3 = "source-verifier-proposal-service-v3"
SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3 = "source-verifier-proposal-policy-v3"
SOURCE_VERIFIER_EVIDENCE_PROJECTION_KEY_V3 = "source_verifier_projection_v3"
SOURCE_VERIFIER_EVIDENCE_PROJECTION_SCHEMA_V3 = (
    "showra.growth.source-verifier-evidence-projection.v3"
)

_CONTACT_PATTERNS = (
    re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE),
    re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"),
)


class SourceVerifierDjangoPortError(RuntimeError):
    """A deterministic persistence, scope, or immutable-lineage conflict."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class SourceVerifierEvidenceIndexNotReady(SourceVerifierDjangoPortError):
    """Evidence exists or may arrive later, but the V3 input is not safe yet."""

    def __init__(self, *reason_codes: str) -> None:
        normalized = tuple(dict.fromkeys(reason_codes))
        if not normalized:
            normalized = ("SOURCE_VERIFIER_EVIDENCE_INDEX_NOT_READY",)
        self.reason_codes = normalized
        super().__init__(normalized[0], ",".join(normalized))


class SourceVerifierEvidenceIndexProjectionV3(Protocol):
    """Pure projection over already locked PostgreSQL evidence rows."""

    def project(
        self,
        *,
        run_input: SourceVerifierRunInputV3,
        study: LiveShadowStudy,
        evidence_records: Sequence[SourceEvidenceSnapshot],
        checked_at: datetime,
    ) -> SourceVerifierEvidenceIndexV3: ...


def _fail(reason_code: str, message: str) -> None:
    raise SourceVerifierDjangoPortError(reason_code, message)


def _uuid_ref(value: str, *, prefix: str, field: str) -> UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _fail("SOURCE_VERIFIER_REF_INVALID", f"{field} must use {marker}")
    raw = value.removeprefix(marker)
    if ":" in raw:
        raw = raw.split(":", 1)[0]
    try:
        parsed = UUID(raw)
    except (TypeError, ValueError) as exc:
        raise SourceVerifierDjangoPortError(
            "SOURCE_VERIFIER_REF_INVALID",
            f"{field} does not contain a UUID",
        ) from exc
    if raw != str(parsed):
        _fail("SOURCE_VERIFIER_REF_INVALID", f"{field} UUID is not canonical")
    return parsed


def _mandate_id(run_input: SourceVerifierRunInputV3) -> UUID:
    marker = "growth-mandate:"
    suffix = f":v{run_input.mandate_version}"
    if not run_input.mandate_ref.startswith(marker) or not run_input.mandate_ref.endswith(suffix):
        _fail("SOURCE_VERIFIER_MANDATE_REF_INVALID", "mandate ref/version is not canonical")
    raw = run_input.mandate_ref[len(marker) : -len(suffix)]
    try:
        parsed = UUID(raw)
    except (TypeError, ValueError) as exc:
        raise SourceVerifierDjangoPortError(
            "SOURCE_VERIFIER_MANDATE_REF_INVALID",
            "mandate ref does not contain a UUID",
        ) from exc
    if run_input.mandate_ref != f"growth-mandate:{parsed}:v{run_input.mandate_version}":
        _fail("SOURCE_VERIFIER_MANDATE_REF_INVALID", "mandate ref is not canonical")
    return parsed


def _plain_hash(value: str, *, field: str) -> str:
    candidate = value.removeprefix("sha256:")
    if len(candidate) != 64 or any(character not in "0123456789abcdef" for character in candidate):
        _fail("SOURCE_VERIFIER_HASH_INVALID", f"{field} is not a SHA-256 fingerprint")
    return candidate


def _has_contact_data(value: str) -> bool:
    return any(pattern.search(value) is not None for pattern in _CONTACT_PATTERNS)


class DjangoFetchVerifiedEvidenceIndexProjectionV3:
    """Build the eight-predicate index only from complete persisted V3 proofs.

    ``source_verifier_projection_v3`` must itself be part of the immutable
    snapshot document and hash.  The present schema does not write this key,
    so current rows fail closed with an explicit reason.  In particular this
    code never turns arbitrary sanitized text into an "official" excerpt.
    """

    def project(
        self,
        *,
        run_input: SourceVerifierRunInputV3,
        study: LiveShadowStudy,
        evidence_records: Sequence[SourceEvidenceSnapshot],
        checked_at: datetime,
    ) -> SourceVerifierEvidenceIndexV3:
        if not evidence_records:
            raise SourceVerifierEvidenceIndexNotReady(
                "NO_FETCH_VERIFIED_EVIDENCE",
                "SOURCE_VERIFIER_EVIDENCE_INDEX_NOT_READY",
            )

        entries: dict[
            SourceVerifierQualificationPredicateV3,
            list[tuple[SourceVerifierEvidenceStatusV3, SourceVerifierEvidenceRefV3, str]],
        ] = {predicate: [] for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3}
        missing_projection = False
        for evidence in evidence_records:
            projection = evidence.snapshot_document.get(SOURCE_VERIFIER_EVIDENCE_PROJECTION_KEY_V3)
            if not isinstance(projection, dict):
                missing_projection = True
                continue
            if projection.get("schema_version") != SOURCE_VERIFIER_EVIDENCE_PROJECTION_SCHEMA_V3:
                _fail(
                    "SOURCE_VERIFIER_EVIDENCE_PROJECTION_INVALID",
                    "official evidence projection schema is not V3",
                )
            evidence_ref = self._evidence_ref(evidence=evidence, projection=projection)
            raw_predicates = projection.get("predicate_evidence")
            if not isinstance(raw_predicates, list) or not raw_predicates:
                _fail(
                    "SOURCE_VERIFIER_EVIDENCE_PROJECTION_INVALID",
                    "official evidence projection has no predicate assignments",
                )
            for raw in raw_predicates:
                if not isinstance(raw, dict):
                    _fail(
                        "SOURCE_VERIFIER_EVIDENCE_PROJECTION_INVALID",
                        "predicate projection must be an object",
                    )
                try:
                    predicate = SourceVerifierQualificationPredicateV3(raw["predicate"])
                    status = SourceVerifierEvidenceStatusV3(raw["evidence_status"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise SourceVerifierDjangoPortError(
                        "SOURCE_VERIFIER_EVIDENCE_PROJECTION_INVALID",
                        "predicate/status is invalid",
                    ) from exc
                reason_code = raw.get("reason_code")
                if not isinstance(reason_code, str) or not reason_code:
                    _fail(
                        "SOURCE_VERIFIER_EVIDENCE_PROJECTION_INVALID",
                        "predicate projection requires a reason code",
                    )
                allowed_levels = PREDICATE_EVIDENCE_LEVELS[predicate.value]
                if evidence.evidence_level not in allowed_levels:
                    _fail(
                        "SOURCE_VERIFIER_EVIDENCE_LEVEL_INVALID",
                        f"{predicate.value} cannot consume {evidence.evidence_level}",
                    )
                entries[predicate].append((status, evidence_ref, reason_code))

        if missing_projection:
            raise SourceVerifierEvidenceIndexNotReady(
                "SOURCE_VERIFIER_OFFICIAL_EXCERPT_PROOF_NOT_PERSISTED",
                "SOURCE_VERIFIER_RECEIPT_VERIFICATION_PROOF_NOT_PERSISTED",
                "SOURCE_VERIFIER_EVIDENCE_INDEX_NOT_READY",
            )

        predicate_entries: list[SourceVerifierPredicateEvidenceIndexV3] = []
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
            values = entries[predicate]
            if not values:
                predicate_entries.append(
                    SourceVerifierPredicateEvidenceIndexV3(
                        predicate=predicate,
                        evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
                        evidence=(),
                        reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
                    )
                )
                continue
            statuses = {item[0] for item in values}
            status = (
                statuses.pop() if len(statuses) == 1 else SourceVerifierEvidenceStatusV3.CONFLICTED
            )
            predicate_entries.append(
                SourceVerifierPredicateEvidenceIndexV3(
                    predicate=predicate,
                    evidence_status=status,
                    evidence=tuple(item[1] for item in values),
                    reason_codes=tuple(dict.fromkeys(item[2] for item in values)),
                )
            )

        if not any(item.evidence for item in predicate_entries):
            raise SourceVerifierEvidenceIndexNotReady(
                "NO_FETCH_VERIFIED_EVIDENCE",
                "SOURCE_VERIFIER_EVIDENCE_INDEX_NOT_READY",
            )
        reason_codes = ("EVIDENCE_INDEX_READY",)
        predicate_evidence = tuple(predicate_entries)
        content_hash = source_verifier_evidence_index_hash_v3(
            organization_id=run_input.organization_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            source_policy_set_ref=run_input.source_policy_set_ref,
            source_policy_set_hash=run_input.source_policy_set_hash,
            predicate_evidence=predicate_evidence,
            reason_codes=reason_codes,
        )
        if content_hash != run_input.evidence_index_hash:
            _fail(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_HASH_MISMATCH",
                "projected evidence index does not match its frozen input hash",
            )
        if (
            study.source_policy_set_hash is None
            or _plain_hash(
                study.source_policy_set_hash,
                field="study.source_policy_set_hash",
            )
            != run_input.source_policy_set_hash
        ):
            _fail(
                "SOURCE_VERIFIER_SOURCE_POLICY_SET_MISMATCH",
                "Study source policy set drifted",
            )
        return SourceVerifierEvidenceIndexV3(
            organization_id=run_input.organization_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=content_hash,
            source_policy_set_ref=run_input.source_policy_set_ref,
            source_policy_set_hash=run_input.source_policy_set_hash,
            predicate_evidence=predicate_evidence,
            reason_codes=reason_codes,
        )

    @staticmethod
    def _evidence_ref(
        *,
        evidence: SourceEvidenceSnapshot,
        projection: dict[str, object],
    ) -> SourceVerifierEvidenceRefV3:
        attempt = evidence.source_fetch_attempt
        if attempt is None:
            _fail(
                "SOURCE_VERIFIER_FETCH_RECEIPT_REQUIRED",
                "official evidence has no SourceFetchAttempt",
            )
        excerpt_document = projection.get("official_excerpt")
        if not isinstance(excerpt_document, dict):
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EXCERPT_PROOF_NOT_PERSISTED",
                "bounded official excerpt proof is absent",
            )
        try:
            excerpt = SourceVerifierOfficialEvidenceExcerptV3.model_validate(excerpt_document)
        except PydanticValidationError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_OFFICIAL_EXCERPT_INVALID",
                "bounded official excerpt proof is invalid",
            ) from exc
        if (
            excerpt.excerpt_text not in evidence.sanitized_content
            or _has_contact_data(excerpt.excerpt_text)
            or evidence.personal_data_present
        ):
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EXCERPT_INVALID",
                "official excerpt is absent from the redacted snapshot or contains contact data",
            )
        receipt_verified_at = projection.get("receipt_verified_at")
        try:
            verified_at = TypeAdapter(datetime).validate_python(receipt_verified_at)
        except PydanticValidationError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_RECEIPT_VERIFICATION_PROOF_NOT_PERSISTED",
                "receipt verification time is absent or invalid",
            ) from exc
        required = {
            "provider_config_hash",
            "provider_receipt_ref",
            "receipt_verification_ref",
            "receipt_verification_hash",
            "receipt_verifier_version",
        }
        if any(not isinstance(projection.get(key), str) for key in required):
            _fail(
                "SOURCE_VERIFIER_RECEIPT_VERIFICATION_PROOF_NOT_PERSISTED",
                "receipt verification refs/hashes/version are incomplete",
            )
        return SourceVerifierEvidenceRefV3(
            source_fetch_attempt_ref=f"source-fetch-attempt:{attempt.id}",
            evidence_snapshot_ref=f"source-evidence-snapshot:{evidence.id}",
            evidence_content_hash=_plain_hash(
                evidence.source_content_hash,
                field="evidence.source_content_hash",
            ),
            provider_binding_ref=f"source-fetch-provider-binding:{attempt.fetch_provider_binding_id}",
            provider_config_hash=_plain_hash(
                str(projection["provider_config_hash"]),
                field="provider_config_hash",
            ),
            source_policy_hash=_plain_hash(
                evidence.source_policy_hash,
                field="evidence.source_policy_hash",
            ),
            provider_receipt_ref=str(projection["provider_receipt_ref"]),
            provider_receipt_payload_hash=_plain_hash(
                attempt.provider_receipt_payload_hash,
                field="attempt.provider_receipt_payload_hash",
            ),
            receipt_verification_ref=str(projection["receipt_verification_ref"]),
            receipt_verification_hash=_plain_hash(
                str(projection["receipt_verification_hash"]),
                field="receipt_verification_hash",
            ),
            receipt_verifier_version=str(projection["receipt_verifier_version"]),
            receipt_verified_at=verified_at,
            official_excerpt=excerpt,
        )


class DjangoPostgresSourceVerifierRuntimePortV3:
    """Production persistence adapter with no Provider registry or network."""

    def __init__(
        self,
        *,
        evidence_projection: SourceVerifierEvidenceIndexProjectionV3 | None = None,
    ) -> None:
        self._evidence_projection = (
            evidence_projection or DjangoFetchVerifiedEvidenceIndexProjectionV3()
        )

    async def admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)

    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        return await sync_to_async(self._load_verified_evidence_index, thread_sensitive=True)(
            run_input
        )

    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        return await sync_to_async(self._persist_artifact, thread_sensitive=True)(artifact)

    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        return await sync_to_async(self._apply_stage, thread_sensitive=True)(request)

    @transaction.atomic
    def _admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        graph = self._locked_graph(run_input)
        usage = dict(graph.team_run.usage)
        stored = usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        input_hash = canonical_payload_hash(run_input)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("input_hash") != input_hash:
                _fail(
                    "SOURCE_VERIFIER_ADMISSION_IDEMPOTENCY_CONFLICT",
                    "TeamRun admission was replayed with a different immutable input",
                )
            try:
                return SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
            except (KeyError, PydanticValidationError) as exc:
                raise SourceVerifierDjangoPortError(
                    "SOURCE_VERIFIER_ADMISSION_LEDGER_INVALID",
                    "persisted admission is invalid",
                ) from exc

        evidence_records = self._locked_evidence_records(graph)
        evidence_index: SourceVerifierEvidenceIndexV3 | None = None
        try:
            evidence_index = self._evidence_projection.project(
                run_input=run_input,
                study=graph.study,
                evidence_records=evidence_records,
                checked_at=graph.checked_at,
            )
        except SourceVerifierEvidenceIndexNotReady as not_ready:
            admitted = False
            reason_codes = not_ready.reason_codes[:8]
        else:
            self._assert_evidence_index_scope(run_input, evidence_index)
            admitted = True
            reason_codes = ("SOURCE_VERIFIER_RUN_ADMITTED",)

        admission = SourceVerifierRunAdmissionV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            mandate_ref=run_input.mandate_ref,
            mandate_version=run_input.mandate_version,
            mandate_content_hash=run_input.mandate_content_hash,
            study_ref=run_input.study_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            account_researcher_work_item_ref=run_input.account_researcher_work_item_ref,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=run_input.evidence_index_hash,
            source_policy_set_ref=run_input.source_policy_set_ref,
            source_policy_set_hash=run_input.source_policy_set_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            admitted=admitted,
            reason_codes=reason_codes,
        )
        usage[SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3] = {
            "schema": SOURCE_VERIFIER_PERSISTENCE_SCHEMA_V3,
            "input_hash": input_hash,
            "run_input": run_input.model_dump(mode="json"),
            "admission": admission.model_dump(mode="json"),
            "evidence_index": (
                evidence_index.model_dump(mode="json") if evidence_index is not None else None
            ),
        }
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        if admitted and graph.source_work_item.status == TeamWorkItemStatus.QUEUED:
            graph.source_work_item.status = TeamWorkItemStatus.RUNNING
            graph.source_work_item.attempt_count = 1
            graph.source_work_item.save(update_fields=["status", "attempt_count", "updated_at"])
        return admission

    @transaction.atomic
    def _load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        graph = self._locked_graph(run_input)
        stored = graph.team_run.usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        if not isinstance(stored, dict) or stored.get("input_hash") != canonical_payload_hash(
            run_input
        ):
            _fail(
                "SOURCE_VERIFIER_ADMISSION_REQUIRED",
                "evidence loading requires the exact persisted admission",
            )
        try:
            admission = SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
            persisted_index = SourceVerifierEvidenceIndexV3.model_validate(stored["evidence_index"])
        except (KeyError, PydanticValidationError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_LEDGER_INVALID",
                "persisted evidence index is absent or invalid",
            ) from exc
        if not admission.admitted:
            _fail("SOURCE_VERIFIER_RUN_NOT_ADMITTED", "blocked runs cannot load evidence")
        projected = self._evidence_projection.project(
            run_input=run_input,
            study=graph.study,
            evidence_records=self._locked_evidence_records(graph),
            checked_at=graph.checked_at,
        )
        self._assert_evidence_index_scope(run_input, projected)
        if projected != persisted_index:
            _fail(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_DRIFTED",
                "evidence index changed after admission",
            )
        return persisted_index

    @transaction.atomic
    def _persist_artifact(
        self,
        write: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        run_input, graph, evidence_index = self._graph_from_persisted_admission(
            organization_id=write.organization_id,
            team_run_id=write.team_run_id,
        )
        if (
            write.team_id != run_input.team_id
            or write.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or write.candidate_observation_ref != run_input.candidate_observation_ref
        ):
            _fail(
                "SOURCE_VERIFIER_ARTIFACT_SCOPE_MISMATCH",
                "artifact envelope crossed the admitted SourceVerifier scope",
            )
        try:
            assert_source_verifier_artifact_evidence_boundary_v3(
                write.structured_output,
                evidence_index,
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ARTIFACT_EVIDENCE_LINEAGE_INVALID",
                "artifact cites evidence outside its official index",
            ) from exc

        usage = dict(graph.team_run.usage)
        ledger = dict(usage.get(SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3, {}))
        request_hash = canonical_payload_hash(write)
        stored = ledger.get(write.idempotency_key)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("request_hash") != request_hash:
                _fail(
                    "SOURCE_VERIFIER_ARTIFACT_IDEMPOTENCY_CONFLICT",
                    "artifact idempotency key was reused with different content",
                )
            return self._artifact_receipt_from_record(stored)

        source_refs = list(
            dict.fromkeys(
                [
                    run_input.search_run_ref,
                    run_input.candidate_observation_ref,
                    run_input.account_researcher_work_item_ref,
                    run_input.source_verifier_work_item_ref,
                    run_input.evidence_index_ref,
                    *write.structured_output.source_fetch_attempt_refs,
                ]
            )
        )
        artifact = AgentArtifact(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=graph.team_run,
            work_item=graph.source_work_item,
            producer_role=AgentRole.SOURCE_VERIFIER,
            artifact_type=SOURCE_VERIFICATION,
            schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
            structured_payload=write.structured_output.model_dump(mode="json"),
            source_refs=source_refs,
            evidence_refs=list(write.structured_output.evidence_snapshot_refs),
            epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
            model_snapshot=run_input.model_bundle_version,
            prompt_version=run_input.prompt_bundle_version,
            toolset_version=graph.source_work_item.toolset_version,
            policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            status=AgentArtifactStatus.PRODUCED,
            reason_codes=list(write.structured_output.reason_codes),
            content_hash=write.content_hash,
        )
        artifact.full_clean()
        artifact.save()
        receipt = SourceVerificationArtifactRefV3(
            organization_id=write.organization_id,
            team_run_id=write.team_run_id,
            source_verifier_work_item_ref=write.source_verifier_work_item_ref,
            candidate_observation_ref=write.candidate_observation_ref,
            artifact_ref=f"agent-artifact:{artifact.id}",
            content_hash=write.content_hash,
        )
        ledger[write.idempotency_key] = {
            "request_hash": request_hash,
            "receipt": receipt.model_dump(mode="json"),
        }
        usage[SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    @transaction.atomic
    def _apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        run_input, graph, evidence_index = self._graph_from_persisted_admission(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
        )
        artifact_id = _uuid_ref(
            request.artifact_ref,
            prefix="agent-artifact",
            field="artifact_ref",
        )
        try:
            artifact = (
                AgentArtifact.objects.select_for_update()
                .select_related("work_item")
                .get(
                    id=artifact_id,
                    organization=graph.team_run.organization,
                    team_run=graph.team_run,
                    work_item=graph.source_work_item,
                    producer_role=AgentRole.SOURCE_VERIFIER,
                    artifact_type=SOURCE_VERIFICATION,
                    schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
                )
            )
        except AgentArtifact.DoesNotExist as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ARTIFACT_NOT_FOUND",
                "proposal application requires its persisted Artifact",
            ) from exc
        if (
            request.candidate_observation_ref != run_input.candidate_observation_ref
            or artifact.content_hash != request.artifact_content_hash
            or artifact.structured_payload.get("candidate_observation_ref")
            != request.candidate_observation_ref
        ):
            _fail(
                "SOURCE_VERIFIER_APPLICATION_SCOPE_MISMATCH",
                "application does not match the persisted Artifact",
            )
        try:
            payload = SourceVerificationArtifactV3.model_validate(artifact.structured_payload)
            assert_source_verifier_artifact_evidence_boundary_v3(payload, evidence_index)
        except (PydanticValidationError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_APPLICATION_ARTIFACT_INVALID",
                "persisted Artifact no longer matches its official evidence index",
            ) from exc

        usage = dict(graph.team_run.usage)
        ledger = dict(usage.get(SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3, {}))
        request_hash = canonical_payload_hash(request)
        stored = ledger.get(request.idempotency_key)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("request_hash") != request_hash:
                _fail(
                    "SOURCE_VERIFIER_APPLICATION_IDEMPOTENCY_CONFLICT",
                    "application idempotency key was reused with different content",
                )
            try:
                return SourceVerifierApplicationReceiptV3.model_validate(stored["receipt"])
            except (KeyError, PydanticValidationError) as exc:
                raise SourceVerifierDjangoPortError(
                    "SOURCE_VERIFIER_APPLICATION_LEDGER_INVALID",
                    "persisted application receipt is invalid",
                ) from exc

        has_verified_evidence = bool(payload.evidence_snapshot_refs)
        application_type = (
            SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3
            if has_verified_evidence
            else SOURCE_VERIFIER_PROPOSAL_REJECTION_APPLICATION_TYPE_V3
        )
        application, created = ArtifactApplication.objects.get_or_create(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            correlation_id=graph.team_run.correlation_id,
            artifact=artifact,
            application_type=application_type,
            target_entity_type=SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
            target_entity_id=graph.candidate.id,
            target_version=1,
            defaults={
                "application_service_version": SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
                "policy_version": SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            },
        )
        if not created and (
            application.application_service_version != SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3
            or application.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
        ):
            _fail(
                "SOURCE_VERIFIER_APPLICATION_CONFLICT",
                "proposal application exists with another service/policy version",
            )
        if created:
            application.full_clean()
            application.save()

        artifact.status = (
            AgentArtifactStatus.ACCEPTED if has_verified_evidence else AgentArtifactStatus.REJECTED
        )
        artifact.save(update_fields=["status", "updated_at"])
        graph.source_work_item.status = TeamWorkItemStatus.SUCCEEDED
        graph.source_work_item.output_artifact_ids = [str(artifact.id)]
        graph.source_work_item.save(update_fields=["status", "output_artifact_ids", "updated_at"])
        status = (
            SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
            if has_verified_evidence
            else SourceVerifierApplicationStatusV3.REJECTED_NO_FETCH_VERIFIED_EVIDENCE
        )
        reason_codes = (
            ("FETCH_VERIFIED_PROPOSAL_RECORDED",)
            if has_verified_evidence
            else ("NO_FETCH_VERIFIED_EVIDENCE", "QUALIFICATION_REMAINS_UNVERIFIED")
        )
        receipt = SourceVerifierApplicationReceiptV3(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            candidate_observation_ref=request.candidate_observation_ref,
            artifact_ref=request.artifact_ref,
            artifact_content_hash=request.artifact_content_hash,
            application_ref=f"artifact-application:{application.id}",
            status=status,
            proposal_application_recorded=has_verified_evidence,
            reason_codes=reason_codes,
        )
        ledger[request.idempotency_key] = {
            "request_hash": request_hash,
            "receipt": receipt.model_dump(mode="json"),
        }
        usage[SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    @staticmethod
    def _artifact_receipt_from_record(record: dict[str, object]) -> SourceVerificationArtifactRefV3:
        try:
            return SourceVerificationArtifactRefV3.model_validate(record["receipt"])
        except (KeyError, PydanticValidationError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ARTIFACT_LEDGER_INVALID",
                "persisted Artifact receipt is invalid",
            ) from exc

    def _graph_from_persisted_admission(
        self,
        *,
        organization_id: str,
        team_run_id: str,
    ) -> tuple[SourceVerifierRunInputV3, _LockedSourceVerifierGraph, SourceVerifierEvidenceIndexV3]:
        organization_uuid = _uuid_ref(
            organization_id,
            prefix="organization",
            field="organization_id",
        )
        team_run_uuid = _uuid_ref(team_run_id, prefix="team-run", field="team_run_id")
        try:
            team_run = TeamRun.objects.select_for_update().get(
                id=team_run_uuid,
                organization_id=organization_uuid,
            )
        except TeamRun.DoesNotExist as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_TEAM_RUN_NOT_FOUND",
                "TeamRun is unavailable",
            ) from exc
        stored = team_run.usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        try:
            run_input = SourceVerifierRunInputV3.model_validate(stored["run_input"])
            admission = SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
            evidence_index = SourceVerifierEvidenceIndexV3.model_validate(stored["evidence_index"])
        except (KeyError, TypeError, PydanticValidationError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ADMISSION_LEDGER_INVALID",
                "admitted run input/evidence index is absent or invalid",
            ) from exc
        if not admission.admitted:
            _fail("SOURCE_VERIFIER_RUN_NOT_ADMITTED", "blocked runs cannot persist proposals")
        graph = self._locked_graph(run_input, prelocked_team_run=team_run)
        self._assert_evidence_index_scope(run_input, evidence_index)
        return run_input, graph, evidence_index

    @staticmethod
    def _assert_evidence_index_scope(
        run_input: SourceVerifierRunInputV3,
        evidence_index: SourceVerifierEvidenceIndexV3,
    ) -> None:
        if (
            evidence_index.organization_id != run_input.organization_id
            or evidence_index.candidate_observation_ref != run_input.candidate_observation_ref
            or evidence_index.search_run_ref != run_input.search_run_ref
            or evidence_index.evidence_index_ref != run_input.evidence_index_ref
            or evidence_index.evidence_index_hash != run_input.evidence_index_hash
            or evidence_index.source_policy_set_ref != run_input.source_policy_set_ref
            or evidence_index.source_policy_set_hash != run_input.source_policy_set_hash
            or not any(item.evidence for item in evidence_index.predicate_evidence)
        ):
            _fail(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_SCOPE_MISMATCH",
                "evidence projection crossed the frozen candidate/policy scope",
            )

    @staticmethod
    def _locked_evidence_records(
        graph: _LockedSourceVerifierGraph,
    ) -> tuple[SourceEvidenceSnapshot, ...]:
        records = tuple(
            SourceEvidenceSnapshot.objects.select_for_update()
            .select_related("source_fetch_attempt__fetch_provider_binding")
            .filter(
                organization=graph.team_run.organization,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id__isnull=True,
                candidate_observation=graph.candidate,
                source_fetch_attempt__search_run=graph.search_run,
                source_fetch_attempt__status=SearchAttemptStatus.SUCCEEDED,
                source_fetch_attempt__operation_key__isnull=False,
                source_fetch_attempt__provider_admission__isnull=False,
                source_fetch_attempt__ledger_completed_at__isnull=False,
                fetch_receipt_verified=True,
                personal_data_present=False,
            )
            .order_by("captured_at", "id")
        )
        checked_at = graph.checked_at
        eligible: list[SourceEvidenceSnapshot] = []
        for evidence in records:
            attempt = evidence.source_fetch_attempt
            assert attempt is not None
            binding = attempt.fetch_provider_binding
            if (
                attempt.candidate_observation_id != graph.candidate.id
                or attempt.search_run_id != graph.search_run.id
                or attempt.customer_side_effects
                or not attempt.staged_result_hash
                or not attempt.provider_receipt_payload_hash
                or evidence.source_policy_hash != binding.source_policy_hash
                or binding.source_policy_set_hash != graph.study.source_policy_set_hash
                or binding.id != graph.study.search_provider_binding_id
                or binding.persisted_personal_data
                or binding.customer_side_effects
                or binding.customer_write_operations
                or binding.source_policy_document.get("official_or_authorized_interface")
                is not True
                or binding.source_policy_document.get("requires_login") is not False
                or binding.source_policy_document.get("requires_captcha") is not False
                or evidence.captured_at > checked_at
                or (evidence.expires_at is not None and evidence.expires_at <= checked_at)
            ):
                _fail(
                    "SOURCE_VERIFIER_FETCH_EVIDENCE_INVALID",
                    "SourceFetch evidence crossed provider, policy, freshness, or privacy scope",
                )
            eligible.append(evidence)
        return tuple(eligible)

    def _locked_graph(
        self,
        run_input: SourceVerifierRunInputV3,
        *,
        prelocked_team_run: TeamRun | None = None,
    ) -> _LockedSourceVerifierGraph:
        organization_id = _uuid_ref(
            run_input.organization_id,
            prefix="organization",
            field="organization_id",
        )
        team_id = _uuid_ref(run_input.team_id, prefix="company-growth-team", field="team_id")
        binding_id = _uuid_ref(
            run_input.runtime_binding_id,
            prefix="runtime-binding",
            field="runtime_binding_id",
        )
        team_run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
        mandate_id = _mandate_id(run_input)
        study_id = _uuid_ref(run_input.study_ref, prefix="live-shadow-study", field="study_ref")
        search_run_id = _uuid_ref(
            run_input.search_run_ref,
            prefix="search-run",
            field="search_run_ref",
        )
        candidate_id = _uuid_ref(
            run_input.candidate_observation_ref,
            prefix="search-candidate-observation",
            field="candidate_observation_ref",
        )
        account_item_id = _uuid_ref(
            run_input.account_researcher_work_item_ref,
            prefix="team-work-item",
            field="account_researcher_work_item_ref",
        )
        source_item_id = _uuid_ref(
            run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
            field="source_verifier_work_item_ref",
        )
        checked_at = timezone.now()
        try:
            team_run = prelocked_team_run or (
                TeamRun.objects.select_for_update()
                .select_related("organization", "team", "runtime_binding", "mandate")
                .get(id=team_run_id, organization_id=organization_id)
            )
            if prelocked_team_run is not None:
                team_run = TeamRun.objects.select_related(
                    "organization", "team", "runtime_binding", "mandate"
                ).get(id=prelocked_team_run.id)
            study = (
                LiveShadowStudy.objects.select_for_update()
                .select_related("runtime_binding", "mandate", "search_provider_binding")
                .get(id=study_id, organization_id=organization_id)
            )
            search_run = SearchRun.objects.select_for_update().get(
                id=search_run_id,
                organization_id=organization_id,
            )
            candidate = SearchCandidateObservation.objects.select_for_update().get(
                id=candidate_id,
                organization_id=organization_id,
            )
            work_items = {
                item.id: item
                for item in TeamWorkItem.objects.select_for_update().filter(
                    id__in=(account_item_id, source_item_id),
                    organization_id=organization_id,
                    team_run_id=team_run_id,
                )
            }
        except (
            TeamRun.DoesNotExist,
            LiveShadowStudy.DoesNotExist,
            SearchRun.DoesNotExist,
            SearchCandidateObservation.DoesNotExist,
        ) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_SCOPE_NOT_FOUND",
                "TeamRun, Study, SearchRun, candidate, or WorkItem is unavailable",
            ) from exc
        if set(work_items) != {account_item_id, source_item_id}:
            _fail("SOURCE_VERIFIER_WORK_ITEM_SCOPE_INVALID", "both distinct WorkItems are required")
        account_item = work_items[account_item_id]
        source_item = work_items[source_item_id]
        team = team_run.team
        binding = team_run.runtime_binding
        mandate = team_run.mandate
        persisted = team_run.usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        initial_admission = persisted is None
        if (
            team_run.id != team_run_id
            or team_run.team_id != team_id
            or team_run.runtime_binding_id != binding_id
            or team_run.mandate_id != mandate_id
            or team_run.mandate_version != run_input.mandate_version
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.scenario_id is not None
            or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
            or (initial_admission and team_run.status != TeamRunStatus.RUNNING)
            or team_run.deadline_at <= checked_at
        ):
            _fail("SOURCE_VERIFIER_TEAM_RUN_FENCE_MISMATCH", "TeamRun is not runnable")
        if (
            team.organization_id != organization_id
            or team.status != TeamStatus.ACTIVE
            or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V2
            or team.active_runtime_binding_id != binding.id
            or binding.team_id != team.id
            or binding.mandate_id != mandate.id
            or binding.mandate_version != mandate.version
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.desired_state != RuntimeDesiredState.RUNNING
            or binding.observed_state != RuntimeObservedState.RUNNING
        ):
            _fail(
                "SOURCE_VERIFIER_AGENT_LED_BINDING_FENCE_MISMATCH",
                "runtime binding is not the active Agent-led LIVE research binding",
            )
        if (
            mandate.organization_id != organization_id
            or mandate.company_growth_team_id != team.id
            or mandate.execution_mode != ExecutionMode.LIVE
            or mandate.status != MandateStatus.ACTIVE
            or mandate.version != run_input.mandate_version
            or mandate_content_hash(mandate) != run_input.mandate_content_hash
            or mandate.effective_from > checked_at
            or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
        ):
            _fail("SOURCE_VERIFIER_MANDATE_FENCE_MISMATCH", "Mandate is stale or inactive")
        if (
            study.mandate_id != mandate.id
            or study.mandate_version != mandate.version
            or study.runtime_binding_id != binding.id
            or study.runtime_activation_epoch != binding.activation_epoch
            or study.runtime_generation != binding.generation
            or study.lineage_state != "BOUND"
            or study.admitted_at > checked_at
            or study.expires_at <= checked_at
            or study.source_policy_set_hash is None
            or _plain_hash(
                study.source_policy_set_hash,
                field="study.source_policy_set_hash",
            )
            != run_input.source_policy_set_hash
        ):
            _fail("SOURCE_VERIFIER_STUDY_FENCE_MISMATCH", "Study lineage or policy drifted")
        if (
            search_run.study_id != study.id
            or search_run.mandate_id != mandate.id
            or search_run.mandate_version != mandate.version
            or search_run.runtime_binding_id != binding.id
            or search_run.runtime_activation_epoch != binding.activation_epoch
            or search_run.runtime_generation != binding.generation
            or search_run.status not in {SearchRunStatus.RUNNING, SearchRunStatus.COMPLETED}
            or candidate.search_run_id != search_run.id
            or search_run.correlation_id != team_run.correlation_id
            or candidate.correlation_id != team_run.correlation_id
        ):
            _fail(
                "SOURCE_VERIFIER_SEARCH_LINEAGE_MISMATCH",
                "SearchRun/candidate crossed the TeamRun/Study lineage",
            )
        required_input_refs = {
            run_input.study_ref,
            run_input.search_run_ref,
            run_input.candidate_observation_ref,
            run_input.account_researcher_work_item_ref,
            run_input.evidence_index_ref,
        }
        if (
            account_item.id == source_item.id
            or account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
            or account_item.status != TeamWorkItemStatus.SUCCEEDED
            or account_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
            or account_item.subject_id != candidate.id
            or not account_item.output_artifact_ids
            or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
            or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
            or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
            or source_item.subject_id != candidate.id
            or source_item.parent_work_item_id != account_item.id
            or source_item.max_attempts != 1
            or source_item.attempt_count not in {0, 1}
            or source_item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.SUCCEEDED,
            }
            or source_item.required_artifact_schema.get("schema_version")
            != SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3
            or source_item.prompt_version != run_input.prompt_bundle_version
            or source_item.model_snapshot != run_input.model_bundle_version
            or not required_input_refs.issubset(set(source_item.input_refs))
        ):
            _fail(
                "SOURCE_VERIFIER_WORK_ITEM_SCOPE_INVALID",
                "AccountResearcher parent or SourceVerifier candidate WorkItem drifted",
            )
        if not AgentArtifact.objects.filter(
            id__in=account_item.output_artifact_ids,
            organization_id=organization_id,
            team_run=team_run,
            work_item=account_item,
            producer_role=AgentRole.ACCOUNT_RESEARCHER,
            status=AgentArtifactStatus.ACCEPTED,
        ).exists():
            _fail(
                "SOURCE_VERIFIER_ACCOUNT_RESEARCH_LINEAGE_INVALID",
                "AccountResearcher WorkItem lacks its accepted discovery Artifact",
            )
        return _LockedSourceVerifierGraph(
            team_run=team_run,
            study=study,
            search_run=search_run,
            candidate=candidate,
            account_work_item=account_item,
            source_work_item=source_item,
            checked_at=checked_at,
        )


class _LockedSourceVerifierGraph:
    __slots__ = (
        "team_run",
        "study",
        "search_run",
        "candidate",
        "account_work_item",
        "source_work_item",
        "checked_at",
    )

    def __init__(
        self,
        *,
        team_run: TeamRun,
        study: LiveShadowStudy,
        search_run: SearchRun,
        candidate: SearchCandidateObservation,
        account_work_item: TeamWorkItem,
        source_work_item: TeamWorkItem,
        checked_at: datetime,
    ) -> None:
        self.team_run = team_run
        self.study = study
        self.search_run = search_run
        self.candidate = candidate
        self.account_work_item = account_work_item
        self.source_work_item = source_work_item
        self.checked_at = checked_at


def build_django_source_verifier_runtime_port_v3() -> object:
    """Build the production port; no in-memory or fixture fallback is allowed."""

    from .source_verifier_team_run_port import RoutedDjangoSourceVerifierRuntimePortV3

    return RoutedDjangoSourceVerifierRuntimePortV3(
        legacy_port=DjangoPostgresSourceVerifierRuntimePortV3()
    )


__all__ = [
    "DjangoFetchVerifiedEvidenceIndexProjectionV3",
    "DjangoPostgresSourceVerifierRuntimePortV3",
    "SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3",
    "SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3",
    "SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3",
    "SOURCE_VERIFIER_EVIDENCE_PROJECTION_KEY_V3",
    "SourceVerifierDjangoPortError",
    "SourceVerifierEvidenceIndexNotReady",
    "SourceVerifierEvidenceIndexProjectionV3",
    "build_django_source_verifier_runtime_port_v3",
]
