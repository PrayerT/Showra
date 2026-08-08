"""Run three fully local scenarios against Temporal's time-skipping server."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path

from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import WorkflowEnvironment

from .contracts import EventType, TeamEvent, TeamStatus
from .fixtures import sintera_supervisor_input, sintera_team_input
from .journal import SandboxJournal
from .runtime import build_worker, pydantic_ai_plugin
from .supervisor import CompanyGrowthSupervisorWorkflow
from .workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


async def _wait_for_status(handle, expected: TeamStatus) -> None:
    for _ in range(300):
        snapshot = await handle.query(CompanyGrowthTeamWorkflow.snapshot)
        if snapshot.status == expected:
            return
        await asyncio.sleep(0.01)
    raise TimeoutError(f"workflow did not reach {expected.value}")


async def run_demo(journal_path: Path) -> dict[str, object]:
    journal = SandboxJournal(journal_path)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_worker(environment.client, journal),
    ):
        followup_result = await environment.client.execute_workflow(
            CompanyGrowthTeamWorkflow.run,
            sintera_team_input(
                scenario_id="sintera-followup-v1",
                duplicate_initial_delivery_attempt=True,
                fail_initial_delivery_after_commit_once=True,
            ),
            id="growth-team:org-sintera-sandbox:followup-v1",
            task_queue=TEAM_TASK_QUEUE,
        )

        inquiry_handle = await environment.client.start_workflow(
            CompanyGrowthTeamWorkflow.run,
            sintera_team_input(scenario_id="sintera-inquiry-v1"),
            id="growth-team:org-sintera-sandbox:inquiry-v1",
            task_queue=TEAM_TASK_QUEUE,
        )
        await _wait_for_status(inquiry_handle, TeamStatus.WAITING_FOR_ENGAGEMENT)
        inquiry = TeamEvent(
            event_id="evt-inquiry-001",
            organization_id="org-sintera-sandbox",
            scenario_id="sintera-inquiry-v1",
            event_type=EventType.INQUIRY_SUBMITTED,
            account_id="acct-jiangsu-tool-001",
        )
        await inquiry_handle.signal(CompanyGrowthTeamWorkflow.submit_event, inquiry)
        await inquiry_handle.signal(CompanyGrowthTeamWorkflow.submit_event, inquiry)
        inquiry_result = await inquiry_handle.result()

        supervisor_result = await environment.client.execute_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            sintera_supervisor_input(),
            id="supervisor:org-sintera-supervisor-sandbox:sintera-company-team",
            task_queue=TEAM_TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )

    return {
        "followup_scenario": followup_result.model_dump(mode="json"),
        "inquiry_scenario": inquiry_result.model_dump(mode="json"),
        "supervisor_scenario": supervisor_result.model_dump(mode="json"),
        "journal": journal.export_summary(),
        "safety": {
            "real_model_requests_allowed": False,
            "live_provider_registered": False,
            "external_customer_side_effects": 0,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--journal",
        type=Path,
        help="Optional SQLite path. A temporary journal is used by default.",
    )
    args = parser.parse_args()

    if args.journal:
        result = asyncio.run(run_demo(args.journal))
    else:
        with tempfile.TemporaryDirectory(prefix="showra-growth-agent-sandbox-") as temp_dir:
            result = asyncio.run(run_demo(Path(temp_dir) / "sandbox.sqlite3"))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
