from domains.common.state_machine import StateMachine

from .models import CaptureSessionStatus as S

CAPTURE_SESSION_STATE_MACHINE = StateMachine(
    {
        S.DRAFT: frozenset({S.CAPTURING, S.CANCELED}),
        S.CAPTURING: frozenset({S.UPLOADING, S.CANCELED}),
        S.UPLOADING: frozenset({S.PROCESSING, S.FAILED, S.CANCELED}),
        S.PROCESSING: frozenset({S.NEEDS_INPUT, S.REVIEW_READY, S.FAILED}),
        S.NEEDS_INPUT: frozenset({S.PROCESSING, S.CANCELED}),
        S.REVIEW_READY: frozenset({S.COMPLETED, S.NEEDS_INPUT}),
        S.FAILED: frozenset({S.PROCESSING, S.CANCELED}),
    }
)
