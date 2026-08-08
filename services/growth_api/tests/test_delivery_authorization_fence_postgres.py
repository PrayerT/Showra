from __future__ import annotations

from copy import deepcopy

import pytest
from django.db import DatabaseError, connection, transaction

from journeys.models import DeliveryAttempt, DeliveryAttemptStatus
from providers.contracts import canonical_sha256
from tests.test_journey_delivery_services import _prepare, _single_ready, _submit

pytestmark = pytest.mark.django_db(transaction=True)


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("delivery authorization trigger is PostgreSQL-only")


def test_postgres_trigger_accepts_service_fence_then_makes_evidence_immutable() -> None:
    _require_postgresql()
    _graph, _provider, registry, journey, endpoint, message = _single_ready(
        "delivery-fence-postgres-immutable"
    )
    prepared = _prepare(registry, journey, endpoint, message)
    submitted = _submit(registry, journey, prepared.attempt_id)
    assert submitted.status == DeliveryAttemptStatus.DELIVERED
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.authorization_fence_version == 2
    assert canonical_sha256(attempt.authorization_fence_document) == attempt.authorization_fence

    tampered = deepcopy(attempt.authorization_fence_document)
    tampered["policy_bundle_version"] = "tampered"
    with pytest.raises(DatabaseError), transaction.atomic():
        DeliveryAttempt.objects.filter(id=attempt.id).update(
            authorization_fence_document=tampered,
            authorization_fence=canonical_sha256(tampered),
        )

    attempt.refresh_from_db()
    assert canonical_sha256(attempt.authorization_fence_document) == attempt.authorization_fence
    assert attempt.authorization_fence_document != tampered


def test_postgres_trigger_rejects_raw_submission_with_unbound_document() -> None:
    _require_postgresql()
    _graph, _provider, registry, journey, endpoint, message = _single_ready(
        "delivery-fence-postgres-unbound"
    )
    prepared = _prepare(registry, journey, endpoint, message)
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    invalid_document = {
        "schema_version": "showra.growth.delivery-authorization-fence.v2",
        "attempt_id": "00000000-0000-4000-8000-000000000000",
        "organization_id": str(attempt.organization_id),
        "execution_mode": attempt.execution_mode,
    }

    with pytest.raises(DatabaseError), transaction.atomic():
        DeliveryAttempt.objects.filter(id=attempt.id).update(
            status=DeliveryAttemptStatus.SUBMITTED,
            authorization_fence_version=2,
            authorization_fence_document=invalid_document,
            authorization_fence=canonical_sha256(invalid_document),
        )

    attempt.refresh_from_db()
    assert attempt.status == DeliveryAttemptStatus.PREPARED
    assert attempt.authorization_fence == ""
    assert attempt.authorization_fence_version == 0
    assert attempt.authorization_fence_document == {}


def test_postgres_mode_roles_receive_only_the_new_fence_column_updates() -> None:
    _require_postgresql()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger "
            "WHERE tgrelid = 'public.journeys_deliveryattempt'::regclass "
            "AND NOT tgisinternal"
        )
        trigger_names = {row[0] for row in cursor.fetchall()}
        assert "growth_delivery_authorization_fence_v2" in trigger_names
        for role in (
            "showra_growth_dry_run",
            "showra_growth_sandbox",
            "showra_growth_live",
        ):
            for column in (
                "authorization_fence_version",
                "authorization_fence_document",
            ):
                cursor.execute(
                    "SELECT has_column_privilege(%s, %s, %s, 'UPDATE')",
                    [role, "public.journeys_deliveryattempt", column],
                )
                assert cursor.fetchone() == (True,)
