from __future__ import annotations

from uuid import uuid4

import pytest

from growth_runtime.live_shadow_postgres_port import _assert_exact_attempt_partition
from market_research.services import MarketResearchConflict


def test_attempt_partition_accepts_successes_and_terminal_settlements() -> None:
    succeeded = uuid4()
    failed = uuid4()

    _assert_exact_attempt_partition(
        expected_refs={succeeded, failed},
        settled_refs=(failed,),
        successful_refs=(succeeded,),
        error_code="ATTEMPT_PARTITION_MISMATCH",
    )


@pytest.mark.parametrize("case", ["missing", "overlap", "duplicate"])
def test_attempt_partition_rejects_non_exact_terminal_ledger(case: str) -> None:
    succeeded = uuid4()
    failed = uuid4()
    settled_refs = (failed,)
    successful_refs = (succeeded,)
    if case == "missing":
        successful_refs = ()
    elif case == "overlap":
        settled_refs = (failed, succeeded)
    else:
        successful_refs = (succeeded, succeeded)

    with pytest.raises(MarketResearchConflict, match="ATTEMPT_PARTITION_MISMATCH"):
        _assert_exact_attempt_partition(
            expected_refs={succeeded, failed},
            settled_refs=settled_refs,
            successful_refs=successful_refs,
            error_code="ATTEMPT_PARTITION_MISMATCH",
        )
