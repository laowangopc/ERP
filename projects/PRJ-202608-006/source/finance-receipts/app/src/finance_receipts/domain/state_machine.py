from finance_receipts.domain.enums import ReceiptState


ALLOWED_TRANSITIONS: dict[ReceiptState, frozenset[ReceiptState]] = {
    ReceiptState.RECEIVED: frozenset(
        {ReceiptState.REJECTED_INPUT, ReceiptState.HASHED}
    ),
    ReceiptState.HASHED: frozenset(
        {ReceiptState.DUPLICATE_HELD, ReceiptState.EVIDENCE_STORED}
    ),
    ReceiptState.DUPLICATE_HELD: frozenset(
        {ReceiptState.CLOSED_DUPLICATE, ReceiptState.REVIEW_REQUIRED}
    ),
    ReceiptState.EVIDENCE_STORED: frozenset({ReceiptState.OCR_PENDING}),
    ReceiptState.OCR_PENDING: frozenset(
        {ReceiptState.OCR_RUNNING, ReceiptState.MANUAL_ONLY}
    ),
    ReceiptState.OCR_RUNNING: frozenset(
        {
            ReceiptState.OCR_RETRY_WAIT,
            ReceiptState.OCR_FAILED_REVIEW,
            ReceiptState.CLASSIFY_PENDING,
        }
    ),
    ReceiptState.OCR_RETRY_WAIT: frozenset(
        {ReceiptState.OCR_RUNNING, ReceiptState.OCR_FAILED_REVIEW}
    ),
    ReceiptState.OCR_FAILED_REVIEW: frozenset(
        {ReceiptState.OCR_PENDING, ReceiptState.MANUAL_ONLY}
    ),
    ReceiptState.CLASSIFY_PENDING: frozenset({ReceiptState.REVIEW_REQUIRED}),
    ReceiptState.REVIEW_REQUIRED: frozenset(
        {ReceiptState.CONFIRMED, ReceiptState.OCR_PENDING}
    ),
    ReceiptState.CONFIRMED: frozenset(
        {ReceiptState.ARCHIVED, ReceiptState.REVIEW_REQUIRED}
    ),
    ReceiptState.ARCHIVED: frozenset(
        {ReceiptState.PACKAGE_ELIGIBLE, ReceiptState.REVIEW_REQUIRED}
    ),
    ReceiptState.PACKAGE_ELIGIBLE: frozenset({ReceiptState.REVIEW_REQUIRED}),
    ReceiptState.MANUAL_ONLY: frozenset({ReceiptState.REVIEW_REQUIRED, ReceiptState.OCR_PENDING}),
    ReceiptState.REJECTED_INPUT: frozenset(),
    ReceiptState.CLOSED_DUPLICATE: frozenset(),
}


def require_transition(current: ReceiptState, target: ReceiptState) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"illegal transition: {current} -> {target}")
