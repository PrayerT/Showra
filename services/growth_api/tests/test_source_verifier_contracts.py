"""Contract tests for the roster v2 SourceVerifier lane.

The SourceVerifier WorkItem boundary must stay ref-only: no candidate text,
snippets, contact data or VERIFIED_* grants may cross it.  Legal-entity and
qualification conclusions belong to deterministic application services.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from growth_runtime.source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SOURCE_VERIFICATION,
    SourceVerificationArtifactV2,
    SourceVerifierPredicateProposalV2,
    SourceVerifierWorkItemInputV2,
)
from team_runtime.models import AgentRole
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

_CANDIDATE_REF = f"search-candidate-observation:{uuid.uuid4()}"
_SEARCH_RUN_REF = f"search-run:{uuid.uuid4()}"
_WORK_ITEM_REF = f"team-work-item:{uuid.uuid4()}"
_ATTEMPT_REF = f"source-fetch-attempt:{uuid.uuid4()}"
_SNAPSHOT_REF = f"source-evidence-snapshot:{uuid.uuid4()}"
_SHA = "a" * 64


def _work_item_input() -> SourceVerifierWorkItemInputV2:
    return SourceVerifierWorkItemInputV2(
        organization_id="org-sintera-001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        account_researcher_work_item_ref=_WORK_ITEM_REF,
        source_locator_refs=("provider-locator:registry-cn-001",),
        source_policy_version="dashscope-web-search-source-policy-v1",
    )


def test_source_verifier_work_item_input_accepts_refs_only() -> None:
    contract = _work_item_input()
    assert contract.schema_version == "showra.growth.source-verifier-work-item.v2"
    assert contract.max_attempts == 3


def test_source_verifier_work_item_rejects_candidate_text_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(
            **_work_item_input().model_dump(),
            legal_name="江苏恒立液压股份有限公司",
        )


def test_work_item_rejects_arbitrary_extra_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(
            **_work_item_input().model_dump(),
            contact_email="sales@example.com",
        )


def test_locator_refs_are_opaque_and_limited() -> None:
    payload = _work_item_input().model_dump()
    payload["source_locator_refs"] = ("not-an-opaque-locator with spaces",)
    with pytest.raises(ValidationError):
        SourceVerifierWorkItemInputV2(**payload)


def test_verification_artifact_holds_only_refs_hashes_and_proposals() -> None:
    artifact = SourceVerificationArtifactV2(
        organization_id="org-sintera-001",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        source_fetch_attempt_refs=(_ATTEMPT_REF,),
        evidence_snapshot_refs=(_SNAPSHOT_REF,),
        evidence_content_hashes=(_SHA,),
        predicate_proposals=(
            SourceVerifierPredicateProposalV2(
                predicate="LEGAL_ENTITY_IDENTITY",
                status="SUPPORTED",
                reason_codes=("OFFICIAL_REGISTRY_RECORD",),
            ),
        ),
    )
    assert artifact.schema_version == "showra.growth.source-verification-artifact.v2"
    assert artifact.predicate_proposals[0].predicate == "LEGAL_ENTITY_IDENTITY"


def test_artifact_rejects_raw_source_document_payload() -> None:
    with pytest.raises(ValidationError):
        SourceVerificationArtifactV2(
            organization_id="org-sintera-001",
            candidate_observation_ref=_CANDIDATE_REF,
            search_run_ref=_SEARCH_RUN_REF,
            source_fetch_attempt_refs=(_ATTEMPT_REF,),
            evidence_snapshot_refs=(),
            evidence_content_hashes=(),
            predicate_proposals=(),
            raw_snippet="Company registered on registry.cn",
        )


def test_artifact_rejects_verification_grant_fields() -> None:
    with pytest.raises(ValidationError):
        SourceVerificationArtifactV2(
            organization_id="org-sintera-001",
            candidate_observation_ref=_CANDIDATE_REF,
            search_run_ref=_SEARCH_RUN_REF,
            source_fetch_attempt_refs=(),
            evidence_snapshot_refs=(),
            evidence_content_hashes=(),
            predicate_proposals=(),
            verified_legal_entity="TRUE",
        )


def test_roster_v2_constants_are_frozen() -> None:
    assert COMPANY_GROWTH_ROSTER_VERSION_V2 == "company-growth-roster-v2"
    assert REFETCH_AND_VERIFY_ACCOUNT_SOURCES == "REFETCH_AND_VERIFY_ACCOUNT_SOURCES"
    assert SOURCE_VERIFICATION == "SOURCE_VERIFICATION"


def test_source_verifier_role_is_in_agent_role_choices() -> None:
    assert AgentRole.SOURCE_VERIFIER.value == "SOURCE_VERIFIER"


def test_predicate_proposal_rejects_unknown_predicates() -> None:
    with pytest.raises(ValidationError):
        SourceVerifierPredicateProposalV2(
            predicate="BUYER_INTENT",
            status="SUPPORTED",
        )
