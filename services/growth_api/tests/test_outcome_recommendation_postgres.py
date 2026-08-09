"""P5 end-to-end: real Provider event on a LIVE journey drives Handoff + draft.

Full chain: LIVE authorized delivery -> SENT journey -> signed LIVE channel
webhook REPLY -> typed Handoff with evidence and a HUMAN_FOLLOWUP suggestion ->
the outcome task drafts a STOP recommendation that updates the open Handoff.
The draft stays DRAFT: it never expands scope or applies itself.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from journeys.models import (
    AiRecommendation,
    AiRecommendationStatus,
    Handoff,
    HandoffStatus,
    JourneyStatus,
    ProspectJourney,
)
from providers.contracts import ProviderEventType, ProviderKind, canonical_sha256
from tests.test_campaign_delivery_authorization_postgres import (
    LIVE_PROVIDER_BINDING,
    _grant,
    _live_subject,
    _prepare_attempt,
    _submit_attempt,
)
from tests.test_live_journey_preparation_services import LIVE_CHANNEL_PROVIDER_ID
from tests.test_webhook_ingress import LIVE_WEBHOOK_TEST_SECRET, _post, _signed_request

pytestmark = pytest.mark.django_db

LIVE_CHANNEL_KEY_ID = "live-channel-test-v1"


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE delivery linearization is PostgreSQL-only")


def _live_channel_keys(subject) -> dict[str, dict[str, str]]:
    journey = subject["journey"]
    return {
        LIVE_CHANNEL_KEY_ID: {
            "organization_id": str(journey.organization_id),
            "execution_mode": "LIVE",
            "provider_kind": ProviderKind.CHANNEL.value,
            "provider_id": LIVE_CHANNEL_PROVIDER_ID,
            "provider_binding_version": LIVE_PROVIDER_BINDING,
            "secret": LIVE_WEBHOOK_TEST_SECRET,
        }
    }


def test_live_reply_event_creates_handoff_evidence_and_stop_draft() -> None:
    _require_postgresql()
    subject = _live_subject("live-reply-outcome")
    _grant(subject)
    prepared = _prepare_attempt(subject)
    submitted = _submit_attempt(subject, prepared.attempt_id)
    assert submitted.status == "DELIVERED"
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    assert journey.status == JourneyStatus.SENT
    attempt = subject["journey"].delivery_attempts.get(id=prepared.attempt_id)

    payload = {
        "event_id": f"live-reply-{uuid4().hex[:8]}",
        "provider_id": LIVE_CHANNEL_PROVIDER_ID,
        "delivery_id": attempt.provider_delivery_ref,
        "event_type": ProviderEventType.REPLY_RECEIVED.value,
        "occurred_at": timezone.now().isoformat(),
        "payload": {"message": "请提供打样报价与交期"},
        "payload_hash": canonical_sha256({"message": "请提供打样报价与交期"}),
    }
    raw_body, headers = _signed_request(
        payload,
        key_id=LIVE_CHANNEL_KEY_ID,
        secret=LIVE_WEBHOOK_TEST_SECRET,
    )

    # Django TestCase never commits, so on_commit callbacks (the outcome task
    # dispatch) are captured and flushed explicitly, as the real request
    # transaction would; CELERY_TASK_ALWAYS_EAGER runs the task inline once
    # the callbacks execute.
    with (
        override_settings(GROWTH_LIVE_WEBHOOK_SIGNING_KEYS=_live_channel_keys(subject)),
        TestCase.captureOnCommitCallbacks(execute=False) as callbacks,
    ):
        response = _post(APIClient(), "growth-webhook-channel-events", raw_body, headers)

    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["created"] is True
    assert body["stop_event"] is True
    assert body["handoff_id"] is not None

    # Step 3: the Handoff carries the immutable evidence snapshot and the
    # deterministic HUMAN_FOLLOWUP suggestion for the takeover desk, before
    # any recommendation task runs.
    handoff = Handoff.objects.get(id=body["handoff_id"])
    assert handoff.status == HandoffStatus.OPEN
    assert handoff.recommended_action == "HUMAN_FOLLOWUP"
    assert handoff.evidence["event_id"] == payload["event_id"]
    assert handoff.evidence["event_type"] == "REPLY_RECEIVED"
    # content_hash covers the full envelope (not just the payload), so a
    # payload change can never re-sign the same evidence snapshot; the raw
    # payload body is retained for the takeover desk.
    assert handoff.evidence["content_hash"].startswith("sha256:")
    assert handoff.evidence["payload"] == payload["payload"]
    assert handoff.evidence["provider_binding_version"] == LIVE_PROVIDER_BINDING

    # The webhook registered exactly one outcome-dispatch callback.
    assert len(callbacks) == 1
    # 本地 PostgreSQL 全量（config.settings）下 CELERY_TASK_ALWAYS_EAGER 默认
    # False，任务不会 inline 执行；测试显式打开 EAGER，与 config.test_settings
    # （CI）行为一致。
    for callback in callbacks:
        with override_settings(CELERY_TASK_ALWAYS_EAGER=True):
            callback()

    # Step 4: the trigger drafted a STOP recommendation and linked it onto the
    # open Handoff.
    recommendation = AiRecommendation.objects.get(
        journey=journey,
        status=AiRecommendationStatus.DRAFT,
    )
    assert recommendation.action == "STOP"
    assert "CUSTOMER_STOP_SIGNAL_RECEIVED" in recommendation.reason_codes
    assert recommendation.simulation is False
    handoff.refresh_from_db()
    assert handoff.recommended_action == "STOP"
    assert "CUSTOMER_STOP_SIGNAL_RECEIVED" in handoff.recommended_action_reason

    # The draft never applies itself: the Journey stopped at HANDOFF, and the
    # draft is neither accepted nor expanded in scope.
    journey.refresh_from_db()
    assert journey.status == JourneyStatus.HANDOFF
    assert recommendation.accepted_at is None
    assert recommendation.accepted_by_id is None
