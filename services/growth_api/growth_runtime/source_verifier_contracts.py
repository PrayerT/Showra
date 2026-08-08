"""Ref-only DTOs for the roster v2 SourceVerifier WorkItem.

Discovery and verification are two independent, auditable WorkItems.  The
SourceVerifier receives only candidate refs and opaque source locators; it
must independently re-fetch sources and must not restate a Search snippet as
verification.  Its Artifact may only contain attempt/receipt/snapshot refs,
hashes, predicate proposals and reason codes - never raw candidate documents,
snippets, contact details or VERIFIED_* grants.

Legal-entity and qualification conclusions belong exclusively to deterministic
application services driven by verified receipts.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .journey_contracts import (
    ContentHash,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
)

REFETCH_AND_VERIFY_ACCOUNT_SOURCES = "REFETCH_AND_VERIFY_ACCOUNT_SOURCES"
SOURCE_VERIFICATION = "SOURCE_VERIFICATION"

CandidateObservationRef = Annotated[
    str,
    Field(
        pattern=(
            r"^search-candidate-observation:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SearchRunRef = Annotated[
    str,
    Field(
        pattern=(
            r"^search-run:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
TeamWorkItemRef = Annotated[
    str,
    Field(
        pattern=(
            r"^team-work-item:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SourceFetchAttemptRef = Annotated[
    str,
    Field(
        pattern=(
            r"^source-fetch-attempt:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SourceEvidenceSnapshotRef = Annotated[
    str,
    Field(
        pattern=(
            r"^source-evidence-snapshot:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]


class SourceVerifierWorkItemInputV2(StrictJourneyRuntimeDTO):
    """Control-plane input for one REFETCH_AND_VERIFY_ACCOUNT_SOURCES WorkItem.

    Only refs and opaque locators cross this boundary.  No candidate text,
    snippet or contact data is carried here.
    """

    schema_version: Literal["showra.growth.source-verifier-work-item.v2"] = (
        "showra.growth.source-verifier-work-item.v2"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    source_locator_refs: tuple[Reference, ...]
    source_policy_version: str
    max_attempts: int = Field(default=3, ge=1, le=5)
    deadline_seconds: int = Field(default=300, ge=60, le=900)


class SourceVerifierPredicateProposalV2(StrictJourneyRuntimeDTO):
    """Per-predicate proposal from the verifier agent.

    ``status`` is only a proposal: final predicate values are computed
    deterministically by the qualification gate from verified receipts.
    """

    predicate: Literal[
        "LEGAL_ENTITY_IDENTITY",
        "DIRECT_ACCOUNT_RELATIONSHIP",
        "CHANNEL_AVAILABILITY",
    ]
    status: Literal["SUPPORTED", "UNKNOWN", "CONFLICTED"]
    reason_codes: tuple[ReasonCode, ...] = ()


class SourceVerificationArtifactV2(StrictJourneyRuntimeDTO):
    """Artifact written by the SourceVerifier WorkItem.

    Contains only refs, hashes, predicate proposals and reason codes.
    """

    schema_version: Literal["showra.growth.source-verification-artifact.v2"] = (
        "showra.growth.source-verification-artifact.v2"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    source_fetch_attempt_refs: tuple[SourceFetchAttemptRef, ...]
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...]
    evidence_content_hashes: tuple[ContentHash, ...]
    predicate_proposals: tuple[SourceVerifierPredicateProposalV2, ...]
    reason_codes: tuple[ReasonCode, ...] = ()
