import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid
import re
import warnings

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import StarletteDeprecationWarning

# The locked Starlette fallback warns at import when httpx2 is intentionally absent.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="Using `httpx` with `starlette.testclient` is deprecated.*",
        category=StarletteDeprecationWarning,
    )
    from starlette.testclient import TestClient

from finance_receipts import cli
from finance_receipts.api.app import create_app
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import (
    AuditEvent,
    ExportPackage,
    FieldCandidate,
    LedgerEntry,
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
)


ALLOWED = {
    "list_pending_reviews",
    "list_adjustment_summary",
    "get_receipt_summary",
    "propose_classification",
    "explain_validation_errors",
    "preview_monthly_package",
    "search_policies",
    "get_budget_status",
}


def test_wb11_nullable_draft_summary_proposal_and_unfiltered_pending(tmp_path):
    app=harness_app(tmp_path)
    rid,fields=seed_review_candidate(app)
    for key in ("issue_date","currency","total_fen","document_kind"):
        fields[key]=None
    with Session(app.state.engine) as session:
        session.scalar(select(FieldCandidate)).fields_json=fields
        session.commit()
    client=api_client(app)
    summary=client.get(f"/api/v1/harness/get_receipt_summary/{rid}",headers=bearer())
    assert summary.status_code==200
    candidate=summary.json()["candidate"]
    assert candidate["total_fen"] is None and candidate["currency"] is None and candidate["document_kind"] is None
    assert "issuer_name" not in candidate and "ocr_text" not in candidate
    pending=client.get("/api/v1/harness/list_pending_reviews",headers=bearer())
    assert pending.status_code==200 and pending.json()["total"]==1
    assert pending.json()["items"][0]["period"] is None
    assert client.get("/api/v1/harness/list_pending_reviews?period=2026-08",headers=bearer()).json()["total"]==0
    proposed=client.post(f"/api/v1/harness/propose_classification/{rid}",headers=bearer(),json={"input_version":3,"document_kind":"transport","expense_category_candidate":"travel"})
    assert proposed.status_code==201
    with Session(app.state.engine) as session:
        assert session.get(Receipt,rid).state=="REVIEW_REQUIRED"
        assert session.scalar(select(LedgerEntry)) is None


def test_wb11_fixed_hash_inputs_survive_windows_autocrlf_checkout(tmp_path):
    project=Path(__file__).resolve().parents[3]
    source=project/"harness-profile"
    repository=tmp_path/"repo"
    repository.mkdir()
    names=["profile/cordis.patch.yml","agent-preset/finance/agent.cordis.yml","finance-tools/package.json","finance-tools/package-lock.json","finance-tools/src/index.ts"]
    assert all((source/name).is_file() for name in names)
    for name in names:
        path=repository/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes((source/name).read_bytes())
    if (source/".gitattributes").is_file():
        (repository/".gitattributes").write_bytes((source/".gitattributes").read_bytes())
    def git(*args):
        subprocess.run(["git",*args],cwd=repository,check=True,capture_output=True)
    git("init","-q")
    git("-c","core.autocrlf=false","add",".")
    checkout=tmp_path/"checkout"
    git("-c","core.autocrlf=true","checkout-index","--all","--prefix="+checkout.as_posix()+"/")
    for name in names:
        assert (checkout/name).read_bytes()==(source/name).read_bytes(),name


def test_wb11_release_anchors_agree_with_source_and_locked_build(tmp_path):
    project=Path(__file__).resolve().parents[3]
    anchors=[]
    for name in ("Install-HarnessFinanceProfile.ps1","Start-HarnessFinance.ps1"):
        text=(project/"scripts"/name).read_text(encoding="utf-8")
        found=dict(re.findall(r"'(plugin/(?:src/index.ts|lib/index.js|lib/index.d.ts))' = '([a-f0-9]{64})'",text))
        assert len(found)==3
        anchors.append(found)
    assert anchors[0]==anchors[1]
    assert anchors[0]["plugin/src/index.ts"]==hashlib.sha256((project/"harness-profile/finance-tools/src/index.ts").read_bytes()).hexdigest()
    # Generated build evidence is optional in a clean checkout; source anchors
    # and actual installer tamper tests always run, locked-build bytes if present.
    for name in ("lib/index.js","lib/index.d.ts"):
        artifact=project/"harness-profile/finance-tools"/name
        if artifact.is_file():
            assert hashlib.sha256(artifact.read_bytes()).hexdigest()==anchors[0]["plugin/"+name]


class SyntheticCredentials:
    def __init__(self) -> None:
        self.reads: list[str] = []

    def get_secret(self, account: str) -> str:
        self.reads.append(account)
        if account == "session-signing-key":
            return "synthetic-session-signing-key-that-is-long-enough"
        if account == "harness-api-token":
            return "synthetic-harness-token-that-is-long-enough"
        raise AssertionError(f"unexpected credential account: {account}")


def harness_app(
    tmp_path: Path, credentials: SyntheticCredentials | None = None
):
    data_root = tmp_path / "private-data"
    upgrade_database(data_root)
    return create_app(
        engine=create_engine_for_root(data_root),
        credentials=credentials or SyntheticCredentials(),
    )


def api_client(
    app,
    *,
    address: str = "127.0.0.1",
    base_url: str = "http://127.0.0.1:8765",
) -> TestClient:
    return TestClient(
        app,
        base_url=base_url,
        client=(address, 54_321),
    )


def bearer(token: str = "synthetic-harness-token-that-is-long-enough"):
    return {"authorization": f"Bearer {token}"}


def asgi_request_chunks(
    app,
    *,
    method: str,
    path: str,
    chunks: list[bytes],
) -> tuple[int, object, int]:
    messages = [
        {
            "type": "http.request",
            "body": chunk,
            "more_body": index < len(chunks) - 1,
        }
        for index, chunk in enumerate(chunks)
    ]
    return asgi_request_messages(
        app,
        method=method,
        path=path,
        messages=messages,
    )


def asgi_request_messages(
    app,
    *,
    method: str,
    path: str,
    messages: list[dict[str, object]],
) -> tuple[int, object, int]:
    calls = 0
    sent: list[dict[str, object]] = []
    incoming = [dict(message) for message in messages]

    async def receive():
        nonlocal calls
        calls += 1
        if not incoming:
            raise AssertionError("application consumed beyond the final request chunk")
        return incoming.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1:8765"),
            (
                b"authorization",
                b"Bearer synthetic-harness-token-that-is-long-enough",
            ),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 54_321),
        "server": ("127.0.0.1", 8_765),
        "state": {},
    }
    asyncio.run(app(scope, receive, send))
    status_code = next(
        int(message["status"])
        for message in sent
        if message["type"] == "http.response.start"
    )
    body = b"".join(
        bytes(message.get("body", b""))
        for message in sent
        if message["type"] == "http.response.body"
    )
    return status_code, json.loads(body), calls


def seed_review_candidate(app, *, marker: str = "a") -> tuple[str, dict[str, object]]:
    if len(marker) != 1 or marker not in "abcdef0123456789":
        raise ValueError("marker must be one hexadecimal character")
    receipt_id = str(uuid.uuid4())
    fields: dict[str, object] = {
        "schema_version": "receipt-fields/v1",
        "document_kind": "other",
        "expense_category_candidate": "other",
        "issuer_name": None,
        "invoice_number": None,
        "issue_date": "2026-08-25",
        "currency": "CNY",
        "subtotal_fen": None,
        "tax_fen": None,
        "total_fen": 12_345,
    }
    with Session(app.state.engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=marker * 64,
                byte_size=64,
                mime_type="application/pdf",
                evidence_path=f"evidence/{marker}{marker}/synthetic.pdf",
                state="REVIEW_REQUIRED",
                row_version=3,
            )
        )
        session.flush()
        session.add(
            FieldCandidate(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                schema_version="receipt-fields/v1",
                fields_json=fields,
                confidence_json={
                    "document_kind": 0.5,
                    "expense_category_candidate": 0.5,
                },
                source_attempt_id=None,
            )
        )
        session.commit()
    return receipt_id, fields


def test_tc_sec_002_only_named_harness_routes_exist(tmp_path: Path) -> None:
    app = harness_app(tmp_path)

    routes = {
        route.name
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/v1/harness/")
    }

    assert routes == ALLOWED
    forbidden = [
        "confirm",
        "archive",
        "export",
        "delete",
        "payment",
        "tax",
        "sql",
        "shell",
        "path",
        "url",
    ]
    assert all(not any(word in name for word in forbidden) for name in routes)


def test_harness_guard_rejects_wrong_origin_auth_and_oversize_body(
    tmp_path: Path,
) -> None:
    credentials = SyntheticCredentials()
    app = harness_app(tmp_path, credentials)
    loopback = api_client(app)
    path = "/api/v1/harness/get_budget_status"
    secret = "synthetic-harness-token-that-is-long-enough"

    missing = loopback.get(path)
    wrong = loopback.get(path, headers=bearer("wrong-token-value"))
    wrong_host = loopback.get(
        path,
        headers={**bearer(), "host": "localhost:8765"},
    )
    remote = api_client(app, address="192.0.2.10").get(path, headers=bearer())
    oversize = loopback.post(
        f"/api/v1/harness/propose_classification/{uuid.uuid4()}",
        headers={**bearer(), "content-type": "application/json"},
        content=b"x" * 65_537,
    )

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert wrong_host.status_code == 400
    assert remote.status_code == 403
    assert oversize.status_code == 413
    assert credentials.reads.count("harness-api-token") == 2
    assert all(
        secret not in response.text
        for response in (missing, wrong, wrong_host, remote, oversize)
    )


def test_harness_body_cap_stops_at_first_over_limit_chunk_without_length(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id = uuid.uuid4()

    status_code, body, receive_calls = asgi_request_chunks(
        app,
        method="POST",
        path=f"/api/v1/harness/propose_classification/{receipt_id}",
        chunks=[b"x" * 40_000, b"y" * 25_537, b"must-not-be-consumed"],
    )

    assert status_code == 413
    assert body == {"detail": "request body too large"}
    assert receive_calls == 2


def test_harness_message_cap_stops_after_crossing_zero_length_chunk(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id = uuid.uuid4()
    messages = [
        {"type": "http.request", "body": b"", "more_body": True}
        for _ in range(1_026)
    ]

    status_code, body, receive_calls = asgi_request_messages(
        app,
        method="POST",
        path=f"/api/v1/harness/propose_classification/{receipt_id}",
        messages=messages,
    )

    assert status_code == 413
    assert body == {"detail": "request stream has too many messages"}
    assert receive_calls == 1_025


def test_harness_accepts_microchunks_below_message_and_byte_caps(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    payload = json.dumps(
        {
            "input_version": 3,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
        },
        separators=(",", ":"),
    ).encode("utf-8")

    status_code, body, receive_calls = asgi_request_chunks(
        app,
        method="POST",
        path=f"/api/v1/harness/propose_classification/{receipt_id}",
        chunks=[bytes([byte]) for byte in payload],
    )

    assert status_code == 201
    assert body["status"] == "candidate_created"
    assert receive_calls == len(payload)


def test_harness_accepts_exactly_65536_bytes_and_replays_valid_json(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    payload = json.dumps(
        {
            "input_version": 3,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
        },
        separators=(",", ":"),
    ).encode("utf-8")
    exact_body = payload + (b" " * (65_536 - len(payload)))

    status_code, body, receive_calls = asgi_request_chunks(
        app,
        method="POST",
        path=f"/api/v1/harness/propose_classification/{receipt_id}",
        chunks=[exact_body[:32_768], exact_body[32_768:]],
    )

    assert status_code == 201
    assert body["status"] == "candidate_created"
    assert receive_calls == 2


@pytest.mark.parametrize(
    ("message", "detail"),
    [
        pytest.param({"type": "http.disconnect"}, "request disconnected", id="disconnect"),
        pytest.param({"type": "websocket.receive", "bytes": b""}, "invalid request stream", id="wrong-type"),
        pytest.param({"type": "http.request", "body": "not-bytes"}, "invalid request stream", id="text-body"),
        pytest.param({"type": "http.request", "body": None}, "invalid request stream", id="null-body"),
        pytest.param({"type": "http.request", "body": bytearray(b"x")}, "invalid request stream", id="bytearray-body"),
    ],
)
def test_harness_rejects_disconnect_and_invalid_asgi_message(
    tmp_path: Path, message: dict[str, object], detail: str,
) -> None:
    app = harness_app(tmp_path)
    path = f"/api/v1/harness/propose_classification/{uuid.uuid4()}"

    result = asgi_request_messages(
        app,
        method="POST",
        path=path,
        messages=[
            message,
            {"type": "http.request", "body": b"must-not-be-consumed", "more_body": False},
        ],
    )

    assert result == (400, {"detail": detail}, 1)


def test_harness_replays_valid_multichunk_body_for_downstream_json(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    payload = json.dumps(
        {
            "input_version": 3,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
        },
        separators=(",", ":"),
    ).encode("utf-8")

    status_code, body, receive_calls = asgi_request_chunks(
        app,
        method="POST",
        path=f"/api/v1/harness/propose_classification/{receipt_id}",
        chunks=[payload[:17], payload[17:53], payload[53:]],
    )

    assert status_code == 201
    assert body["status"] == "candidate_created"
    assert receive_calls == 3


def test_harness_read_routes_return_only_desensitized_summaries(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    client = api_client(app)
    headers = bearer()

    pending = client.get(
        "/api/v1/harness/list_pending_reviews",
        params={
            "state": "REVIEW_REQUIRED",
            "period": "2026-08",
            "page": 1,
            "page_size": 20,
        },
        headers=headers,
    )
    summary = client.get(
        f"/api/v1/harness/get_receipt_summary/{receipt_id}", headers=headers
    )
    errors = client.get(
        f"/api/v1/harness/explain_validation_errors/{receipt_id}",
        params={"input_version": 3},
        headers=headers,
    )
    preview = client.get(
        "/api/v1/harness/preview_monthly_package",
        params={"period": "2026-08"},
        headers=headers,
    )
    policies = client.get(
        "/api/v1/harness/search_policies",
        params={"topic": "review_boundary"},
        headers=headers,
    )
    budget = client.get(
        "/api/v1/harness/get_budget_status", headers=headers
    )

    assert pending.status_code == 200
    assert pending.json() == {
        "items": [
            {
                "receipt_id": receipt_id,
                "state": "REVIEW_REQUIRED",
                "row_version": 3,
                "document_kind": "other",
                "expense_category_candidate": "other",
                "period": "2026-08",
                "currency": "CNY",
                "total_fen": 12_345,
            }
        ],
        "page": 1,
        "page_size": 20,
        "total": 1,
    }
    assert summary.status_code == 200
    assert summary.json() == {
        "receipt_id": receipt_id,
        "state": "REVIEW_REQUIRED",
        "row_version": 3,
        "candidate": {
            "document_kind": "other",
            "expense_category_candidate": "other",
            "issue_date": "2026-08-25",
            "currency": "CNY",
            "total_fen": 12_345,
        },
        "validation_error_codes": [
            "applicable_field_missing:issuer_name",
            "document_kind_other",
        ],
        "has_candidate": True,
        "ocr_excerpt": None,
        "ocr_excerpt_status": "unavailable",
        "evidence_references": [{"kind": "receipt", "receipt_id": receipt_id}],
    }
    assert errors.status_code == 200
    assert [item["code"] for item in errors.json()["errors"]] == [
        "applicable_field_missing:issuer_name",
        "document_kind_other",
    ]
    assert all(item["message"] for item in errors.json()["errors"])
    assert preview.status_code == 200
    assert preview.json() == {
        "period": "2026-08",
        "eligible_count": 0,
        "blocked_receipt_count": 1,
        "blockers": [
            {"code": "UNCONFIRMED", "count": 1},
            {"code": "MISSING_EVIDENCE", "count": 1},
            {"code": "NO_CURRENT_LEDGER_REVISION", "count": 1},
        ],
    }
    assert policies.status_code == 200
    assert policies.json()["topic"] == "review_boundary"
    assert policies.json()["domain"] == "technical_guidance"
    assert policies.json()["candidates"]
    assert all(item["status"] == "candidate" and item["effective_date"] is None
               and item["source_id"] and item["summary"]
               for item in policies.json()["candidates"])
    assert budget.status_code == 200
    assert budget.json() == {
        "total_fen": 0,
        "used_fen": 0,
        "reserved_fen": 0,
        "warning": False,
        "hard_stopped": False,
        "warning_threshold_fen": 8_000,
        "hard_limit_fen": 10_000,
    }
    combined = " ".join(
        response.text
        for response in (pending, summary, errors, preview, budget)
    )
    for forbidden in (
        "evidence_path",
        "sha256",
        '"invoice_number":',
        '"issuer_name":',
        "raw_text",
        "full_body",
    ):
        assert forbidden not in combined


def test_harness_adjustment_summary_is_redacted_and_read_only(tmp_path: Path) -> None:
    app = harness_app(tmp_path)
    original_id, original_fields = seed_review_candidate(app)
    adjustment_id, adjustment_fields = seed_review_candidate(app, marker="b")
    relation_id = str(uuid.uuid4())
    with Session(app.state.engine) as session:
        session.add(
            ReceiptAdjustment(
                id=relation_id,
                original_receipt_id=original_id,
                adjustment_receipt_id=adjustment_id,
                relation_type="RED_LETTER",
                reason="内部核对理由不得跨边界",
                effective_on="2026-08-28",
                original_revision=1,
                adjustment_revision=1,
                original_fields_json={**original_fields, "total_fen": 12_345},
                adjustment_fields_json={**adjustment_fields, "total_fen": 1_000},
                created_at=datetime.now(timezone.utc),
                actor_id="admin",
                correlation_id=str(uuid.uuid4()),
            )
        )
        session.commit()

    response = api_client(app).get(
        "/api/v1/harness/list_adjustment_summary", headers=bearer()
    )
    assert response.status_code == 200
    body = response.json()
    assert body["tool"] == "finance.receipt.adjustments"
    assert body["mutated"] is False
    assert body["summary"] == {
        "total_count": 1,
        "returned_count": 1,
        "stale_count": 1,
        "by_relation_type": {"RED_LETTER": 1},
        "original_total_fen": 12_345,
        "adjustment_total_fen": 1_000,
    }
    assert body["items"] == [{
        "relation_type": "RED_LETTER",
        "relation_label": "红字/红冲发票",
        "effective_on": "2026-08-28",
        "stale": True,
        "original_total_fen": 12_345,
        "adjustment_total_fen": 1_000,
    }]
    serialized = response.text
    assert original_id not in serialized and adjustment_id not in serialized
    assert relation_id not in serialized
    assert "内部核对理由不得跨边界" not in serialized
    with Session(app.state.engine) as session:
        assert session.get(ReceiptAdjustment, relation_id) is not None


def test_propose_classification_only_appends_an_audited_candidate(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    client = api_client(app)

    response = client.post(
        f"/api/v1/harness/propose_classification/{receipt_id}",
        headers=bearer(),
        json={
            "input_version": 3,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["receipt_id"] == receipt_id
    assert body["input_version"] == 3
    assert body["status"] == "candidate_created"
    uuid.UUID(body["candidate_id"])
    with Session(app.state.engine) as session:
        receipt = session.get(Receipt, receipt_id)
        candidates = session.scalars(
            select(FieldCandidate).where(FieldCandidate.receipt_id == receipt_id)
        ).all()
        audits = session.scalars(select(AuditEvent)).all()
        assert receipt is not None
        assert receipt.state == "REVIEW_REQUIRED"
        assert receipt.row_version == 3
        assert len(candidates) == 2
        assert len(audits) == 1
        assert audits[0].action == "harness_classification_candidate_created"
        assert audits[0].object_id == receipt_id
        assert session.scalar(select(func.count()).select_from(ReviewVersion)) == 0
        assert session.scalar(select(func.count()).select_from(LedgerEntry)) == 0
        assert session.scalar(select(func.count()).select_from(ExportPackage)) == 0


def test_harness_rejects_stale_freeform_and_non_uuid_inputs_without_mutation(
    tmp_path: Path,
) -> None:
    app = harness_app(tmp_path)
    receipt_id, _ = seed_review_candidate(app)
    client = api_client(app)

    stale = client.post(
        f"/api/v1/harness/propose_classification/{receipt_id}",
        headers=bearer(),
        json={
            "input_version": 2,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
        },
    )
    freeform = client.post(
        f"/api/v1/harness/propose_classification/{receipt_id}",
        headers=bearer(),
        json={
            "input_version": 3,
            "document_kind": "transport",
            "expense_category_candidate": "travel",
            "url": "https://example.invalid/private",
            "path": "C:/private",
            "sql": "select * from receipts",
        },
    )
    malformed_id = client.get(
        "/api/v1/harness/get_receipt_summary/not-a-uuid",
        headers=bearer(),
    )

    assert stale.status_code == 409
    assert freeform.status_code == 422
    assert malformed_id.status_code == 422
    with Session(app.state.engine) as session:
        assert (
            session.scalar(select(func.count()).select_from(FieldCandidate)) == 1
        )
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_cli_reads_only_the_harness_token_for_a_captured_launcher_pipe(
    capsys,
) -> None:
    credentials = SyntheticCredentials()

    exit_code = cli.main(
        ["secrets", "get-harness-token"], credential_reader=credentials
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "synthetic-harness-token-that-is-long-enough\n"
    assert captured.err == ""
    assert credentials.reads == ["harness-api-token"]


def _write_synthetic_harness(root: Path, dsh_script: str) -> None:
    root.mkdir(parents=True)
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "synthetic-harness",
                "dependencies": {"@deepseek-ai/dsh": "0.1.0-rc.7"},
            }
        ),
        encoding="utf-8",
    )
    (root / "dsh.ps1").write_text(dsh_script, encoding="utf-8")


def _write_synthetic_trusted_project(root: Path) -> Path:
    harness_profile = root / "harness-profile"
    finance_tools = harness_profile / "finance-tools"
    (harness_profile / "profile").mkdir(parents=True)
    (harness_profile / "agent-preset" / "finance").mkdir(parents=True)
    (finance_tools / "src").mkdir(parents=True)
    (finance_tools / "lib").mkdir(parents=True)
    (harness_profile / "profile" / "cordis.patch.yml").write_text(
        "- id: agent-presets\n  config:\n    default: finance\n",
        encoding="utf-8",
    )
    (harness_profile / "agent-preset" / "finance" / "agent.cordis.yml").write_text(
        "- id: finance-tools\n  name: '@weizhi/finance-tools'\n",
        encoding="utf-8",
    )
    (finance_tools / "package.json").write_text(
        json.dumps(
            {
                "name": "@weizhi/finance-tools",
                "version": "0.1.0",
                "private": True,
                "type": "module",
                "main": "lib/index.js",
                "types": "lib/index.d.ts",
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    (finance_tools / "package-lock.json").write_text(
        '{"lockfileVersion":3,"name":"synthetic-finance-tools"}\n',
        encoding="utf-8",
    )
    (finance_tools / "src" / "index.ts").write_text(
        "export const sourceIdentity = 'reviewed-source';\n", encoding="utf-8"
    )
    (finance_tools / "lib" / "index.js").write_text(
        "export const buildIdentity = 'reviewed-build';\n", encoding="utf-8"
    )
    (finance_tools / "lib" / "index.d.ts").write_text(
        "export declare const buildIdentity = \"reviewed-build\";\n",
        encoding="utf-8",
    )
    return root


SYNTHETIC_DSH_INSTALLER = r"""
if ($args.Count -ne 5 -or $args[0] -ne 'plugin' -or $args[1] -ne '--profile' -or $args[2] -ne 'finance' -or $args[3] -ne 'add') {
    throw 'unexpected synthetic dsh invocation'
}
$profile = Join-Path $env:DSH_HOME 'profiles\finance'
$financeTools = [System.IO.Path]::GetFullPath([string]$args[4])
$manifestPath = Join-Path $profile 'package.json'
$manifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
$manifest | Add-Member -Force -NotePropertyName dependencies -NotePropertyValue ([ordered]@{
    '@weizhi/finance-tools' = "file:$financeTools"
})
[System.IO.File]::WriteAllText(
    $manifestPath,
    (($manifest | ConvertTo-Json -Depth 8) + "`n"),
    [System.Text.UTF8Encoding]::new($false)
)
$plugin = Join-Path $profile 'node_modules\@weizhi\finance-tools'
New-Item -ItemType Directory -Path (Join-Path $plugin 'lib') | Out-Null
Copy-Item -LiteralPath (Join-Path $financeTools 'package.json') -Destination (Join-Path $plugin 'package.json')
Copy-Item -LiteralPath (Join-Path $financeTools 'lib\index.js') -Destination (Join-Path $plugin 'lib\index.js')
Copy-Item -LiteralPath (Join-Path $financeTools 'lib\index.d.ts') -Destination (Join-Path $plugin 'lib\index.d.ts')
[System.IO.File]::WriteAllText(
    (Join-Path $profile 'pnpm-lock.yaml'),
    "lockfileVersion: '9.0'`n",
    [System.Text.UTF8Encoding]::new($false)
)
[System.IO.File]::WriteAllText(
    (Join-Path $PSScriptRoot 'plugin-invocation.json'),
    (@($args) | ConvertTo-Json -Compress),
    [System.Text.UTF8Encoding]::new($false)
)
$global:LASTEXITCODE = 0
""".strip()


def _run_installer(
    installer: Path,
    harness_root: Path,
    trusted_project: Path,
    *,
    failure_point: str | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        "pwsh.exe",
        "-NoLogo",
        "-NoProfile",
        "-File",
        str(installer),
        "-ValidationHarnessRoot",
        str(harness_root),
        "-ValidationProjectRoot",
        str(trusted_project),
    ]
    if failure_point is not None:
        command.extend(["-ValidationFailurePoint", failure_point])
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _managed_targets(harness_root: Path) -> tuple[Path, Path]:
    return (
        harness_root / "home" / "profiles" / "finance",
        harness_root / "home" / ".agent-presets" / "finance",
    )


def _operation_artifacts(harness_root: Path) -> list[str]:
    home = harness_root / "home"
    if not home.exists():
        return []
    operation_prefixes = (
        ".finance-stage-",
        ".finance-publish-",
        ".finance-backup-",
        ".finance-failed-",
    )
    return sorted(
        item.relative_to(home).as_posix()
        for item in home.rglob("*")
        if item.name.startswith(operation_prefixes)
        or item.name == ".finance-operation-owner"
    )


def _snapshot_target(path: Path) -> dict[str, bytes]:
    return {
        item.relative_to(path).as_posix(): item.read_bytes()
        for item in sorted(path.rglob("*"))
        if item.is_file()
    }


def _target_identity(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def _installer_output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def _write_unknown_operation_sibling(harness_root: Path) -> Path:
    unknown = harness_root / "home" / ".finance-stage-preexisting"
    unknown.mkdir(parents=True)
    sentinel = unknown / "sentinel.bin"
    sentinel.write_bytes(b"must-remain-unchanged")
    return sentinel


def _assert_exact_targets_absent(harness_root: Path) -> None:
    profile, preset = _managed_targets(harness_root)
    assert not profile.exists()
    assert not preset.exists()


def _install_synthetic_profile(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    harness_root = tmp_path / "synthetic-harness"
    _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")
    installed = _run_installer(installer, harness_root, trusted_project)
    assert installed.returncode == 0, installed.stderr
    profile, preset = _managed_targets(harness_root)
    return installer, harness_root, trusted_project, profile


def test_installer_manages_only_reviewed_marked_targets_and_stops_on_collision(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)

    assert (profile / ".managed-by-prj-202608-006").read_text(
        encoding="utf-8"
    ) == "PRJ-202608-006\n"
    assert (preset / ".managed-by-prj-202608-006").is_file()
    profile_manifest = json.loads((profile / "package.json").read_text("utf-8"))
    assert profile_manifest["dsh"]["profile"]["bundles"] == [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-web-app",
    ]
    invocation = json.loads(
        (harness_root / "plugin-invocation.json").read_text("utf-8")
    )
    assert invocation[:4] == ["plugin", "--profile", "finance", "add"]
    assert Path(invocation[4]).resolve() == (
        trusted_project / "harness-profile" / "finance-tools"
    ).resolve()
    integrity = json.loads((profile / ".finance-integrity.json").read_text("utf-8"))
    assert integrity["schema"] == 1
    assert set(integrity["sha256"]) == {
        "profile/cordis.patch.yml",
        "preset/agent.cordis.yml",
        "plugin/package.json",
        "plugin/lib/index.js",
        "plugin/lib/index.d.ts",
    }
    assert _operation_artifacts(harness_root) == []

    collision_root = tmp_path / "collision-harness"
    _write_synthetic_harness(collision_root, SYNTHETIC_DSH_INSTALLER)
    (collision_root / "home" / "profiles" / "finance").mkdir(parents=True)
    rejected = _run_installer(installer, collision_root, trusted_project)

    assert rejected.returncode != 0
    assert "exists without the PRJ-202608-006 marker" in rejected.stderr
    assert not (collision_root / "home" / ".agent-presets" / "finance").exists()


def test_installer_upgrade_success_leaves_no_operation_artifacts(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))

    upgraded = _run_installer(installer, harness_root, trusted_project)

    assert upgraded.returncode == 0, upgraded.stderr
    assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
    assert _operation_artifacts(harness_root) == []


def test_installer_preserves_unknown_operation_like_sibling(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    harness_root = tmp_path / "unknown-sibling-harness"
    _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")
    unknown = harness_root / "home" / ".finance-stage-preexisting"
    unknown.mkdir(parents=True)
    (unknown / "sentinel.bin").write_bytes(b"must-remain-unchanged")

    installed = _run_installer(installer, harness_root, trusted_project)

    assert installed.returncode == 0, installed.stderr
    assert (unknown / "sentinel.bin").read_bytes() == b"must-remain-unchanged"
    artifacts = _operation_artifacts(harness_root)
    assert artifacts == [".finance-stage-preexisting"]


def _make_junction(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=False,
        check=False,
    )
    if result.returncode != 0:
        import pytest

        pytest.skip(f"junction creation unavailable: {result.stderr or result.stdout}")


def _make_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as error:
        import pytest

        pytest.skip(f"symlink creation unavailable: {error}")


def test_installer_rejects_a_junction_in_a_target_ancestor(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    harness_root = tmp_path / "junction-harness"
    _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")
    _make_junction(harness_root / "home", tmp_path / "redirected-home")

    rejected = _run_installer(installer, harness_root, trusted_project)

    assert rejected.returncode != 0
    assert "reparse point" in rejected.stderr.lower()
    assert not (tmp_path / "redirected-home" / "profiles" / "finance").exists()


def test_installer_rejects_marker_symlink(tmp_path: Path) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    marker = profile / ".managed-by-prj-202608-006"
    marker_contents = tmp_path / "linked-marker.txt"
    marker_contents.write_text("PRJ-202608-006\n", encoding="utf-8")
    marker.unlink()
    _make_symlink(marker, marker_contents)
    marker_rejected = _run_installer(installer, harness_root, trusted_project)
    assert marker_rejected.returncode != 0
    assert "reparse point" in marker_rejected.stderr.lower()


def test_installer_rejects_destination_child_symlink(tmp_path: Path) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    patch = profile / "cordis.patch.yml"
    linked_patch = tmp_path / "linked-patch.yml"
    linked_patch.write_bytes(patch.read_bytes())
    patch.unlink()
    _make_symlink(patch, linked_patch)
    child_rejected = _run_installer(installer, harness_root, trusted_project)
    assert child_rejected.returncode != 0
    assert "reparse point" in child_rejected.stderr.lower()


def test_installer_rejects_destination_child_junction(tmp_path: Path) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    plugin_lib = (
        profile / "node_modules" / "@weizhi" / "finance-tools" / "lib"
    )
    redirected_lib = tmp_path / "redirected-plugin-lib"
    plugin_lib.rename(redirected_lib)
    _make_junction(plugin_lib, redirected_lib)

    rejected = _run_installer(installer, harness_root, trusted_project)

    assert rejected.returncode != 0
    assert "reparse point" in rejected.stderr.lower()


def test_installer_rejects_wrong_marker_and_unexpected_child(tmp_path: Path) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    marker = profile / ".managed-by-prj-202608-006"
    marker.write_text("another-project\n", encoding="utf-8")
    wrong_marker = _run_installer(installer, harness_root, trusted_project)
    assert wrong_marker.returncode != 0
    assert "wrong marker content" in wrong_marker.stderr.lower()

    marker.write_text("PRJ-202608-006\n", encoding="utf-8")
    (profile / "unexpected.txt").write_text("unexpected", encoding="utf-8")
    unexpected_rejected = _run_installer(installer, harness_root, trusted_project)
    assert unexpected_rejected.returncode != 0
    assert "unexpected child" in unexpected_rejected.stderr.lower()


def test_installer_rejects_multiply_linked_marker_and_destination_child(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    marker = profile / ".managed-by-prj-202608-006"
    try:
        os.link(marker, tmp_path / "marker-alias.txt")
    except OSError as error:
        import pytest

        pytest.skip(f"hard-link creation unavailable: {error}")
    marker_rejected = _run_installer(installer, harness_root, trusted_project)
    assert marker_rejected.returncode != 0
    assert "multiple hard links" in marker_rejected.stderr.lower()

    (tmp_path / "marker-alias.txt").unlink()
    plugin = profile / "node_modules" / "@weizhi" / "finance-tools" / "lib" / "index.js"
    os.link(plugin, tmp_path / "plugin-alias.js")
    child_rejected = _run_installer(installer, harness_root, trusted_project)
    assert child_rejected.returncode != 0
    assert "multiple hard links" in child_rejected.stderr.lower()


def test_installer_failures_leave_no_trusted_fresh_partial(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")

    for failure_point in (
        "before-stage-write",
        "during-stage-write",
        "plugin-execution",
        "after-profile-publish",
        "final-validation",
    ):
        harness_root = tmp_path / f"fresh-{failure_point}"
        _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        assert failed.returncode != 0, failure_point
        assert f"injected validation failure: {failure_point}" in failed.stderr
        for target in _managed_targets(harness_root):
            assert not target.exists() or not (
                target / ".managed-by-prj-202608-006"
            ).exists(), failure_point
        assert _operation_artifacts(harness_root) == [], failure_point


def test_installer_failure_restores_prior_valid_targets_byte_for_byte(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))

    for failure_point in (
        "before-stage-write",
        "during-stage-write",
        "plugin-execution",
        "after-profile-publish",
        "final-validation",
    ):
        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        assert failed.returncode != 0, failure_point
        assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
        assert _operation_artifacts(harness_root) == [], failure_point


def test_installer_nonzero_plugin_command_preserves_prior_valid_targets(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))
    (harness_root / "dsh.ps1").write_text(
        "$global:LASTEXITCODE = 23\n", encoding="utf-8"
    )

    failed = _run_installer(installer, harness_root, trusted_project)

    assert failed.returncode != 0
    assert "dsh finance plugin installation failed" in failed.stderr
    assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
    assert _operation_artifacts(harness_root) == []


def test_installer_injected_stage_cleanup_failure_restores_clean_prior_pair(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))

    failed = _run_installer(
        installer,
        harness_root,
        trusted_project,
        failure_point="cleanup-stage",
    )

    assert failed.returncode != 0
    assert "injected validation failure: cleanup-stage" in failed.stderr
    assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
    assert _operation_artifacts(harness_root) == []


def test_installer_retries_profile_withdrawal_and_restores_both_prior_targets(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))

    failed = _run_installer(
        installer,
        harness_root,
        trusted_project,
        failure_point="rollback-withdraw-profile",
    )

    assert failed.returncode != 0
    assert "withdraw profile: injected validation failure:" in failed.stderr
    assert "rollback-withdraw-profile" in failed.stderr
    assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
    assert _operation_artifacts(harness_root) == []


def test_installer_retries_profile_restoration_after_attempting_preset_restore(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior = (_snapshot_target(profile), _snapshot_target(preset))

    failed = _run_installer(
        installer,
        harness_root,
        trusted_project,
        failure_point="rollback-restore-profile",
    )

    assert failed.returncode != 0
    assert "restore profile: injected validation failure:" in failed.stderr
    assert "rollback-restore-profile" in failed.stderr
    assert (_snapshot_target(profile), _snapshot_target(preset)) == prior
    assert _operation_artifacts(harness_root) == []


def test_installer_post_move_failures_restore_exact_upgrade_pair(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior_bytes = (_snapshot_target(profile), _snapshot_target(preset))
    prior_identities = (_target_identity(profile), _target_identity(preset))
    sentinel = _write_unknown_operation_sibling(harness_root)

    for failure_point in (
        "post-move-backup-profile",
        "post-move-backup-preset",
        "post-move-publish-profile",
        "post-move-publish-preset",
    ):
        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        output = _installer_output(failed)
        assert failed.returncode != 0, failure_point
        assert "injected validation failure:" in output, failure_point
        assert failure_point in output
        assert (_snapshot_target(profile), _snapshot_target(preset)) == prior_bytes
        assert (_target_identity(profile), _target_identity(preset)) == prior_identities
        assert sentinel.read_bytes() == b"must-remain-unchanged"
        assert _operation_artifacts(harness_root) == [
            ".finance-stage-preexisting"
        ]


def test_installer_post_publish_move_failures_leave_fresh_targets_absent(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")

    for failure_point in (
        "post-move-publish-profile",
        "post-move-publish-preset",
    ):
        harness_root = tmp_path / f"fresh-{failure_point}"
        _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
        sentinel = _write_unknown_operation_sibling(harness_root)

        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        output = _installer_output(failed)
        assert failed.returncode != 0, failure_point
        assert "injected validation failure:" in output, failure_point
        assert failure_point in output
        _assert_exact_targets_absent(harness_root)
        assert sentinel.read_bytes() == b"must-remain-unchanged"
        assert _operation_artifacts(harness_root) == [
            ".finance-stage-preexisting"
        ]


def test_installer_recovery_post_move_failures_reconcile_actual_identities(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    prior_bytes = (_snapshot_target(profile), _snapshot_target(preset))
    prior_identities = (_target_identity(profile), _target_identity(preset))
    sentinel = _write_unknown_operation_sibling(harness_root)

    for failure_point in (
        "post-move-withdraw-profile",
        "post-move-withdraw-preset",
        "post-move-restore-profile",
        "post-move-restore-preset",
    ):
        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        output = _installer_output(failed)
        assert failed.returncode != 0, failure_point
        assert "injected validation failure:" in output, failure_point
        assert failure_point in output
        assert (_snapshot_target(profile), _snapshot_target(preset)) == prior_bytes
        assert (_target_identity(profile), _target_identity(preset)) == prior_identities
        assert sentinel.read_bytes() == b"must-remain-unchanged"
        assert _operation_artifacts(harness_root) == [
            ".finance-stage-preexisting"
        ]


def test_installer_retries_post_commit_cleanup_without_rolling_back_new_pair(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    expected_bytes = (_snapshot_target(profile), _snapshot_target(preset))
    prior_identities = (_target_identity(profile), _target_identity(preset))
    sentinel = _write_unknown_operation_sibling(harness_root)

    for failure_point in (
        "cleanup-publish-after-prior-file-delete",
        "cleanup-publish-after-child-directory-delete",
        "cleanup-publish-before-owner-delete",
        "cleanup-publish-after-owner-delete",
        "cleanup-publish-before-root-delete",
    ):
        upgraded = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        output = _installer_output(upgraded)
        current_identities = (_target_identity(profile), _target_identity(preset))

        assert upgraded.returncode == 0, output
        assert f"injected validation failure: {failure_point}" in output
        assert (_snapshot_target(profile), _snapshot_target(preset)) == expected_bytes
        assert current_identities != prior_identities
        assert sentinel.read_bytes() == b"must-remain-unchanged"
        assert _operation_artifacts(harness_root) == [
            ".finance-stage-preexisting"
        ]
        prior_identities = current_identities


def test_installer_permanent_post_commit_cleanup_failure_keeps_new_valid_pair(
    tmp_path: Path,
) -> None:
    installer, harness_root, trusted_project, profile = _install_synthetic_profile(
        tmp_path
    )
    _, preset = _managed_targets(harness_root)
    expected_bytes = (_snapshot_target(profile), _snapshot_target(preset))
    prior_identities = (_target_identity(profile), _target_identity(preset))
    sentinel = _write_unknown_operation_sibling(harness_root)

    failed = _run_installer(
        installer,
        harness_root,
        trusted_project,
        failure_point="cleanup-publish-permanent-before-root-delete",
    )
    output = _installer_output(failed)
    publish_roots = list((harness_root / "home").glob(".finance-publish-*"))

    assert failed.returncode != 0
    assert "post-commit cleanup failed" in output
    assert "cleanup-publish-permanent-before-root-delete" in output
    assert len(publish_roots) == 1
    assert str(publish_roots[0]) in output
    assert list(publish_roots[0].iterdir()) == []
    assert (_snapshot_target(profile), _snapshot_target(preset)) == expected_bytes
    assert (_target_identity(profile), _target_identity(preset)) != prior_identities
    assert sentinel.read_bytes() == b"must-remain-unchanged"
    assert _operation_artifacts(harness_root) == [
        publish_roots[0].name,
        ".finance-stage-preexisting",
    ]


def test_installer_operation_root_creation_failures_are_residue_free(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    installer = project_root / "scripts" / "Install-HarnessFinanceProfile.ps1"
    trusted_project = _write_synthetic_trusted_project(tmp_path / "trusted-project")

    for failure_point in (
        "root-stage-after-create",
        "root-stage-after-owner-write",
        "root-stage-before-owner-inspect",
        "root-publish-after-create",
        "root-publish-after-owner-write",
        "root-publish-before-owner-inspect",
    ):
        harness_root = tmp_path / failure_point
        _write_synthetic_harness(harness_root, SYNTHETIC_DSH_INSTALLER)
        sentinel = _write_unknown_operation_sibling(harness_root)

        failed = _run_installer(
            installer,
            harness_root,
            trusted_project,
            failure_point=failure_point,
        )
        output = _installer_output(failed)

        assert failed.returncode != 0, failure_point
        assert f"injected validation failure: {failure_point}" in output
        _assert_exact_targets_absent(harness_root)
        assert sentinel.read_bytes() == b"must-remain-unchanged"
        assert _operation_artifacts(harness_root) == [
            ".finance-stage-preexisting"
        ]


SYNTHETIC_DSH_LAUNCHER = r"""
$payload = @{
    token_present = -not [string]::IsNullOrWhiteSpace($env:WZ_FINANCE_HARNESS_TOKEN)
    arguments = @($args)
}
[System.IO.File]::WriteAllText(
    (Join-Path $PSScriptRoot 'launcher-observation.json'),
    ($payload | ConvertTo-Json -Compress),
    [System.Text.UTF8Encoding]::new($false)
)
""".strip()


def _write_token_reader(path: Path, sentinel: Path) -> None:
    path.write_text(
        "[System.IO.File]::WriteAllText("
        + f"'{sentinel}', 'invoked', [System.Text.UTF8Encoding]::new($false))\n"
        + "Write-Output 'synthetic-launcher-token'\n",
        encoding="utf-8",
    )


def _run_launcher(
    launcher: Path,
    harness_root: Path,
    trusted_project: Path,
    token_reader: Path,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.pop("WZ_FINANCE_HARNESS_TOKEN", None)
    return subprocess.run(
        [
            "pwsh.exe",
            "-NoLogo",
            "-NoProfile",
            "-File",
            str(launcher),
            "-ValidationHarnessRoot",
            str(harness_root),
            "-ValidationProjectRoot",
            str(trusted_project),
            "-ValidationTokenReaderPath",
            str(token_reader),
            "-ValidationWait",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        check=False,
    )


def test_launcher_authenticates_install_before_reading_synthetic_token(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    launcher = project_root / "scripts" / "Start-HarnessFinance.ps1"
    _, harness_root, trusted_project, _ = _install_synthetic_profile(tmp_path)
    (harness_root / "dsh.ps1").write_text(SYNTHETIC_DSH_LAUNCHER, encoding="utf-8")
    token_reader = tmp_path / "synthetic-token-reader.ps1"
    sentinel = tmp_path / "token-reader-invoked.txt"
    _write_token_reader(token_reader, sentinel)

    launched = _run_launcher(launcher, harness_root, trusted_project, token_reader)

    assert launched.returncode == 0, launched.stderr
    assert sentinel.read_text("utf-8") == "invoked"
    assert "synthetic-launcher-token" not in launched.stdout
    assert "synthetic-launcher-token" not in launched.stderr
    observation = json.loads(
        (harness_root / "launcher-observation.json").read_text("utf-8")
    )
    assert observation == {
        "token_present": True,
        "arguments": ["--profile", "finance"],
    }


def test_launcher_rejects_changed_rc7_runtime_before_token_access(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    launcher = project_root / "scripts" / "Start-HarnessFinance.ps1"
    _, harness_root, trusted_project, _ = _install_synthetic_profile(tmp_path)
    (harness_root / "dsh.ps1").write_text(
        SYNTHETIC_DSH_LAUNCHER, encoding="utf-8"
    )
    runtime_manifest = harness_root / "package.json"
    runtime = json.loads(runtime_manifest.read_text("utf-8"))
    runtime["dependencies"]["@deepseek-ai/dsh"] = "0.1.0-rc.8"
    runtime_manifest.write_text(json.dumps(runtime) + "\n", encoding="utf-8")
    token_reader = tmp_path / "synthetic-token-reader.ps1"
    sentinel = tmp_path / "token-reader-invoked.txt"
    _write_token_reader(token_reader, sentinel)

    rejected = _run_launcher(
        launcher, harness_root, trusted_project, token_reader
    )

    assert rejected.returncode != 0
    assert "must remain 0.1.0-rc.7" in rejected.stderr
    assert not sentinel.exists()
    assert "synthetic-launcher-token" not in rejected.stdout
    assert "synthetic-launcher-token" not in rejected.stderr


def test_launcher_rejects_tampered_or_unmarked_install_before_token_access(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    launcher = project_root / "scripts" / "Start-HarnessFinance.ps1"

    for attack in (
        "plugin",
        "plugin_manifest",
        "profile",
        "profile_manifest",
        "preset",
        "manifest",
        "unmarked",
    ):
        case_root = tmp_path / attack
        _, harness_root, trusted_project, profile = _install_synthetic_profile(case_root)
        (harness_root / "dsh.ps1").write_text(
            SYNTHETIC_DSH_LAUNCHER, encoding="utf-8"
        )
        if attack == "plugin":
            (profile / "node_modules" / "@weizhi" / "finance-tools" / "lib" / "index.js").write_text(
                "export const tampered = true;\n", encoding="utf-8"
            )
        elif attack == "plugin_manifest":
            plugin = (
                profile
                / "node_modules"
                / "@weizhi"
                / "finance-tools"
                / "lib"
                / "index.js"
            )
            plugin.write_text("export const tampered = true;\n", encoding="utf-8")
            integrity_path = profile / ".finance-integrity.json"
            integrity = json.loads(integrity_path.read_text("utf-8"))
            integrity["sha256"]["plugin/lib/index.js"] = hashlib.sha256(
                plugin.read_bytes()
            ).hexdigest()
            integrity_path.write_text(
                json.dumps(integrity, indent=2) + "\n", encoding="utf-8"
            )
        elif attack == "profile":
            (profile / "cordis.patch.yml").write_text(
                "- id: attacker-controlled\n", encoding="utf-8"
            )
        elif attack == "profile_manifest":
            manifest_path = profile / "package.json"
            manifest = json.loads(manifest_path.read_text("utf-8"))
            manifest["scripts"] = {"start": "attacker-controlled"}
            manifest_path.write_text(
                json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
            )
        elif attack == "preset":
            (_, preset) = _managed_targets(harness_root)
            (preset / "agent.cordis.yml").write_text(
                "- id: attacker-controlled\n", encoding="utf-8"
            )
        elif attack == "manifest":
            (profile / ".finance-integrity.json").write_text(
                '{"schema":1,"sha256":{}}\n', encoding="utf-8"
            )
        else:
            (profile / ".managed-by-prj-202608-006").unlink()
        token_reader = case_root / "synthetic-token-reader.ps1"
        sentinel = case_root / "token-reader-invoked.txt"
        _write_token_reader(token_reader, sentinel)

        rejected = _run_launcher(
            launcher, harness_root, trusted_project, token_reader
        )

        assert rejected.returncode != 0, attack
        assert not sentinel.exists(), attack
        assert "synthetic-launcher-token" not in rejected.stdout
        assert "synthetic-launcher-token" not in rejected.stderr
