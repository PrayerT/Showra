"""Prepare and dispatch the dedicated direct-review SourceVerifier Workflow.

The legacy direct ORM producer is intentionally unreachable from this command.
Callers submit only the exact-operation receipt IDs; the server rebuilds every
ref/hash, creates a fresh receipt-bound TeamRun, and starts-or-follows the
one-model-request/no-tool Temporal Workflow.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.canonical_direct_review_source_verifier_dispatcher import (
    CanonicalDirectReviewDispatcherV1,
)
from growth_runtime.canonical_direct_review_source_verifier_django_port import (
    CanonicalDirectReviewDjangoPortError,
    CanonicalDirectReviewPreparationV1,
    prepare_canonical_direct_review_source_verifier_run_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_model_binding import (
    assert_canonical_direct_review_model_manifest_v1,
    canonical_direct_review_model_manifest_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_preflight import (
    CanonicalDirectReviewPreflightError,
    preflight_canonical_direct_review_start_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime import (
    connect_canonical_direct_review_runtime_client_v1,
)
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1

CANONICAL_DIRECT_REVIEW_RECEIPT_ID_KEYS_V1 = frozenset(
    {
        "organization_id",
        "search_run_id",
        "candidate_observation_id",
        "registry_attempt_id",
        "issuer_profile_attempt_id",
        "identity_bundle_id",
        "registry_evidence_snapshot_id",
        "legal_entity_id",
        "source_search_run_id",
        "source_candidate_observation_id",
        "source_fetch_attempt_id",
        "source_fetch_authority_pin_id",
        "source_evidence_snapshot_id",
        "related_entity_observation_id",
        "related_target_discovery_attempt_id",
    }
)


async def _dispatch_prepared_run(
    preparation: CanonicalDirectReviewPreparationV1,
    *,
    settings: RuntimeConnectionSettings,
) -> object:
    assert_canonical_direct_review_model_manifest_v1(
        preparation.run_input.model_manifest,
        require_approved_live_model=True,
    )
    client = await connect_canonical_direct_review_runtime_client_v1(
        address=settings.address,
        namespace=settings.namespace,
    )
    dispatcher = CanonicalDirectReviewDispatcherV1(
        client,
        task_queue=settings.task_queue,
    )
    return await dispatcher.start_run(preparation.run_input)


class Command(BaseCommand):
    help = (
        "Rebuild exact direct-review lineage from explicit receipt IDs, prepare a "
        "fresh LIVE TeamRun, and start-or-follow the dedicated one-model/no-tool "
        "SourceVerifier Workflow. No predicates or semantic decisions are accepted."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--receipt-ids-json",
            required=True,
            help="JSON object containing exactly the versioned receipt-ID key set",
        )
        gate = parser.add_mutually_exclusive_group(required=True)
        gate.add_argument("--check-only", action="store_true")
        gate.add_argument("--execute-approved-model", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        del args
        try:
            values: Any = json.loads(options["receipt_ids_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--receipt-ids-json must be one JSON object") from exc
        if not isinstance(values, dict) or frozenset(values) != (
            CANONICAL_DIRECT_REVIEW_RECEIPT_ID_KEYS_V1
        ):
            raise CommandError(
                "--receipt-ids-json must contain the exact canonical receipt-ID key set"
            )
        if any(not isinstance(value, str) or not value.strip() for value in values.values()):
            raise CommandError("all canonical receipt IDs must be non-empty strings")

        call_command(
            "check_growth_mode_isolation",
            expected_mode="LIVE",
            expected_role="showra_growth_live",
        )
        try:
            before = preflight_canonical_direct_review_start_v1(receipt_ids=values)
            expected_model_manifest = canonical_direct_review_model_manifest_v1(
                require_approved_live_model=True
            )
            if before.run_input.model_manifest != expected_model_manifest:
                raise RuntimeError("CANONICAL_DIRECT_REVIEW_MODEL_MANIFEST_DRIFT")
            if options["check_only"]:
                self.stdout.write(
                    json.dumps(
                        {"mode": "CHECK_ONLY", "preflight": before.as_document()},
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return
            if before.state == "ALREADY_COMPLETED":
                from growth_runtime.controlled_private_page_receipt_operations import (
                    inspect_direct_review_completion_v1,
                )

                completion = inspect_direct_review_completion_v1(
                    organization_id=before.organization_id,
                    team_run_id=before.team_run_id,
                )
                self.stdout.write(
                    json.dumps(
                        {
                            "mode": "EXECUTE_APPROVED_MODEL",
                            "state": "ALREADY_COMPLETED",
                            "preflight": before.as_document(),
                            "completion": completion.as_document(),
                            "temporal_start_count": 0,
                            "model_request_count": 0,
                            "tool_call_count": 0,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return
            preparation = prepare_canonical_direct_review_source_verifier_run_v1(**values)
            after_prepare = preflight_canonical_direct_review_start_v1(receipt_ids=values)
            if (
                preparation.run_input != before.run_input
                or after_prepare.frozen_preflight_hash != before.frozen_preflight_hash
                or after_prepare.state != "READY_TO_START_OR_FOLLOW"
            ):
                raise RuntimeError("CANONICAL_DIRECT_REVIEW_START_PREFLIGHT_DRIFT")
            configured = RuntimeConnectionSettings.from_environment()
            runtime_settings = RuntimeConnectionSettings(
                address=configured.address,
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
            )
            handle = asyncio.run(
                _dispatch_prepared_run(
                    preparation,
                    settings=runtime_settings,
                )
            )
            if str(getattr(handle, "id", "")) != before.workflow_id:
                raise RuntimeError("CANONICAL_DIRECT_REVIEW_TEMPORAL_RECEIPT_DRIFT")
            after_dispatch = preflight_canonical_direct_review_start_v1(receipt_ids=values)
            if (
                after_dispatch.frozen_preflight_hash != before.frozen_preflight_hash
                or after_dispatch.team_run_id != before.team_run_id
                or after_dispatch.state not in {"READY_TO_START_OR_FOLLOW", "ALREADY_COMPLETED"}
            ):
                raise RuntimeError("CANONICAL_DIRECT_REVIEW_POST_DISPATCH_DRIFT")
        except (
            CanonicalDirectReviewDjangoPortError,
            CanonicalDirectReviewPreflightError,
            RuntimeConfigurationError,
            RuntimeError,
            ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            json.dumps(
                {
                    "schema_version": ("showra.growth.canonical-direct-review-dispatch-receipt.v1"),
                    "organization_id": preparation.run_input.organization_id,
                    "team_run_id": preparation.run_input.team_run_id,
                    "workflow_id": preparation.run_input.workflow_id,
                    "task_queue": runtime_settings.task_queue,
                    "prepared_run_created": preparation.created,
                    "frozen_preflight_hash": before.frozen_preflight_hash,
                    "account_application_artifact_ref": (
                        preparation.account_application_artifact_ref
                    ),
                    "account_application_artifact_hash": (
                        preparation.account_application_artifact_hash
                    ),
                    "temporal_command": "START_OR_FOLLOW",
                    "semantic_decisions_accepted_from_caller": False,
                    "model_executed_in_command": False,
                    "temporal_start_count": 1,
                    "model_request_count": 0,
                    "tool_call_count": 0,
                    "qualification_grant": False,
                    "page_authorization": "NONE",
                    "delivery_authorization": "NONE",
                    "provider_call_count": 0,
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = [
    "CANONICAL_DIRECT_REVIEW_RECEIPT_ID_KEYS_V1",
    "Command",
]
