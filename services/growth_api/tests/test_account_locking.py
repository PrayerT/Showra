from __future__ import annotations

from uuid import uuid4

import pytest
from django.db import transaction

from journeys.account_locking import account_lock_keys, acquire_account_transaction_lock
from tests.test_journey_delivery_services import _single_ready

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
    # 0012 起 account lock 是 fail-closed：scope 必须精确解析到已存在的
    # Journey（LIVE Shadow fence），随机 uuid 不再合法，因此用真实
    # fixture Journey 的字段构造 scope。
    _graph, _provider, _registry, journey, _endpoint, _message = _single_ready(
        "account-lock-atomic"
    )
    scope = {
        "organization_id": journey.organization_id,
        "execution_mode": journey.execution_mode,
        "simulation": journey.simulation,
        "scenario_id": journey.scenario_id,
        "normalized_account_key": journey.normalized_account_key,
    }

    with pytest.raises(RuntimeError, match="requires an atomic transaction"):
        acquire_account_transaction_lock(**scope)
    with transaction.atomic():
        acquire_account_transaction_lock(**scope)
