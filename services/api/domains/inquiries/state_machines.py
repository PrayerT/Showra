from domains.common.state_machine import StateMachine

from .models import InquiryStatus

INQUIRY_STATE_MACHINE = StateMachine(
    {
        InquiryStatus.SUBMITTED: {InquiryStatus.ACKNOWLEDGED, InquiryStatus.SPAM},
        InquiryStatus.ACKNOWLEDGED: {
            InquiryStatus.QUOTING,
            InquiryStatus.LOST,
            InquiryStatus.SPAM,
        },
        InquiryStatus.QUOTING: {
            InquiryStatus.NEGOTIATING,
            InquiryStatus.WON,
            InquiryStatus.LOST,
            InquiryStatus.SPAM,
        },
        InquiryStatus.NEGOTIATING: {
            InquiryStatus.WON,
            InquiryStatus.LOST,
            InquiryStatus.SPAM,
        },
        InquiryStatus.WON: set(),
        InquiryStatus.LOST: set(),
        InquiryStatus.SPAM: set(),
    }
)
