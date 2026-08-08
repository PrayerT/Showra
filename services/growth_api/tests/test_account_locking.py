from __future__ import annotations

from uuid import uuid4

import pytest
from django.db import transaction

from journeys.account_locking import account_lock_keys, acquire_account_transaction_lock

pytestmark = pytest.mark.django_db(transaction=True)


def _scope(**overrides):
    values = {
        "organization_id": uuid4(),
        "execution_mode": "DRY_RUN",
        "simulation": True,
        "scenario_id": uuid4(),
        "normalized_account_key": "cn:example-buyer",
    }
    values.update(overrides)
    return values


def test_account_lock_keys_are_stable_and_scope_sensitive() -> None:
    scope = _scope()

    assert account_lock_keys(**scope) == account_lock_keys(**scope)
    assert account_lock_keys(**scope) != account_lock_keys(
        **{**scope, "normalized_account_key": "cn:another-buyer"}
    )
    assert account_lock_keys(**scope) != account_lock_keys(**{**scope, "execution_mode": "SANDBOX"})


def test_account_lock_requires_a_transaction_and_is_available_in_atomic_scope() -> None:
    scope = _scope()

    with pytest.raises(RuntimeError, match="requires an atomic transaction"):
        acquire_account_transaction_lock(**scope)
    with transaction.atomic():
        acquire_account_transaction_lock(**scope)
