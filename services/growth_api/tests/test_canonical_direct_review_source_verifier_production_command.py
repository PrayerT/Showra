from __future__ import annotations

import inspect
import json
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command

from growth_runtime.canonical_direct_review_source_verifier_production import (
    produce_canonical_direct_review_source_verifier_v1,
)
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.management.commands import (
    produce_canonical_direct_review_source_verifier as command,
)


def _receipt_ids() -> dict[str, str]:
    return {key: str(uuid4()) for key in command.CANONICAL_DIRECT_REVIEW_RECEIPT_ID_KEYS_V1}


def test_command_accepts_only_exact_ids_and_dispatches_without_predicate_map(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = _receipt_ids()
    output = StringIO()
    model_manifest = object()
    run_input = SimpleNamespace(
        organization_id=f"organization:{values['organization_id']}",
        team_run_id=f"team-run:{uuid4()}",
        workflow_id=f"canonical-direct-review:{values['organization_id']}:{uuid4()}",
        model_manifest=model_manifest,
    )
    preparation = SimpleNamespace(
        run_input=run_input,
        created=True,
        account_application_artifact_ref=f"agent-artifact:{uuid4()}",
        account_application_artifact_hash="sha256:" + "a" * 64,
    )
    preflight = SimpleNamespace(
        run_input=run_input,
        state="READY_TO_START_OR_FOLLOW",
        frozen_preflight_hash="sha256:" + "b" * 64,
        team_run_id=run_input.team_run_id.removeprefix("team-run:"),
        workflow_id=run_input.workflow_id,
        as_document=lambda: {"state": "READY_TO_START_OR_FOLLOW"},
    )
    prepared: list[dict[str, str]] = []
    dispatched: list[tuple[object, RuntimeConnectionSettings]] = []
    mode_checks: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(
        command,
        "prepare_canonical_direct_review_source_verifier_run_v1",
        lambda **kwargs: prepared.append(kwargs) or preparation,
    )
    monkeypatch.setattr(
        command,
        "canonical_direct_review_model_manifest_v1",
        lambda **kwargs: model_manifest,
    )
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: preflight,
    )
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace="caller-controlled-namespace",
                task_queue="caller-controlled-queue",
            )
        ),
    )
    monkeypatch.setattr(
        command,
        "call_command",
        lambda name, **options: mode_checks.append((name, options)),
    )

    async def dispatch(value: object, *, settings: RuntimeConnectionSettings) -> object:
        dispatched.append((value, settings))
        return SimpleNamespace(id=run_input.workflow_id)

    monkeypatch.setattr(command, "_dispatch_prepared_run", dispatch)
    call_command(
        "produce_canonical_direct_review_source_verifier",
        receipt_ids_json=json.dumps(values),
        execute_approved_model=True,
        stdout=output,
    )

    assert prepared == [values]
    assert "predicate_outcomes" not in prepared[0]
    assert "semantic_decisions" not in prepared[0]
    assert dispatched == [
        (
            preparation,
            RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace="showra-growth-live-shadow-v1",
                task_queue="showra-growth-canonical-direct-review-source-verifier-v1",
            ),
        )
    ]
    assert mode_checks == [
        (
            "check_growth_mode_isolation",
            {"expected_mode": "LIVE", "expected_role": "showra_growth_live"},
        )
    ]
    document = json.loads(output.getvalue())
    assert document["temporal_command"] == "START_OR_FOLLOW"
    assert document["semantic_decisions_accepted_from_caller"] is False
    assert document["model_executed_in_command"] is False
    assert document["qualification_grant"] is False
    assert document["page_authorization"] == "NONE"
    assert document["delivery_authorization"] == "NONE"


@pytest.mark.parametrize("forged_key", ["predicate_outcomes", "semantic_decisions"])
def test_command_rejects_caller_authored_semantics(forged_key: str) -> None:
    values = _receipt_ids()
    values[forged_key] = {"MAKE_OR_BUY": "SUPPORTED"}
    with pytest.raises(CommandError, match="exact canonical receipt-ID key set"):
        call_command(
            "produce_canonical_direct_review_source_verifier",
            receipt_ids_json=json.dumps(values),
            check_only=True,
        )


def test_command_rejects_missing_target_discovery_receipt() -> None:
    values = _receipt_ids()
    values.pop("related_target_discovery_attempt_id")
    with pytest.raises(CommandError, match="exact canonical receipt-ID key set"):
        call_command(
            "produce_canonical_direct_review_source_verifier",
            receipt_ids_json=json.dumps(values),
            check_only=True,
        )


def test_check_only_never_prepares_or_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    values = _receipt_ids()
    run_input = SimpleNamespace(
        model_manifest="approved-model-manifest",
        organization_id=f"organization:{values['organization_id']}",
        team_run_id=f"team-run:{uuid4()}",
        workflow_id=f"canonical-direct-review:{values['organization_id']}:{uuid4()}",
    )
    preflight = SimpleNamespace(
        run_input=run_input,
        as_document=lambda: {"state": "READY_TO_PREPARE", "provider_call_count": 0},
    )
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: preflight,
    )
    monkeypatch.setattr(
        command,
        "canonical_direct_review_model_manifest_v1",
        lambda **kwargs: run_input.model_manifest,
    )
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233", namespace="ignored", task_queue="ignored"
            )
        ),
    )
    monkeypatch.setattr(
        command,
        "prepare_canonical_direct_review_source_verifier_run_v1",
        lambda **kwargs: pytest.fail("check-only must not prepare a TeamRun"),
    )
    output = StringIO()
    call_command(
        "produce_canonical_direct_review_source_verifier",
        receipt_ids_json=json.dumps(values),
        check_only=True,
        stdout=output,
    )
    document = json.loads(output.getvalue())
    assert document == {"mode": "CHECK_ONLY", "preflight": preflight.as_document()}


def test_execute_rejects_post_prepare_preflight_drift_before_temporal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = _receipt_ids()
    run_input = SimpleNamespace(model_manifest="approved", workflow_id="workflow:exact")
    before = SimpleNamespace(
        run_input=run_input,
        state="READY_TO_PREPARE",
        frozen_preflight_hash="sha256:" + "a" * 64,
    )
    drifted = SimpleNamespace(
        run_input=run_input,
        state="READY_TO_START_OR_FOLLOW",
        frozen_preflight_hash="sha256:" + "b" * 64,
    )
    preparation = SimpleNamespace(run_input=run_input, created=True)
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: next(iter([before, drifted])),
    )
    # A stateful iterator is clearer than allowing the Temporal boundary to run.
    sequence = iter((before, drifted))
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: next(sequence),
    )
    monkeypatch.setattr(
        command,
        "canonical_direct_review_model_manifest_v1",
        lambda **kwargs: run_input.model_manifest,
    )
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        command,
        "prepare_canonical_direct_review_source_verifier_run_v1",
        lambda **kwargs: preparation,
    )
    monkeypatch.setattr(
        command,
        "_dispatch_prepared_run",
        lambda *args, **kwargs: pytest.fail("drift must prevent Temporal dispatch"),
    )
    with pytest.raises(CommandError, match="CANONICAL_DIRECT_REVIEW_START_PREFLIGHT_DRIFT"):
        call_command(
            "produce_canonical_direct_review_source_verifier",
            receipt_ids_json=json.dumps(values),
            execute_approved_model=True,
        )


def test_already_completed_uses_strict_inspector_without_temporal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = _receipt_ids()
    run_input = SimpleNamespace(model_manifest="approved")
    preflight = SimpleNamespace(
        run_input=run_input,
        state="ALREADY_COMPLETED",
        organization_id=values["organization_id"],
        team_run_id=str(uuid4()),
        as_document=lambda: {"state": "ALREADY_COMPLETED"},
    )
    completion = SimpleNamespace(as_document=lambda: {"receipt_hash": "sha256:" + "c" * 64})
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: preflight,
    )
    monkeypatch.setattr(
        command,
        "canonical_direct_review_model_manifest_v1",
        lambda **kwargs: run_input.model_manifest,
    )
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "growth_runtime.controlled_private_page_receipt_operations."
        "inspect_direct_review_completion_v1",
        lambda **kwargs: completion,
    )
    monkeypatch.setattr(
        command,
        "prepare_canonical_direct_review_source_verifier_run_v1",
        lambda **kwargs: pytest.fail("ALREADY must not prepare"),
    )
    output = StringIO()
    call_command(
        "produce_canonical_direct_review_source_verifier",
        receipt_ids_json=json.dumps(values),
        execute_approved_model=True,
        stdout=output,
    )
    document = json.loads(output.getvalue())
    assert document["state"] == "ALREADY_COMPLETED"
    assert document["temporal_start_count"] == document["model_request_count"] == 0


def test_temporal_error_is_not_reported_as_success(monkeypatch: pytest.MonkeyPatch) -> None:
    values = _receipt_ids()
    run_input = SimpleNamespace(model_manifest="approved", workflow_id="workflow:exact")
    preflight = SimpleNamespace(
        run_input=run_input,
        state="READY_TO_START_OR_FOLLOW",
        frozen_preflight_hash="sha256:" + "a" * 64,
    )
    monkeypatch.setattr(
        command,
        "preflight_canonical_direct_review_start_v1",
        lambda **kwargs: preflight,
    )
    monkeypatch.setattr(
        command,
        "canonical_direct_review_model_manifest_v1",
        lambda **kwargs: run_input.model_manifest,
    )
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233", namespace="ignored", task_queue="ignored"
            )
        ),
    )
    monkeypatch.setattr(
        command,
        "prepare_canonical_direct_review_source_verifier_run_v1",
        lambda **kwargs: SimpleNamespace(run_input=run_input, created=False),
    )

    async def temporal_failure(*args, **kwargs) -> object:
        raise RuntimeError("TEMPORAL_RESPONSE_LOST")

    monkeypatch.setattr(command, "_dispatch_prepared_run", temporal_failure)
    with pytest.raises(CommandError, match="TEMPORAL_RESPONSE_LOST"):
        call_command(
            "produce_canonical_direct_review_source_verifier",
            receipt_ids_json=json.dumps(values),
            execute_approved_model=True,
        )


def test_internal_sink_has_no_fixed_semantic_default_or_server_supported_builder() -> None:
    parameters = inspect.signature(produce_canonical_direct_review_source_verifier_v1).parameters
    assert "semantic_decisions" not in parameters
    parameter = parameters["proposal_write"]
    assert parameter.default is inspect.Parameter.empty
    source = inspect.getsource(produce_canonical_direct_review_source_verifier_v1)
    assert "_fixed_semantic_decisions" not in source
    assert "SourceVerifierProposalStatusV3.SUPPORTED" not in source
