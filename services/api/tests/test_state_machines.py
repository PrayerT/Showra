import pytest

from domains.capture.models import CaptureSessionStatus
from domains.capture.state_machines import CAPTURE_SESSION_STATE_MACHINE
from domains.common.state_machine import InvalidStateTransition
from domains.products.models import ProductStatus
from domains.products.state_machines import PRODUCT_STATE_MACHINE


def test_capture_state_machine_accepts_expected_transition():
    CAPTURE_SESSION_STATE_MACHINE.require_transition(
        CaptureSessionStatus.PROCESSING, CaptureSessionStatus.NEEDS_INPUT
    )


def test_capture_state_machine_rejects_skipped_review():
    with pytest.raises(InvalidStateTransition):
        CAPTURE_SESSION_STATE_MACHINE.require_transition(
            CaptureSessionStatus.DRAFT, CaptureSessionStatus.COMPLETED
        )


def test_product_cannot_publish_directly_from_draft():
    with pytest.raises(InvalidStateTransition):
        PRODUCT_STATE_MACHINE.require_transition(ProductStatus.DRAFT, ProductStatus.ACTIVE)
