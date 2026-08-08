"""Frozen provider Scenario and account batch for Slice 4 Program Campaigns."""

from __future__ import annotations

from typing import Any

from portfolio.contracts import canonical_sha256

from .contracts import ChannelEndpoint
from .contracts import canonical_sha256 as provider_sha256
from .simulation import SimulationAccountFixture, build_default_simulation_fixture

PROGRAM_PROVIDER_SCENARIO_REF_V1 = "sintera-slice4-e2e-v1"
PROGRAM_ACCOUNT_BATCH_REF_V1 = "account-batch-sintera-009-016-v1"


def build_program_account_fixtures() -> tuple[SimulationAccountFixture, ...]:
    """Build the typed account fixtures used by both the hash and Provider bundle."""
    source = build_default_simulation_fixture(scenario_id=PROGRAM_PROVIDER_SCENARIO_REF_V1)
    accounts: list[SimulationAccountFixture] = []
    for index, item in enumerate(source.accounts, start=9):
        suffix = f"{index:03d}"
        account_key = f"sim-account-{suffix}"
        source_ref = f"sim-source-{suffix}"
        source_document = item.source_document.model_copy(update={"source_ref": source_ref})
        source_evidence = item.account.source_refs[0].model_copy(
            update={
                "source_ref": source_ref,
                "source_uri": f"simulation://accounts/{account_key}",
                "content_hash": source_document.content_hash,
            }
        )
        account = item.account.model_copy(
            update={
                "result_ref": f"sim-result-{suffix}",
                "account_key": account_key,
                "website": f"https://{account_key}.example.invalid",
                "source_refs": (source_evidence,),
            }
        )
        endpoint_values = item.endpoint.model_dump(mode="python", exclude={"content_hash"})
        endpoint_values.update(
            {
                "endpoint_id": f"sim-endpoint-{suffix}",
                "account_key": account_key,
                "normalized_endpoint": f"procurement+{suffix}@example.invalid",
                "source_ref": source_ref,
            }
        )
        endpoint = ChannelEndpoint(
            **endpoint_values,
            content_hash=provider_sha256(endpoint_values),
        )
        accounts.append(
            SimulationAccountFixture(
                account=account,
                source_document=source_document,
                endpoint=endpoint,
                search_terms=item.search_terms,
                stable_labels=item.stable_labels,
            )
        )
    return tuple(accounts)


def program_account_batch_document() -> dict[str, Any]:
    """Return the canonical 009-016 account batch, with no network-backed data."""

    source = build_default_simulation_fixture(scenario_id=PROGRAM_PROVIDER_SCENARIO_REF_V1)
    accounts = build_program_account_fixtures()
    return {
        "schema_version": "showra.growth.sintera-account-batch.v1",
        "provider_scenario_ref": PROGRAM_PROVIDER_SCENARIO_REF_V1,
        "seed": source.seed,
        "accounts": [item.model_dump(mode="json") for item in accounts],
    }


PROGRAM_ACCOUNT_BATCH_HASH_V1 = (
    "sha256:2e468f7969d6ac157fb2d77ebdffb5cfba8f75e933c0c9bbfc00c83e9cbf24d5"
)


def assert_program_account_batch_frozen() -> None:
    if canonical_sha256(program_account_batch_document()) != PROGRAM_ACCOUNT_BATCH_HASH_V1:
        raise RuntimeError("Slice 4 Program account batch drifted without a version change")
