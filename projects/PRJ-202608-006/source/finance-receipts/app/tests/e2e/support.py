"""Synthetic boundaries only; ingest, database, review and HTTP remain real."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import uuid
import warnings

from argon2 import PasswordHasher
import pymupdf
from sqlalchemy.orm import Session
from starlette.exceptions import StarletteDeprecationWarning
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient` is deprecated.*", category=StarletteDeprecationWarning)
    from starlette.testclient import TestClient

from finance_receipts.api.app import create_app
from finance_receipts.ingest.service import IngestService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import Receipt
from finance_receipts.providers.base import ClassificationCandidate, DocumentKind, OcrPage, ProviderResult, RenderedDocument, RenderedPage
from finance_receipts.review.pipeline import PipelineInput, ReviewPipeline

PROJECT = Path(__file__).resolve().parents[3]
FIELDS = dict(schema_version="receipt-fields/v1", document_kind="ordinary_invoice", expense_category_candidate="office", issuer_name="测试供应商 S01", invoice_number="S01-001", issue_date="2026-08-27", currency="CNY", subtotal_fen=1000, tax_fen=130, total_fen=1130)


class Credentials:
    def __init__(self):
        self.values = {"session-signing-key": "synthetic-only-" + "x" * 48, "admin-password-hash": PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1).hash("correct"), "harness-api-token": "synthetic-harness-" + "x" * 40}

    def get_secret(self, account):
        return self.values[account]


class Clock:
    def __init__(self):
        self.value = 2_000_000_000

    def __call__(self):
        return self.value


class Ocr:
    provider, model = "synthetic-ocr", "synthetic-v1"

    def __init__(self, *, fields=None, text="Synthetic OCR", failure=None, raw=None, normalized=None, pages=None):
        self.fields = FIELDS if fields is None else fields
        self.pages = pages or (OcrPage(page_number=1, text=text, confidence=0.99),)
        self.raw = raw if raw is not None else json.dumps(dict(schema_version="receipt-ocr/v1", fields=self.fields, confidence={key: 0.99 for key in self.fields if key != "schema_version"}, page_numbers=[page.page_number for page in self.pages])).encode()
        self.normalized, self.failure, self.calls = normalized, failure, 0

    def estimate_max_cost_fen(self, document):
        return 20

    async def recognize(self, document, correlation_id):
        self.calls += 1
        if self.failure:
            raise self.failure
        return ProviderResult(provider=self.provider, model=self.model, pages=self.pages, raw_body=self.raw, normalized_body=self.normalized, actual_cost_fen=12)


class Classifier:
    provider, model = "synthetic-classifier", "synthetic-v1"

    def __init__(self, kind=DocumentKind.ORDINARY_INVOICE, confidence=0.99):
        self.kind, self.confidence, self.calls = kind, confidence, []

    def estimate_max_cost_fen(self, text, candidates):
        return 5

    async def classify(self, text, candidates, correlation_id):
        self.calls.append((text, candidates, correlation_id))
        return ClassificationCandidate(document_kind=self.kind, confidence=self.confidence, actual_cost_fen=3)


def pdf_bytes(text="Synthetic S01"):
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), text)
        return document.tobytes(no_new_id=True)


def sample(sample_id):
    manifest = json.loads((PROJECT / "fixtures/manifest.json").read_text(encoding="utf-8"))
    record = next(item for item in manifest["samples"] if item["id"] == sample_id)
    return PROJECT / "fixtures" / record["path"]


class Workbench:
    def __init__(self, root):
        self.root = root / "data"
        self.inbox = root / "inbox"
        self.inbox.mkdir(parents=True)
        upgrade_database(self.root)
        self.engine = create_engine_for_root(self.root)
        self.ingest = IngestService(inbox=self.inbox, data_root=self.root, engine=self.engine, sleeper=lambda _: None)
        self.clock, self.credentials = Clock(), Credentials()
        self.app = create_app(engine=self.engine, credentials=self.credentials, clock=self.clock)
        self.client = TestClient(self.app, base_url="http://127.0.0.1", client=("127.0.0.1", 54321), follow_redirects=False)

    def accept(self, body=None, name="synthetic.pdf"):
        source = self.inbox / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(pdf_bytes() if body is None else body)
        return self.ingest.accept(source)

    def review(self, *, ocr=None, classifier=None, body=None, page_count=1):
        accepted = self.accept(body, f"{uuid.uuid4()}.pdf")
        assert accepted.receipt is not None
        rid = accepted.receipt.id
        pipeline = ReviewPipeline(engine=self.engine, data_root=self.root, ocr_provider=ocr or Ocr(), classification_provider=classifier or Classifier())
        request = PipelineInput(receipt_id=rid, document=RenderedDocument(sample_id="S01", pages=tuple(RenderedPage(page_number=i, media_type="image/png", content=b"synthetic-rendered-page") for i in range(1, page_count + 1))), correlation_id=str(uuid.uuid4()))
        return rid, pipeline.run(request)

    def login(self):
        page = self.client.get("/login")
        response = self.client.post("/login", data=dict(username="admin", password="correct", csrf_token=csrf(page.text)))
        assert response.status_code == 303

    def form(self, rid, **overrides):
        with Session(self.engine) as session:
            version = session.get(Receipt, rid).row_version
        page = self.client.get(f"/receipts/{rid}")
        return {**{key: "" if value is None else str(value) for key, value in FIELDS.items()}, "row_version": str(version), "csrf_token": csrf(page.text), "confirm_password": "correct", **overrides}

    def confirm(self, rid, **overrides):
        return self.client.post(f"/receipts/{rid}/confirm", data=self.form(rid, **{"archive_intent": "archive", "archive_period": "2026-08", **overrides}))


def csrf(text):
    return re.search(r'name="csrf_token" value="([^"]+)"', text).group(1)
