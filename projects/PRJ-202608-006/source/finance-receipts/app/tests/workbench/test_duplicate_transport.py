"""The duplicate decision accepts one CSRF value, never an actor or file."""

from urllib.parse import urlencode

import pytest
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import ReceiptSource
from support import csrf


@pytest.mark.parametrize("shape", ["duplicate-csrf", "file", "missing-csrf"])
def test_duplicate_close_rejects_ambiguous_or_missing_form_without_mutation(wb, shape):
    wb.accept()
    duplicate = wb.accept(name="duplicate.pdf")
    wb.login()
    token = csrf(wb.client.get("/").text)
    target = f"/sources/{duplicate.source.id}/close-duplicate"
    if shape == "duplicate-csrf":
        response = wb.client.post(
            target,
            content=urlencode([("csrf_token", token), ("csrf_token", token)]),
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
    elif shape == "file":
        response = wb.client.post(
            target, data={"csrf_token": token},
            files={"file": ("receipt.pdf", b"synthetic-only", "application/pdf")},
        )
    else:
        response = wb.client.post(target, data={})
    assert response.status_code == (403 if shape == "missing-csrf" else 422)
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"
