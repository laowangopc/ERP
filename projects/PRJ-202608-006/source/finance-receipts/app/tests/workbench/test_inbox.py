import pytest
from sqlalchemy.orm import Session
from finance_receipts.providers.base import DocumentKind
from finance_receipts.persistence.models import ReceiptSource
from finance_receipts.workbench.service import WorkbenchService
from support import Classifier, FIELDS, Ocr, csrf

def test_wb01_inbox_real_rows_filters_pagination_and_auth(wb):
    assert wb.client.get("/").status_code == 303
    assert wb.client.get("/").headers["location"] == "/login"
    original = wb.accept()
    wb.accept(name="duplicate.pdf")
    wb.accept(body=b"bad-pdf", name="bad.pdf")
    wb.login()
    page = wb.client.get("/")
    assert "票据收件箱" in page.text
    assert "synthetic.pdf" in page.text and "duplicate.pdf" in page.text and "bad.pdf" in page.text
    assert "重复文件" in page.text and "无法接收" in page.text
    assert original.receipt.id in page.text
    assert "duplicate.pdf" in wb.client.get("/?status=duplicate").text
    assert "synthetic.pdf" not in wb.client.get("/?status=duplicate").text
    assert "下一页" in wb.client.get("/?page_size=1").text
    for query in ("status=anything", "page=0", "page_size=101"):
        response = wb.client.get("/?" + query)
        assert response.status_code == 422 and "返回收件箱" in response.text
    assert wb.client.get("/activity").status_code == 200

def test_wb10_ui_copy_does_not_expose_engineering_state(wb):
    wb.accept()
    wb.login()
    for route in ("/", "/activity", "/monthly?period=2026-08"):
        response = wb.client.get(route)
        assert response.status_code == 200
        for forbidden in ("EVIDENCE_STORED", "REVIEW_REQUIRED", "Traceback", str(wb.root)):
            assert forbidden not in response.text


def test_wb01_counts_merge_states_with_same_user_label(wb):
    from finance_receipts.persistence.models import Receipt
    from finance_receipts.workbench.service import WorkbenchService
    first=wb.accept().receipt.id
    second=wb.accept(body=__import__("support").pdf_bytes("second"),name="second.pdf").receipt.id
    with Session(wb.engine) as s:
        s.get(Receipt,first).state="MANUAL_ONLY"
        s.get(Receipt,second).state="OCR_FAILED_REVIEW"
        s.commit()
    listing=WorkbenchService(wb.engine,wb.root).list_receipts()
    assert listing["counts"]["需要手动填写"]==2


def test_wb01_invoice_missing_count_matches_strict_confirmation_and_html(wb):
    fields = {**FIELDS, "invoice_number": None, "tax_fen": None}
    receipt_id, _ = wb.review(ocr=Ocr(fields=fields))

    listing = WorkbenchService(wb.engine, wb.root).list_receipts()
    item = next(item for item in listing["items"] if item["receipt_id"] == receipt_id)
    assert item["missing"] == 2

    wb.login()
    assert "2 项待补充" in wb.client.get("/").text


@pytest.mark.parametrize(
    ("fields", "classifier", "expected_missing"),
    [
        (
            {**FIELDS, "issuer_name": "   ", "invoice_number": "\t", "tax_fen": 0},
            Classifier(),
            2,
        ),
        (
            {
                **FIELDS,
                "document_kind": "transport",
                "invoice_number": None,
                "tax_fen": None,
            },
            Classifier(DocumentKind.TRANSPORT),
            0,
        ),
    ],
)
def test_wb01_missing_count_uses_applicable_fields_and_accepts_zero_tax(
    wb, fields, classifier, expected_missing
):
    receipt_id, _ = wb.review(ocr=Ocr(fields=fields), classifier=classifier)

    listing = WorkbenchService(wb.engine, wb.root).list_receipts()
    item = next(item for item in listing["items"] if item["receipt_id"] == receipt_id)
    assert item["missing"] == expected_missing


def test_duplicate_close_requires_login_and_csrf(wb):
    original = wb.accept()
    duplicate = wb.accept(name="duplicate.pdf")
    target = f"/sources/{duplicate.source.id}/close-duplicate"
    assert wb.client.post(target, data={}).status_code == 401
    wb.login()
    assert wb.client.post(target, data={"csrf_token":"forged"}).status_code == 403
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"
        assert session.get(ReceiptSource, original.source.id).state == "HASHED"


def test_duplicate_close_http_and_inbox_preserve_link_and_history(wb):
    from sqlalchemy import func, select
    from finance_receipts.persistence.models import AuditEvent
    original = wb.accept()
    duplicate = wb.accept(name="duplicate.pdf")
    wb.login()
    target = f"/sources/{duplicate.source.id}/close-duplicate"
    before = wb.client.get("/?status=duplicate")
    assert f'action="{target}"' in before.text
    assert "确认重复并关闭" in before.text
    assert "不会删除文件或更改原票据" in before.text
    form = {"csrf_token":csrf(before.text)}
    for _ in range(2):
        response = wb.client.post(target, data=form)
        assert response.status_code == 303
        assert response.headers["location"] == "/?status=duplicate"
    assert "duplicate.pdf" not in wb.client.get("/?status=duplicate").text
    all_rows = wb.client.get("/")
    assert "duplicate.pdf" in all_rows.text and "重复文件已关闭" in all_rows.text
    assert f'/receipts/{original.receipt.id}' in all_rows.text
    assert f'action="{target}"' not in all_rows.text
    assert "已关闭重复文件" in wb.client.get("/activity").text
    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "source.close_duplicate"
        )) == 1


@pytest.mark.parametrize("kind,expected", [("unknown",404),("original",409),("invalid",422)])
def test_duplicate_close_http_rejects_invalid_targets(wb, kind, expected):
    import uuid
    original = wb.accept()
    wb.login()
    source_id = {"unknown":str(uuid.uuid4()), "original":original.source.id, "invalid":"not-a-uuid"}[kind]
    response = wb.client.post(f"/sources/{source_id}/close-duplicate", data={
        "csrf_token":csrf(wb.client.get("/").text)
    })
    assert response.status_code == expected


@pytest.mark.parametrize("extra", [{"actor":"other"},{"path":"../private"},{"receipt_id":"other"}])
def test_duplicate_close_http_rejects_user_controlled_action_fields(wb, extra):
    wb.accept()
    duplicate = wb.accept(name="duplicate.pdf")
    wb.login()
    response = wb.client.post(f"/sources/{duplicate.source.id}/close-duplicate", data={
        "csrf_token":csrf(wb.client.get("/").text), **extra
    })
    assert response.status_code == 422
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"


def test_closed_duplicate_is_not_an_unresolved_date_todo(wb):
    original = wb.accept()
    duplicate = wb.accept(name="duplicate.pdf")
    wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    workbench = WorkbenchService(wb.engine, wb.root)
    assert [row["source_id"] for row in workbench.list_receipts("unknown_date")["items"]] == [original.source.id]
    assert duplicate.source.id in {row["source_id"] for row in workbench.list_receipts("all")["items"]}
