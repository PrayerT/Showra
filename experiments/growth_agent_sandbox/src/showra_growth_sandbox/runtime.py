"""Worker construction kept separate from workflow and domain contracts."""

from pydantic_ai import models
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from temporalio.client import Client
from temporalio.worker import Worker

from .agents import TEAM_AGENTS
from .journal import SandboxJournal
from .supervisor import CompanyGrowthSupervisorWorkflow
from .workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


def pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _assert_local_only_agents() -> None:
    if models.ALLOW_MODEL_REQUESTS:
        raise RuntimeError("sandbox worker requires ALLOW_MODEL_REQUESTS=False")

    unsafe_agents = [
        agent.name
        for agent in TEAM_AGENTS
        if not isinstance(agent.model, (TestModel, FunctionModel))
    ]
    if unsafe_agents:
        raise RuntimeError(
            "sandbox worker only accepts TestModel/FunctionModel agents: "
            + ", ".join(str(name) for name in unsafe_agents)
        )


def build_worker(client: Client, journal: SandboxJournal) -> Worker:
    _assert_local_only_agents()
    return Worker(
        client,
        task_queue=TEAM_TASK_QUEUE,
        # Force history replay so a replacement Worker can immediately take over in tests.
        max_cached_workflows=0,
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamWorkflow],
        activities=[
            journal.persist_agent_artifact,
            journal.record_team_event,
            journal.list_contacted_accounts,
            journal.simulate_delivery,
        ],
    )
