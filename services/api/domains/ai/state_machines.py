from domains.common.state_machine import StateMachine

from .models import GenerationJobStatus as S

GENERATION_JOB_STATE_MACHINE = StateMachine(
    {
        S.QUEUED: frozenset({S.RUNNING, S.CANCELED}),
        S.RUNNING: frozenset({S.SUCCEEDED, S.FAILED_RETRYABLE, S.FAILED_FINAL, S.CANCELED}),
        S.FAILED_RETRYABLE: frozenset({S.QUEUED, S.FAILED_FINAL, S.CANCELED}),
    }
)
