from collections.abc import Mapping
from dataclasses import dataclass


class InvalidStateTransition(ValueError):
    pass


@dataclass(frozen=True)
class StateMachine[StateT: str]:
    transitions: Mapping[StateT, frozenset[StateT]]

    def can_transition(self, current: StateT, target: StateT) -> bool:
        return target in self.transitions.get(current, frozenset())

    def require_transition(self, current: StateT, target: StateT) -> None:
        if not self.can_transition(current, target):
            raise InvalidStateTransition(f"Transition from {current} to {target} is not allowed")
