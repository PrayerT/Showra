"""Explicit one-binding retirement for the supervisor-less search-only lane."""

from __future__ import annotations

import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from organizations.models import Organization
from team_runtime.legacy_live_shadow_retirement import (
    LegacyLiveShadowRetirementError,
    retire_supervisorless_legacy_live_shadow_binding,
)


class Command(BaseCommand):
    help = (
        "Retire one explicitly confirmed legacy LIVE_SHADOW search-only binding "
        "after deterministic zero-in-flight checks"
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument("--operator-email", required=True)
        parser.add_argument("--binding-id", required=True)
        parser.add_argument(
            "--confirm-binding-id",
            required=True,
            help="must exactly repeat --binding-id",
        )
        parser.add_argument(
            "--confirm-supervisor-never-started",
            action="store_true",
            help="explicitly acknowledge that this is a local retirement, not a Temporal STOP",
        )
        parser.add_argument("--request-id", default="legacy-live-shadow-retirement")

    def handle(self, *args, **options):
        if not options["confirm_supervisor_never_started"]:
            raise CommandError(
                "LEGACY_LIVE_SHADOW_RETIREMENT_CONFIRMATION_REQUIRED: pass "
                "--confirm-supervisor-never-started after reviewing the exact binding"
            )
        organization = Organization.objects.filter(slug=options["organization_slug"]).first()
        if organization is None:
            raise CommandError("LEGACY_LIVE_SHADOW_RETIREMENT_ORGANIZATION_NOT_FOUND")
        actor = get_user_model().objects.filter(email=options["operator_email"]).first()
        if actor is None:
            raise CommandError("LEGACY_LIVE_SHADOW_RETIREMENT_OPERATOR_NOT_FOUND")
        try:
            result = retire_supervisorless_legacy_live_shadow_binding(
                organization=organization,
                binding_id=options["binding_id"],
                confirmed_binding_id=options["confirm_binding_id"],
                actor=actor,
                request_id=options["request_id"],
            )
        except LegacyLiveShadowRetirementError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                {
                    "binding_id": str(result.binding_id),
                    "created": result.created,
                    "external_side_effect_count": result.external_side_effect_count,
                    "failed_search_run_ids": [str(value) for value in result.failed_search_run_ids],
                    "organization_id": str(result.organization_id),
                    "team_id": str(result.team_id),
                    "temporal_signal_count": result.temporal_signal_count,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
