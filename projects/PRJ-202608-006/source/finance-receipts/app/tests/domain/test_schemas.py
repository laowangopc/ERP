import pytest
from pydantic import ValidationError

from finance_receipts.domain.schemas import ReceiptFields


def test_money_is_integer_fen_and_unknown_fields_are_rejected() -> None:
    fields = ReceiptFields(
        document_kind="ordinary_invoice", currency="CNY", total_fen=12345
    )
    assert fields.total_fen == 12345
    with pytest.raises(ValidationError):
        ReceiptFields(document_kind="ordinary_invoice", currency="CNY", total_fen=1.2)
    with pytest.raises(ValidationError):
        ReceiptFields(
            document_kind="ordinary_invoice",
            currency="CNY",
            total_fen=1,
            account_code="x",
        )
