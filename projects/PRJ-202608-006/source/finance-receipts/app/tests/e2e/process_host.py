"""Test-owned process host. Never used as the production launcher."""
import json
import os
from pathlib import Path
import socket
import sys
import uuid

from support import Classifier, Clock, Credentials, Ocr, Workbench
from finance_receipts.api.app import create_app
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.providers.base import RenderedDocument, RenderedPage
from finance_receipts.review.pipeline import PipelineInput, ReviewPipeline


def _prepare_search_receipts(wb):
    """Synthetic setup through real intake, review, confirmation and ledger APIs."""
    from hashlib import sha256
    from finance_receipts.archive.index import PrivateReceiptIndex
    from support import FIELDS, pdf_bytes

    keyword = "搜索专用合成供应商"
    receipt_ids = []
    wb.login()
    for number in range(26):
        invoice_number = f"TC-SEARCH-008-{number + 1:02d}"
        fields = {**FIELDS, "issuer_name":keyword, "invoice_number":invoice_number}
        receipt_id, _ = wb.review(
            ocr=Ocr(fields=fields),
            body=pdf_bytes(f"Synthetic archive search receipt {number + 1:02d}"),
        )
        response = wb.confirm(receipt_id, issuer_name=keyword, invoice_number=invoice_number)
        if response.status_code != 303:
            raise RuntimeError("synthetic search receipt could not be confirmed")
        receipt_ids.append(receipt_id)
    # Only fixture setup rebuilds; browser GET queries must remain read-only.
    index = PrivateReceiptIndex(wb.engine, wb.root)
    index.rebuild()
    return {"receipt_id":receipt_ids[0], "search_keyword":keyword,
            "search_receipt_ids":receipt_ids, "fixture_kind":"synthetic-core-confirmed",
            "search_index_sha256":sha256(index.path.read_bytes()).hexdigest(),
            "search_index_mtime_ns":index.path.stat().st_mtime_ns}


def main():
    mode, root_arg = sys.argv[1:3]
    root = Path(root_arg)
    if mode in {"serve", "serve-search"}:
        import uvicorn
        wb = Workbench(root)
        if mode == "serve-search":
            ready = _prepare_search_receipts(wb)
        else:
            rid, _ = wb.review(ocr=Ocr(fields={"schema_version": "receipt-fields/v1", "issue_date": "2026-08-27"}))
            ready = {"receipt_id":rid}
        clock_path = root / "clock.txt"
        clock_path.write_text("2000000000", encoding="utf-8")
        wb.app.state.session_manager._clock = lambda: int(clock_path.read_text(encoding="utf-8"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            (root / "ready.json").write_text(json.dumps({"port": listener.getsockname()[1], "pid": os.getpid(), **ready}), encoding="utf-8")
            uvicorn.Server(uvicorn.Config(wb.app, log_level="warning", access_log=mode != "serve-search")).run(sockets=[listener])
        return
    if mode == "crash":
        wb = Workbench(root)
        rid = wb.accept().receipt.id
        (root / "receipt.txt").write_text(rid, encoding="utf-8")
        engine, data = wb.engine, wb.root
        class CrashOcr(Ocr):
            async def recognize(self, document, correlation_id):
                os._exit(23)
        ocr = CrashOcr()
    else:
        rid = (root / "receipt.txt").read_text(encoding="utf-8")
        data = root / "data"
        engine, ocr = create_engine_for_root(data), Ocr()
    pipeline = ReviewPipeline(engine=engine, data_root=data, ocr_provider=ocr, classification_provider=Classifier())
    result = pipeline.run(PipelineInput(receipt_id=rid, correlation_id=str(uuid.uuid4()), document=RenderedDocument(sample_id="S01", pages=(RenderedPage(page_number=1, media_type="image/png", content=b"synthetic"),))))
    print(result.receipt_state.value)


if __name__ == "__main__":
    main()
