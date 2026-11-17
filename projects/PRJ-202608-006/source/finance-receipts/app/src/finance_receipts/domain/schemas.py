from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReceiptFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["receipt-fields/v1"] = "receipt-fields/v1"
    document_kind: Literal[
        "ordinary_invoice",
        "special_invoice_candidate",
        "transport",
        "hotel_dining",
        "retail_office_platform",
        "bank_payment",
        "other",
    ]
    expense_category_candidate: str | None = None
    issuer_name: str | None = None
    invoice_number: str | None = None
    issue_date: date | None = None
    currency: Literal["CNY"] = "CNY"
    subtotal_fen: int | None = Field(default=None, ge=0)
    tax_fen: int | None = Field(default=None, ge=0)
    total_fen: int = Field(ge=0)


class ReceiptDraftFields(BaseModel):
    """OCR candidate fields; missing data remains explicitly unresolved."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["receipt-fields/v1"] = "receipt-fields/v1"
    document_kind: ReceiptFields.__annotations__["document_kind"] | None = None
    expense_category_candidate: str | None = None
    issuer_name: str | None = None
    invoice_number: str | None = None
    issue_date: date | None = None
    currency: Literal["CNY"] | None = None
    subtotal_fen: int | None = Field(default=None, ge=0)
    tax_fen: int | None = Field(default=None, ge=0)
    total_fen: int | None = Field(default=None, ge=0)


class FieldConfidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    values: dict[str, float]
