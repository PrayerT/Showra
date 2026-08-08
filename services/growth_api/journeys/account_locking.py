"""Cross-Journey serialization for one account inside a database transaction.

Journey row locks are insufficient once the same normalized account may occur
in more than one Campaign.  PostgreSQL transaction advisory locks provide a
stable, account-scoped linearization point for suppression, follow-up, and
delivery claims without introducing a mutable account-control row.
"""

from __future__ import annotations

from hashlib import sha256
from uuid import UUID

from django.db import connection


def _signed_int32(raw: bytes) -> int:
    return int.from_bytes(raw, byteorder="big", signed=True)


def account_lock_keys(
    *,
    organization_id: UUID,
    execution_mode: str,
    simulation: bool,
    scenario_id: UUID | None,
    normalized_account_key: str,
) -> tuple[int, int]:
    """Return stable PostgreSQL advisory-lock keys for an account scope."""

    scope = "|".join(
        (
            str(organization_id),
            execution_mode,
            "simulation" if simulation else "live",
            str(scenario_id) if scenario_id is not None else "-",
            normalized_account_key,
        )
    ).encode("utf-8")
    digest = sha256(b"showra-growth-account-lock-v1|" + scope).digest()
    return _signed_int32(digest[:4]), _signed_int32(digest[4:8])


def acquire_account_transaction_lock(
    *,
    organization_id: UUID,
    execution_mode: str,
    simulation: bool,
    scenario_id: UUID | None,
    normalized_account_key: str,
) -> None:
    """Serialize account-wide safety decisions until the transaction ends.

    PostgreSQL owns the production concurrency contract.  SQLite is used only
    by single-process unit tests, where the surrounding aggregate row locks and
    transactions retain deterministic behavior.
    """

    if not connection.in_atomic_block:
        raise RuntimeError("account transaction lock requires an atomic transaction")
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_acquire_account_transaction_lock_v2(%s, %s, %s, %s, %s)",
            [
                organization_id,
                execution_mode,
                simulation,
                scenario_id,
                normalized_account_key,
            ],
        )
