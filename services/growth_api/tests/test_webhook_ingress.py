from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from journeys.engagement_services import schedule_initial_followup
from journeys.models import (
    AutomationStopLatch,
    DeliveryAttempt,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    ProspectJourney,
    SuppressionEntry,
)
from providers.contracts import (
    CHANNEL_WEBHOOK_SCHEMA_VERSION_V1,
    CHANNEL_WEBHOOK_SCHEMA_VERSION_V2,
    ProviderEventType,
    ProviderKind,
    canonical_sha256,
)
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
)
from team_runtime.models import RuntimeInboxMessage
from teams.models import ExecutionMode
from tests.test_journey_delivery_services import _prepare, _single_ready, _submit
from tests.test_live_journey_preparation_services import LIVE_PAGE_PROVIDER_ID
from webhooks.services import (
    WEBHOOK_KEY_ID_HEADER,
    WEBHOOK_SIGNATURE_HEADER,
    WEBHOOK_TIMESTAMP_HEADER,
)

pytestmark = pytest.mark.django_db

SHOWRA_KEY_ID = "dry-run-showra-test-v1"
CHANNEL_KEY_ID = "dry-run-channel-test-v1"

# 测试专用签名 secret（>=32 字节）：只用于 override_settings 注入的模拟 key
# map 与请求签名，不保护任何真实数据。真实 webhook secret 是部署绑定
# （GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS / GROWTH_LIVE_WEBHOOK_SIGNING_KEYS），
# 只从 gitignore 的 .env 读取，settings 不提供仓库默认值。
DRY_RUN_WEBHOOK_TEST_SECRET = "showra-growth-dry-run-webhook-test-secret-v1"
LIVE_WEBHOOK_TEST_SECRET = "showra-growth-live-webhook-test-secret-v1"


def _subject(slug: str):
    graph, provider, registry, journey, endpoint, message = _single_ready(slug)
    mandate = journey.mandate
    mandate.max_followups = 1
    mandate.save(update_fields=["max_followups", "updated_at"])
    prepared = _prepare(
        registry,
        journey,
        endpoint,
        message,
        key=f"{slug}-delivery",
    )
    _submit(registry, journey, prepared.attempt_id)
    journey.refresh_from_db()
    schedule = schedule_initial_followup(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        due_at=timezone.now() + timedelta(hours=72),
        policy_version="followup-policy-v1",
    )
    return {
        "graph": graph,
        "provider": provider,
        "journey": journey,
        "page": journey.personalized_page_version,
        "attempt": DeliveryAttempt.objects.get(id=prepared.attempt_id),
        "schedule": FollowupSchedule.objects.get(id=schedule.schedule_id),
    }


def _signing_keys(subject) -> dict[str, dict[str, str]]:
    base = {
        "organization_id": str(subject["journey"].organization_id),
        "execution_mode": "DRY_RUN",
        "scenario_id": str(subject["journey"].scenario_id),
        "secret": DRY_RUN_WEBHOOK_TEST_SECRET,
    }
    return {
        SHOWRA_KEY_ID: {
            **base,
            "provider_kind": ProviderKind.SHOWRA_PAGE.value,
            "provider_id": SIMULATION_PAGE_PROVIDER_ID,
            "provider_binding_version": subject["page"].provider_binding_version,
        },
        CHANNEL_KEY_ID: {
            **base,
            "provider_kind": ProviderKind.CHANNEL.value,
            "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
            "provider_binding_version": subject["attempt"].provider_binding_version,
        },
    }


def _showra_payload(subject, *, event_id: str, event_type: ProviderEventType, payload=None):
    event_payload = payload or {"fixture": event_type.value}
    return {
        "event_id": event_id,
        "provider_id": SIMULATION_PAGE_PROVIDER_ID,
        "page_version_id": subject["page"].provider_page_version_ref,
        "event_type": event_type.value,
        "occurred_at": (subject["journey"].scenario.clock_origin + timedelta(hours=1)).isoformat(),
        "payload": event_payload,
        "payload_hash": canonical_sha256(event_payload),
    }


def _channel_payload(subject, *, event_id: str, event_type: ProviderEventType, payload=None):
    event_payload = payload or {"fixture": event_type.value}
    return {
        "event_id": event_id,
        "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
        "delivery_id": subject["attempt"].provider_delivery_ref,
        "event_type": event_type.value,
        "occurred_at": (subject["journey"].scenario.clock_origin + timedelta(hours=1)).isoformat(),
        "payload": event_payload,
        "payload_hash": canonical_sha256(event_payload),
    }


def _signed_request(
    payload, *, key_id: str, timestamp: int | None = None, secret: str | None = None
):
    raw_body = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    signed_at = timestamp if timestamp is not None else int(timezone.now().timestamp())
    signing_secret = secret or DRY_RUN_WEBHOOK_TEST_SECRET
    signature = hmac.new(
        signing_secret.encode(),
        str(signed_at).encode() + b"." + key_id.encode() + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    headers = {
        f"HTTP_{WEBHOOK_KEY_ID_HEADER.upper().replace('-', '_')}": key_id,
        f"HTTP_{WEBHOOK_TIMESTAMP_HEADER.upper().replace('-', '_')}": str(signed_at),
        f"HTTP_{WEBHOOK_SIGNATURE_HEADER.upper().replace('-', '_')}": f"sha256={signature}",
    }
    return raw_body, headers


def _post(client: APIClient, route: str, raw_body: bytes, headers: dict[str, str]):
    return client.generic(
        "POST",
        reverse(route),
        data=raw_body,
        content_type="application/json",
        **headers,
    )


def test_showra_event_is_hmac_authenticated_persisted_and_replayed_once() -> None:
    subject = _subject("webhook-showra-normal")
    payload = _showra_payload(
        subject,
        event_id="showra-page-opened-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    raw_body, headers = _signed_request(payload, key_id=SHOWRA_KEY_ID)
    client = APIClient()

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=_signing_keys(subject)):
        first = _post(client, "growth-webhook-showra-events", raw_body, headers)
        replay = _post(client, "growth-webhook-showra-events", raw_body, headers)

    assert first.status_code == 200, first.json()
    assert replay.status_code == 200, replay.json()
    assert first.json()["created"] is True
    assert first.json()["replayed"] is False
    assert first.json()["stop_event"] is False
    assert replay.json()["created"] is False
    assert replay.json()["replayed"] is True
    assert first.json()["engagement_event_id"] == replay.json()["engagement_event_id"]
    inbox = RuntimeInboxMessage.objects.get(
        organization_id=subject["journey"].organization_id,
        source_message_id=payload["event_id"],
    )
    assert inbox.execution_mode == subject["journey"].execution_mode
    assert inbox.scenario_id == subject["journey"].scenario_id
    assert inbox.runtime_binding_id == subject["journey"].runtime_binding_id
    assert inbox.target_generation == subject["journey"].binding_generation
    assert EngagementEvent.objects.filter(journey=subject["journey"]).count() == 1
    assert not AutomationStopLatch.objects.filter(journey=subject["journey"]).exists()
    assert not SuppressionEntry.objects.filter(
        normalized_account_key=subject["journey"].normalized_account_key
    ).exists()
    assert not Handoff.objects.filter(journey=subject["journey"]).exists()
    subject["journey"].refresh_from_db()
    assert subject["journey"].status == "SENT"
    assert (
        AuditEvent.objects.filter(
            organization_id=subject["journey"].organization_id,
            action="webhook.event_ingested",
            after__provider_event_id=payload["event_id"],
        ).count()
        == 1
    )
    assert subject["provider"].external_side_effect_count == 0


@pytest.mark.parametrize(
    ("kind", "event_type", "expected_handoff", "expected_suppression"),
    [
        ("SHOWRA", ProviderEventType.INQUIRY_SUBMITTED, "INQUIRY", False),
        ("SHOWRA", ProviderEventType.SAMPLE_REQUESTED, "SAMPLE_REQUEST", False),
        ("CHANNEL", ProviderEventType.REPLY_RECEIVED, "REPLY", False),
        ("CHANNEL", ProviderEventType.REJECTION_RECEIVED, None, True),
        ("CHANNEL", ProviderEventType.UNSUBSCRIBE_RECEIVED, None, True),
        ("CHANNEL", ProviderEventType.COMPLAINT_RECEIVED, None, True),
    ],
)
def test_stop_events_synchronously_latch_cancel_and_handoff_or_suppress_once(
    kind: str,
    event_type: ProviderEventType,
    expected_handoff: str | None,
    expected_suppression: bool,
) -> None:
    suffix = event_type.value.lower().replace("_", "-")
    subject = _subject(f"webhook-stop-{suffix}")
    event_id = f"webhook-stop-{suffix}-1"
    if kind == "SHOWRA":
        payload = _showra_payload(
            subject,
            event_id=event_id,
            event_type=event_type,
        )
        key_id = SHOWRA_KEY_ID
        route = "growth-webhook-showra-events"
    else:
        payload = _channel_payload(
            subject,
            event_id=event_id,
            event_type=event_type,
        )
        key_id = CHANNEL_KEY_ID
        route = "growth-webhook-channel-events"
    raw_body, headers = _signed_request(payload, key_id=key_id)
    client = APIClient()

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=_signing_keys(subject)):
        first = _post(client, route, raw_body, headers)
        replay = _post(client, route, raw_body, headers)

    assert first.status_code == 200, first.json()
    assert replay.status_code == 200, replay.json()
    assert first.json()["created"] is True
    assert first.json()["stop_event"] is True
    assert replay.json()["replayed"] is True
    assert AutomationStopLatch.objects.filter(journey=subject["journey"]).count() == 1
    subject["schedule"].refresh_from_db()
    assert subject["schedule"].status == FollowupStatus.CANCELLED
    assert EngagementEvent.objects.filter(journey=subject["journey"]).count() == 1
    assert (
        RuntimeInboxMessage.objects.filter(
            organization_id=subject["journey"].organization_id,
            source_message_id=event_id,
        ).count()
        == 1
    )
    if expected_handoff is not None:
        assert Handoff.objects.get(journey=subject["journey"]).handoff_type == expected_handoff
    else:
        assert not Handoff.objects.filter(journey=subject["journey"]).exists()
    assert SuppressionEntry.objects.filter(
        organization_id=subject["journey"].organization_id,
        normalized_account_key=subject["journey"].normalized_account_key,
    ).count() == int(expected_suppression)
    assert (
        AuditEvent.objects.filter(
            organization_id=subject["journey"].organization_id,
            action="webhook.event_ingested",
            after__provider_event_id=event_id,
        ).count()
        == 1
    )
    assert subject["provider"].external_side_effect_count == 0


def test_signed_channel_v2_hard_bounce_is_reachable_idempotent_and_fails_safe() -> None:
    subject = _subject("webhook-channel-hard-bounce-v2")
    payload = _channel_payload(
        subject,
        event_id="channel-hard-bounce-v2-1",
        event_type=ProviderEventType.DELIVERY_BOUNCED,
        payload={"bounce_class": "HARD", "smtp_status": "5.1.1"},
    )
    raw_body, headers = _signed_request(payload, key_id=CHANNEL_KEY_ID)
    unknown_payload = {
        **payload,
        "event_id": "channel-unknown-event-type-1",
        "event_type": "DELIVERY_DELAYED",
    }
    unknown_body, unknown_headers = _signed_request(unknown_payload, key_id=CHANNEL_KEY_ID)
    client = APIClient()

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=_signing_keys(subject)):
        first = _post(client, "growth-webhook-channel-events", raw_body, headers)
        replay = _post(client, "growth-webhook-channel-events", raw_body, headers)
        unknown = _post(
            client,
            "growth-webhook-channel-events",
            unknown_body,
            unknown_headers,
        )

    assert first.status_code == 200, first.json()
    assert replay.status_code == 200, replay.json()
    assert unknown.status_code == 400
    assert unknown.json()["code"] == "webhook_payload_invalid"
    assert first.json()["created"] is True
    assert first.json()["stop_event"] is False
    assert first.json()["followup_cancelled"] is True
    assert replay.json()["replayed"] is True
    event = EngagementEvent.objects.get(id=first.json()["engagement_event_id"])
    inbox = RuntimeInboxMessage.objects.get(
        organization_id=subject["journey"].organization_id,
        source_message_id=payload["event_id"],
    )
    subject["journey"].refresh_from_db()
    subject["schedule"].refresh_from_db()
    assert event.event_type == EngagementEventType.DELIVERY_BOUNCED
    assert event.payload_schema_version == CHANNEL_WEBHOOK_SCHEMA_VERSION_V2
    assert inbox.schema_version == CHANNEL_WEBHOOK_SCHEMA_VERSION_V2
    assert subject["journey"].status == "DELIVERY_FAILED"
    assert subject["schedule"].status == FollowupStatus.CANCELLED
    assert subject["schedule"].stop_reason == "DELIVERY_BOUNCED"
    assert not RuntimeInboxMessage.objects.filter(
        organization_id=subject["journey"].organization_id,
        source_message_id=unknown_payload["event_id"],
    ).exists()
    assert not AutomationStopLatch.objects.filter(journey=subject["journey"]).exists()
    assert not SuppressionEntry.objects.filter(
        normalized_account_key=subject["journey"].normalized_account_key
    ).exists()
    assert subject["provider"].external_side_effect_count == 0


def test_signature_time_window_and_body_contract_fail_closed_with_audit() -> None:
    subject = _subject("webhook-auth-failure")
    payload = _showra_payload(
        subject,
        event_id="showra-auth-failure-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    client = APIClient()
    raw_body, valid_headers = _signed_request(payload, key_id=SHOWRA_KEY_ID)
    invalid_headers = {
        **valid_headers,
        f"HTTP_{WEBHOOK_SIGNATURE_HEADER.upper().replace('-', '_')}": "sha256=" + ("0" * 64),
    }
    stale_body, stale_headers = _signed_request(
        payload,
        key_id=SHOWRA_KEY_ID,
        timestamp=int((timezone.now() - timedelta(minutes=10)).timestamp()),
    )
    scoped_payload = {**payload, "organization_id": str(subject["journey"].organization_id)}
    scoped_body, scoped_headers = _signed_request(scoped_payload, key_id=SHOWRA_KEY_ID)
    wrong_scope_keys = _signing_keys(subject)
    wrong_scope_keys[SHOWRA_KEY_ID] = {
        **wrong_scope_keys[SHOWRA_KEY_ID],
        "scenario_id": str(uuid4()),
    }

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=_signing_keys(subject)):
        missing = _post(client, "growth-webhook-showra-events", raw_body, {})
        invalid = _post(client, "growth-webhook-showra-events", raw_body, invalid_headers)
        stale = _post(client, "growth-webhook-showra-events", stale_body, stale_headers)
        body_scope = _post(
            client,
            "growth-webhook-showra-events",
            scoped_body,
            scoped_headers,
        )
    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=wrong_scope_keys):
        wrong_scope = _post(
            client,
            "growth-webhook-showra-events",
            raw_body,
            valid_headers,
        )

    assert missing.status_code == 401
    assert missing.json()["code"] == "webhook_authentication_required"
    assert invalid.status_code == 401
    assert invalid.json()["code"] == "webhook_signature_invalid"
    assert stale.status_code == 401
    assert stale.json()["code"] == "webhook_timestamp_outside_window"
    assert body_scope.status_code == 400
    assert body_scope.json()["code"] == "webhook_payload_invalid"
    assert wrong_scope.status_code == 404
    assert wrong_scope.json()["code"] == "webhook_subject_not_found"
    assert not RuntimeInboxMessage.objects.filter(
        organization_id=subject["journey"].organization_id
    ).exists()
    assert not EngagementEvent.objects.filter(journey=subject["journey"]).exists()
    assert (
        AuditEvent.objects.filter(
            organization_id=subject["journey"].organization_id,
            action="webhook.event_rejected",
        ).count()
        == 4
    )


def test_signed_provider_mismatch_payload_hash_and_event_id_conflict_are_audited() -> None:
    subject = _subject("webhook-content-conflict")
    client = APIClient()
    payload = _channel_payload(
        subject,
        event_id="channel-content-conflict-1",
        event_type=ProviderEventType.DELIVERY_CONFIRMED,
    )
    raw_body, headers = _signed_request(payload, key_id=CHANNEL_KEY_ID)
    provider_mismatch = {**payload, "provider_id": SIMULATION_PAGE_PROVIDER_ID}
    mismatch_body, mismatch_headers = _signed_request(
        provider_mismatch,
        key_id=CHANNEL_KEY_ID,
    )
    bad_hash = {
        **payload,
        "event_id": "channel-bad-payload-hash",
        "payload_hash": "sha256:" + ("0" * 64),
    }
    bad_hash_body, bad_hash_headers = _signed_request(bad_hash, key_id=CHANNEL_KEY_ID)

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=_signing_keys(subject)):
        first = _post(client, "growth-webhook-channel-events", raw_body, headers)
        mismatch = _post(
            client,
            "growth-webhook-channel-events",
            mismatch_body,
            mismatch_headers,
        )
        invalid_hash = _post(
            client,
            "growth-webhook-channel-events",
            bad_hash_body,
            bad_hash_headers,
        )
        conflict_payload = {
            **payload,
            "payload": {"fixture": "DIFFERENT"},
            "payload_hash": canonical_sha256({"fixture": "DIFFERENT"}),
        }
        conflict_body, conflict_headers = _signed_request(
            conflict_payload,
            key_id=CHANNEL_KEY_ID,
        )
        conflict = _post(
            client,
            "growth-webhook-channel-events",
            conflict_body,
            conflict_headers,
        )

    assert first.status_code == 200, first.json()
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "webhook_provider_mismatch"
    assert invalid_hash.status_code == 409
    assert invalid_hash.json()["code"] == "webhook_payload_hash_mismatch"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "webhook_event_id_reused"
    assert EngagementEvent.objects.filter(journey=subject["journey"]).count() == 1
    inbox = RuntimeInboxMessage.objects.get(organization_id=subject["journey"].organization_id)
    assert inbox.schema_version == CHANNEL_WEBHOOK_SCHEMA_VERSION_V1
    assert (
        AuditEvent.objects.filter(
            organization_id=subject["journey"].organization_id,
            action="webhook.event_rejected",
        ).count()
        == 3
    )


def _live_showra_subject(slug: str):
    """DELIVERY_READY LIVE Journey with its live page binding."""
    from tests.test_campaign_delivery_authorization_postgres import _live_subject

    subject = _live_subject(slug)
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    subject["journey"] = journey
    subject["page_version"] = journey.personalized_page_version
    assert subject["page_version"] is not None
    return subject


LIVE_SHOWRA_KEY_ID = "live-showra-test-v1"


def _live_showra_keys(subject, *, provider_id: str | None = None, scenario_id=None) -> dict:
    journey = subject["journey"]
    raw = {
        "organization_id": str(journey.organization_id),
        "execution_mode": "LIVE",
        "provider_kind": ProviderKind.SHOWRA_PAGE.value,
        "provider_id": provider_id or LIVE_PAGE_PROVIDER_ID,
        "provider_binding_version": subject["page_version"].provider_binding_version,
        "secret": LIVE_WEBHOOK_TEST_SECRET,
    }
    if scenario_id is not None:
        raw["scenario_id"] = str(scenario_id)
    return {LIVE_SHOWRA_KEY_ID: raw}


def _live_showra_payload(subject, *, event_id: str, event_type: ProviderEventType):
    return {
        "event_id": event_id,
        "provider_id": LIVE_PAGE_PROVIDER_ID,
        "page_version_id": subject["page_version"].provider_page_version_ref,
        "event_type": event_type.value,
        "occurred_at": timezone.now().isoformat(),
        "payload": {"fixture": event_type.value},
        "payload_hash": canonical_sha256({"fixture": event_type.value}),
    }


def test_live_signing_context_is_admitted_and_persists_live_events() -> None:
    subject = _live_showra_subject("webhook-live-admitted")
    payload = _live_showra_payload(
        subject,
        event_id="showra-live-admitted-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    raw_body, headers = _signed_request(
        payload,
        key_id=LIVE_SHOWRA_KEY_ID,
        secret=LIVE_WEBHOOK_TEST_SECRET,
    )

    with override_settings(GROWTH_LIVE_WEBHOOK_SIGNING_KEYS=_live_showra_keys(subject)):
        response = _post(APIClient(), "growth-webhook-showra-events", raw_body, headers)

    assert response.status_code == 200
    assert response.json()["created"] is True
    journey = subject["journey"]
    assert RuntimeInboxMessage.objects.filter(
        organization_id=journey.organization_id, source_message_id="showra-live-admitted-1"
    ).exists()
    event = EngagementEvent.objects.get(journey=journey, provider_event_id="showra-live-admitted-1")
    assert event.simulation is False
    assert event.scenario_id is None
    assert event.execution_mode == ExecutionMode.LIVE
    # Replay is idempotent and never repeats the side effect.
    with override_settings(GROWTH_LIVE_WEBHOOK_SIGNING_KEYS=_live_showra_keys(subject)):
        replay = _post(APIClient(), "growth-webhook-showra-events", raw_body, headers)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert (
        EngagementEvent.objects.filter(
            journey=journey, provider_event_id="showra-live-admitted-1"
        ).count()
        == 1
    )


def test_live_key_with_scenario_fails_closed() -> None:
    subject = _live_showra_subject("webhook-live-scenario-fail")
    payload = _live_showra_payload(
        subject,
        event_id="showra-live-scenario-fail-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    raw_body, headers = _signed_request(
        payload,
        key_id=LIVE_SHOWRA_KEY_ID,
        secret=LIVE_WEBHOOK_TEST_SECRET,
    )
    keys = _live_showra_keys(subject, scenario_id=subject["journey"].id)

    with override_settings(GROWTH_LIVE_WEBHOOK_SIGNING_KEYS=keys):
        response = _post(APIClient(), "growth-webhook-showra-events", raw_body, headers)

    assert response.status_code == 503
    assert response.json()["code"] == "webhook_key_configuration_invalid"
    assert not EngagementEvent.objects.filter(journey=subject["journey"]).exists()


def test_live_ingress_without_configured_keys_fails_closed() -> None:
    subject = _live_showra_subject("webhook-live-unconfigured")
    payload = _live_showra_payload(
        subject,
        event_id="showra-live-unconfigured-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    raw_body, headers = _signed_request(
        payload,
        key_id=LIVE_SHOWRA_KEY_ID,
        secret=LIVE_WEBHOOK_TEST_SECRET,
    )

    with override_settings(GROWTH_LIVE_WEBHOOK_SIGNING_KEYS={}):
        response = _post(APIClient(), "growth-webhook-showra-events", raw_body, headers)

    assert response.status_code == 401
    assert response.json()["code"] == "webhook_key_unknown"
    assert not EngagementEvent.objects.filter(journey=subject["journey"]).exists()


def test_sandbox_signing_context_is_not_admitted() -> None:
    subject = _subject("webhook-sandbox-not-admitted")
    payload = _showra_payload(
        subject,
        event_id="showra-sandbox-not-admitted-1",
        event_type=ProviderEventType.PAGE_OPENED,
    )
    raw_body, headers = _signed_request(payload, key_id=SHOWRA_KEY_ID)
    keys = _signing_keys(subject)
    keys[SHOWRA_KEY_ID] = {**keys[SHOWRA_KEY_ID], "execution_mode": "SANDBOX"}

    with override_settings(GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS=keys):
        response = _post(APIClient(), "growth-webhook-showra-events", raw_body, headers)

    assert response.status_code == 503
    assert response.json()["code"] == "webhook_mode_not_admitted"
    assert not RuntimeInboxMessage.objects.filter(
        organization_id=subject["journey"].organization_id
    ).exists()
    assert not EngagementEvent.objects.filter(journey=subject["journey"]).exists()
    assert subject["provider"].external_side_effect_count == 0
