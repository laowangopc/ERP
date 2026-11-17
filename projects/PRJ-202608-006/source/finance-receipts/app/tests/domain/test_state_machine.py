import pytest

from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.state_machine import require_transition


EXPECTED_ALLOWED_TRANSITIONS = {
    (ReceiptState.RECEIVED, ReceiptState.REJECTED_INPUT),
    (ReceiptState.RECEIVED, ReceiptState.HASHED),
    (ReceiptState.HASHED, ReceiptState.DUPLICATE_HELD),
    (ReceiptState.HASHED, ReceiptState.EVIDENCE_STORED),
    (ReceiptState.DUPLICATE_HELD, ReceiptState.CLOSED_DUPLICATE),
    (ReceiptState.DUPLICATE_HELD, ReceiptState.REVIEW_REQUIRED),
    (ReceiptState.EVIDENCE_STORED, ReceiptState.OCR_PENDING),
    (ReceiptState.OCR_PENDING, ReceiptState.OCR_RUNNING),
    (ReceiptState.OCR_PENDING, ReceiptState.MANUAL_ONLY),
    (ReceiptState.OCR_RUNNING, ReceiptState.OCR_RETRY_WAIT),
    (ReceiptState.OCR_RUNNING, ReceiptState.OCR_FAILED_REVIEW),
    (ReceiptState.OCR_RUNNING, ReceiptState.CLASSIFY_PENDING),
    (ReceiptState.OCR_RETRY_WAIT, ReceiptState.OCR_RUNNING),
    (ReceiptState.OCR_RETRY_WAIT, ReceiptState.OCR_FAILED_REVIEW),
    (ReceiptState.OCR_FAILED_REVIEW, ReceiptState.OCR_PENDING),
    (ReceiptState.OCR_FAILED_REVIEW, ReceiptState.MANUAL_ONLY),
    (ReceiptState.CLASSIFY_PENDING, ReceiptState.REVIEW_REQUIRED),
    (ReceiptState.REVIEW_REQUIRED, ReceiptState.CONFIRMED),
    (ReceiptState.REVIEW_REQUIRED, ReceiptState.OCR_PENDING),
    (ReceiptState.CONFIRMED, ReceiptState.ARCHIVED),
    (ReceiptState.CONFIRMED, ReceiptState.REVIEW_REQUIRED),
    (ReceiptState.ARCHIVED, ReceiptState.PACKAGE_ELIGIBLE),
    (ReceiptState.ARCHIVED, ReceiptState.REVIEW_REQUIRED),
    (ReceiptState.PACKAGE_ELIGIBLE, ReceiptState.REVIEW_REQUIRED),
    (ReceiptState.MANUAL_ONLY, ReceiptState.REVIEW_REQUIRED),
    # The recognition service authorizes this only for an untouched receipt,
    # with authenticated human consent and the current row version.
    (ReceiptState.MANUAL_ONLY, ReceiptState.OCR_PENDING),
}

ALL_ENUM_PAIRS = tuple(
    (current, target) for current in ReceiptState for target in ReceiptState
)
EXPECTED_PROHIBITED_TRANSITIONS = tuple(
    pair for pair in ALL_ENUM_PAIRS if pair not in EXPECTED_ALLOWED_TRANSITIONS
)


@pytest.mark.parametrize(("current", "target"), sorted(EXPECTED_ALLOWED_TRANSITIONS))
def test_every_documented_transition_is_allowed(
    current: ReceiptState, target: ReceiptState
) -> None:
    require_transition(current, target)


@pytest.mark.parametrize(("current", "target"), EXPECTED_PROHIBITED_TRANSITIONS)
def test_every_undocumented_transition_is_rejected(
    current: ReceiptState, target: ReceiptState
) -> None:
    with pytest.raises(ValueError, match="illegal transition"):
        require_transition(current, target)
