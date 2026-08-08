"""Process-level Temporal connection settings.

Workflow code never reads these variables; only clients and Workers do.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

TEMPORAL_ADDRESS_ENV = "GROWTH_TEMPORAL_ADDRESS"
TEMPORAL_NAMESPACE_ENV = "GROWTH_TEMPORAL_NAMESPACE"
TEMPORAL_TASK_QUEUE_ENV = "GROWTH_TEMPORAL_TASK_QUEUE"

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RuntimeConfigurationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RuntimeConnectionSettings:
    address: str
    namespace: str
    task_queue: str

    def __post_init__(self) -> None:
        if not self.address or ":" not in self.address or "://" in self.address:
            raise RuntimeConfigurationError(
                f"{TEMPORAL_ADDRESS_ENV} must be a Temporal host:port target"
            )
        for variable, value in (
            (TEMPORAL_NAMESPACE_ENV, self.namespace),
            (TEMPORAL_TASK_QUEUE_ENV, self.task_queue),
        ):
            if not _SAFE_NAME.fullmatch(value):
                raise RuntimeConfigurationError(f"{variable} has an invalid value")

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> RuntimeConnectionSettings:
        source = os.environ if environ is None else environ
        missing = [
            name
            for name in (
                TEMPORAL_ADDRESS_ENV,
                TEMPORAL_NAMESPACE_ENV,
                TEMPORAL_TASK_QUEUE_ENV,
            )
            if not source.get(name, "").strip()
        ]
        if missing:
            raise RuntimeConfigurationError(
                "missing Growth Temporal environment variables: " + ", ".join(missing)
            )
        return cls(
            address=source[TEMPORAL_ADDRESS_ENV].strip(),
            namespace=source[TEMPORAL_NAMESPACE_ENV].strip(),
            task_queue=source[TEMPORAL_TASK_QUEUE_ENV].strip(),
        )
