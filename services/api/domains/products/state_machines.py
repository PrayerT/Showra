from domains.common.state_machine import StateMachine

from .models import ProductStatus as S

PRODUCT_STATE_MACHINE = StateMachine(
    {
        S.DRAFT: frozenset({S.PROCESSING, S.ARCHIVED}),
        S.PROCESSING: frozenset({S.NEEDS_INPUT, S.NEEDS_REVIEW, S.ARCHIVED}),
        S.NEEDS_INPUT: frozenset({S.PROCESSING, S.ARCHIVED}),
        S.NEEDS_REVIEW: frozenset({S.ACTIVE, S.NEEDS_INPUT, S.ARCHIVED}),
        S.ACTIVE: frozenset({S.PAUSED, S.ARCHIVED}),
        S.PAUSED: frozenset({S.ACTIVE, S.ARCHIVED}),
    }
)
