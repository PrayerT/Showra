"""Fail-closed registry for the Slice 1 runtime profile."""

from dataclasses import dataclass
from typing import Literal

from .names import RUNTIME_PROBE_AGENT_V1


@dataclass(frozen=True, slots=True)
class RuntimeProbeProfile:
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["RUNTIME_PROBE"] = "RUNTIME_PROBE"
    agent_names: tuple[str, ...] = (RUNTIME_PROBE_AGENT_V1,)
    provider_names: tuple[str, ...] = ()
    scenario_required: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


RUNTIME_PROBE_PROFILE = RuntimeProbeProfile()
