from domains.common.state_machine import StateMachine

from .models import SharePageStatus

SHARE_PAGE_STATE_MACHINE = StateMachine(
    {
        SharePageStatus.DRAFT: {SharePageStatus.PUBLISHED, SharePageStatus.ARCHIVED},
        SharePageStatus.PUBLISHED: {
            SharePageStatus.PAUSED,
            SharePageStatus.EXPIRED,
            SharePageStatus.ARCHIVED,
        },
        SharePageStatus.PAUSED: {SharePageStatus.PUBLISHED, SharePageStatus.ARCHIVED},
        SharePageStatus.EXPIRED: {SharePageStatus.PUBLISHED, SharePageStatus.ARCHIVED},
        SharePageStatus.ARCHIVED: set(),
    }
)
