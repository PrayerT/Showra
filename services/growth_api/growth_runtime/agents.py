"""Allowlisted local agent used only to prove the formal runtime path."""

from datetime import timedelta

from pydantic_ai import Agent
from pydantic_ai.durable_exec.temporal import TemporalDurability
from pydantic_ai.models.test import TestModel
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from .contracts import RuntimeProbeArtifactV1
from .names import RUNTIME_PROBE_AGENT_V1

RUNTIME_PROBE_ACTIVITY_CONFIG: ActivityConfig = {
    "schedule_to_close_timeout": timedelta(seconds=30),
    "start_to_close_timeout": timedelta(seconds=10),
    "heartbeat_timeout": timedelta(seconds=5),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(milliseconds=100),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=1),
        maximum_attempts=2,
    ),
}


def _runtime_probe_durability() -> TemporalDurability:
    return TemporalDurability(
        name=RUNTIME_PROBE_AGENT_V1,
        activity_config=RUNTIME_PROBE_ACTIVITY_CONFIG,
    )


runtime_probe_agent = Agent(
    TestModel(
        model_name="showra-growth-runtime-probe-test-model-v1",
        custom_output_args={
            "schema_version": "showra.growth.runtime-probe-artifact.v1",
            "artifact_type": "RUNTIME_PROBE",
            "producer_agent": RUNTIME_PROBE_AGENT_V1,
            "status": "READY",
            "checks": [
                "TEST_MODEL_ONLY",
                "TEMPORAL_DURABILITY_ACTIVE",
                "NO_BUSINESS_PROVIDERS",
                "NO_CUSTOMER_SIDE_EFFECTS",
            ],
            "business_provider_call_count": 0,
            "external_side_effect_count": 0,
        },
    ),
    output_type=RuntimeProbeArtifactV1,
    name=RUNTIME_PROBE_AGENT_V1,
    instructions=(
        "Return only the fixed RuntimeProbeArtifact contract. Do not research markets, "
        "access providers, contact customers, or create any business object."
    ),
    retries=0,
    capabilities=[_runtime_probe_durability()],
)

RUNTIME_PROBE_AGENTS = (runtime_probe_agent,)
