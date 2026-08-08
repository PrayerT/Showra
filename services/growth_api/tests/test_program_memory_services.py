from __future__ import annotations

import json

import pytest

from audit.models import AuditEvent
from organizations.models import Organization
from portfolio.contracts import canonical_sha256
from team_runtime.models import MemoryRecord, MemoryRecordStatus
from team_runtime.program_memory_services import (
    PROGRAM_MEMORY_SCOPE_TYPE,
    PROGRAM_PLAYBOOK_MEMORY_TYPE,
    ProgramMemoryError,
    ensure_graduated_program_memory,
    resolve_active_program_memory,
    verified_program_memory_hash,
)
from tests.test_program_campaign_services import _promoted_program

pytestmark = pytest.mark.django_db


def test_seeded_program_memory_is_structured_hashed_scoped_and_context_only() -> None:
    graph, providers, program = _promoted_program("program-memory-seed")

    result = ensure_graduated_program_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        request_id="program-memory-seed-request",
    )
    memory = MemoryRecord.objects.get(id=result.memory_id)

    assert result.created is True
    assert result.memory_ref == f"memory-record:{memory.id}:v1"
    assert result.content_hash == verified_program_memory_hash(memory)
    assert memory.scope_type == PROGRAM_MEMORY_SCOPE_TYPE
    assert memory.scope_id == program.id
    assert memory.memory_type == PROGRAM_PLAYBOOK_MEMORY_TYPE
    assert memory.status == MemoryRecordStatus.ACTIVE
    assert memory.execution_mode == program.execution_mode
    assert memory.simulation is True
    assert memory.scenario_id == program.scenario_id
    assert memory.correlation_id == program.correlation_id
    assert memory.source_artifact_id is None
    assert memory.expires_at is not None
    assert memory.expires_at > memory.valid_from
    assert memory.structured_value["authority_boundary"] == {
        "can_inform_strategy": True,
        "can_authorize_delivery": False,
        "can_override_suppression": False,
        "can_expand_budget_or_region": False,
    }
    assert memory.structured_value["evidence_boundary"]["does_not_prove"] == [
        "REAL_MARKET_DEMAND",
        "REAL_MESSAGE_DELIVERY",
        "REAL_BUYER_INTENT",
    ]
    # The reusable seed may contain strategy and evidence refs, never customer/contact rows.
    assert "sim-account-" not in json.dumps(memory.structured_value, sort_keys=True)
    assert "channel_endpoint" not in json.dumps(memory.structured_value, sort_keys=True)
    assert providers.external_side_effect_count == 0

    audit = AuditEvent.objects.get(
        organization=graph["organization"],
        action="growth_program.memory.seeded",
        entity_id=memory.id,
    )
    assert audit.execution_mode == program.execution_mode
    assert audit.after["authority"] == "CONTEXT_ONLY"
    assert audit.after["content_hash"] == result.content_hash


def test_program_memory_seed_and_resolution_are_idempotent() -> None:
    graph, _providers, program = _promoted_program("program-memory-idempotent")
    command = {
        "organization_id": graph["organization"].id,
        "growth_program_id": program.id,
    }

    first = ensure_graduated_program_memory(**command)
    replay = ensure_graduated_program_memory(**command)
    resolved = resolve_active_program_memory(**command, as_of=program.started_at)

    assert first.created is True
    assert replay.created is False
    assert replay.memory_id == first.memory_id
    assert replay.content_hash == first.content_hash
    assert resolved.memory_id == first.memory_id
    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 1
    assert (
        AuditEvent.objects.filter(
            organization=graph["organization"],
            action="growth_program.memory.seeded",
        ).count()
        == 1
    )


def test_program_memory_rejects_payload_tampering_and_expired_reads() -> None:
    graph, _providers, program = _promoted_program("program-memory-tamper")
    seeded = ensure_graduated_program_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
    )
    memory = MemoryRecord.objects.get(id=seeded.memory_id)
    tampered = dict(memory.structured_value)
    tampered["authority_boundary"] = {
        **tampered["authority_boundary"],
        "can_authorize_delivery": True,
    }
    MemoryRecord.objects.filter(id=memory.id).update(structured_value=tampered)

    with pytest.raises(ProgramMemoryError, match="PROGRAM_MEMORY_HASH_INVALID"):
        resolve_active_program_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            as_of=program.started_at,
        )

    MemoryRecord.objects.filter(id=memory.id).update(structured_value=memory.structured_value)
    with pytest.raises(ProgramMemoryError, match="PROGRAM_MEMORY_NOT_EFFECTIVE"):
        resolve_active_program_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            as_of=seeded.expires_at,
        )


def test_program_memory_never_crosses_organization_or_active_status() -> None:
    graph, _providers, program = _promoted_program("program-memory-isolation")
    seeded = ensure_graduated_program_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
    )
    foreign = Organization.objects.create(name="Foreign memory org", slug="foreign-memory-org")

    with pytest.raises(ProgramMemoryError, match="PROGRAM_MEMORY_PROGRAM_NOT_FOUND"):
        resolve_active_program_memory(
            organization_id=foreign.id,
            growth_program_id=program.id,
            as_of=program.started_at,
        )

    MemoryRecord.objects.filter(id=seeded.memory_id).update(status=MemoryRecordStatus.INVALIDATED)
    with pytest.raises(ProgramMemoryError, match="PROGRAM_MEMORY_ACTIVE_SET_INVALID"):
        resolve_active_program_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            as_of=program.started_at,
        )


def test_program_memory_rejects_rehashed_but_drifted_playbook_lineage() -> None:
    graph, _providers, program = _promoted_program("program-memory-playbook-drift")
    drifted = dict(program.validated_playbook)
    drifted["graduation_policy_input_hash"] = "sha256:" + "9" * 64
    # A caller cannot make a changed source legitimate by merely recomputing its envelope hash.
    unsigned = dict(drifted)
    unsigned.pop("content_hash")
    drifted["content_hash"] = canonical_sha256(unsigned)
    type(program).objects.filter(id=program.id).update(validated_playbook=drifted)

    with pytest.raises(ProgramMemoryError, match="PROGRAM_MEMORY_DECISION_LINEAGE_INVALID"):
        ensure_graduated_program_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
        )
