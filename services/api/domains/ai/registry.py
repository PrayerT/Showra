from pathlib import Path
from typing import Any

import yaml

from domains.ai.types import LogicalTask, QualityMode, ResolvedModelRoute


class ModelRouteNotFound(LookupError):
    pass


class ModelRegistry:
    def __init__(self, routing: dict[str, Any], *, default_region: str = "cn-beijing") -> None:
        self.routing = routing.get("model_routing", routing)
        self.default_region = default_region

    @classmethod
    def from_yaml(cls, path: str | Path) -> "ModelRegistry":
        with Path(path).open(encoding="utf-8") as file:
            return cls(yaml.safe_load(file))

    def resolve(self, logical_task: LogicalTask, quality_mode: QualityMode) -> ResolvedModelRoute:
        try:
            task_route = self.routing[logical_task.value]
        except KeyError as error:
            raise ModelRouteNotFound(f"No route for {logical_task.value}") from error

        selected = task_route.get(quality_mode.value, task_route)
        if "provider" not in selected or "model" not in selected:
            raise ModelRouteNotFound(f"No {quality_mode.value} route for {logical_task.value}")

        known = {"provider", "model", "region", "workspace", "timeout_seconds", "max_retries"}
        return ResolvedModelRoute(
            provider=selected["provider"],
            model=selected["model"],
            region=selected.get("region", self.default_region),
            workspace=selected.get("workspace"),
            timeout_seconds=selected.get("timeout_seconds", 60),
            max_retries=selected.get("max_retries", 2),
            settings={key: value for key, value in selected.items() if key not in known},
        )
