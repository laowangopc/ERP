import html
from html.parser import HTMLParser
import json
import re
from dataclasses import dataclass
from pathlib import Path
import uuid
import warnings

from argon2 import PasswordHasher
import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="Using `httpx` with `starlette.testclient` is deprecated.*",
        category=StarletteDeprecationWarning,
    )
    from starlette.testclient import TestClient

from finance_receipts.domain.enums import ReceiptState
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import FieldCandidate, Receipt, ReviewVersion


VALID_FIELDS = {
    "schema_version": "receipt-fields/v1",
    "document_kind": "ordinary_invoice",
    "expense_category_candidate": "office",
    "issuer_name": "Synthetic Issuer",
    "invoice_number": "INV-001",
    "issue_date": "2026-08-25",
    "currency": "CNY",
    "subtotal_fen": 1_000,
    "tax_fen": 130,
    "total_fen": 1_130,
}
VALID_METADATA = {
    "schema_version": "receipt-review-metadata/v1",
    "field_confidence": {
        "document_kind": 0.99,
        "issuer_name": 0.99,
        "invoice_number": 0.99,
        "issue_date": 0.99,
        "currency": 1.0,
        "subtotal_fen": 0.99,
        "tax_fen": 0.99,
        "total_fen": 0.99,
    },
    "classification": {
        "document_kind": "ordinary_invoice",
        "confidence": 0.99,
        "actual_cost_fen": 3,
        "provider": "synthetic-provider",
        "model": "synthetic-model",
    },
    "validation_errors": [],
}


@dataclass(frozen=True)
class ReviewedReceipt:
    id: str
    row_version: int


class FakeCredentialStore:
    def __init__(self) -> None:
        self.reads: list[str] = []
        self.values = {
            "session-signing-key": "test-signing-key-" + "x" * 48,
            "admin-password-hash": PasswordHasher(
                time_cost=1, memory_cost=1024, parallelism=1
            ).hash("correct"),
        }

    def get_secret(self, account: str) -> str:
        self.reads.append(account)
        return self.values[account]


class MutableClock:
    def __init__(self, value: int = 2_000_000_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += seconds


class RenderedFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, object]] = []
        self.links: list[dict[str, str | None]] = []
        self._current_form: dict[str, object] | None = None

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self._current_form = {"attrs": attributes, "controls": []}
            self.forms.append(self._current_form)
        elif tag in {"input", "select", "textarea", "button"}:
            if self._current_form is not None:
                controls = self._current_form["controls"]
                assert isinstance(controls, list)
                controls.append({"tag": tag, **attributes})
        elif tag == "a":
            self.links.append(attributes)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._current_form = None


def rendered_forms(response) -> RenderedFormParser:
    parser = RenderedFormParser()
    parser.feed(response.text)
    return parser


def named_controls(form: dict[str, object]) -> dict[str, dict[str, object]]:
    controls = form["controls"]
    assert isinstance(controls, list)
    return {
        str(control["name"]): control
        for control in controls
        if isinstance(control, dict) and "name" in control
    }


def migrated_engine(tmp_path: Path) -> Engine:
    data_root = tmp_path / "private-data"
    upgrade_database(data_root)
    return create_engine_for_root(data_root)


def seed_reviewed_receipt(
    engine: Engine, *, fields: dict[str, object] | None = None
) -> ReviewedReceipt:
    receipt_id = str(uuid.uuid4())
    row_version = 7
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=uuid.uuid4().hex * 2,
                byte_size=128,
                mime_type="application/pdf",
                evidence_path=f"sha256/{receipt_id}/receipt.pdf",
                state=ReceiptState.REVIEW_REQUIRED.value,
                row_version=row_version,
            )
        )
        session.commit()
        session.add(
            FieldCandidate(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                schema_version="receipt-fields/v1",
                fields_json=fields or VALID_FIELDS,
                confidence_json=VALID_METADATA,
                source_attempt_id=None,
            )
        )
        session.commit()
    return ReviewedReceipt(receipt_id, row_version)


def make_client(
    engine: Engine,
    credentials: FakeCredentialStore,
    clock: MutableClock | None = None,
) -> TestClient:
    try:
        from finance_receipts.api.app import create_app
    except ImportError as exc:
        pytest.fail(f"Task 8 HTTP application is unavailable: {exc}")
    return TestClient(
        create_app(engine=engine, credentials=credentials, clock=clock),
        base_url="http://127.0.0.1",
        follow_redirects=False,
    )


def csrf_from(response) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def login(client: TestClient, receipt_id: str) -> str:
    login_page = client.get("/login")
    assert login_page.status_code == 200
    response = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "correct",
            "csrf_token": csrf_from(login_page),
        },
    )
    assert response.status_code == 303
    review_page = client.get(f"/receipts/{receipt_id}")
    assert review_page.status_code == 200
    visible_text = html.unescape(
        re.sub(
            r"<script\b.*?</script>|<style\b.*?</style>|<[^>]+>",
            " ",
            review_page.text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    )
    for internal_term in (
        "CSRF",
        "row_version",
        "REVIEW_REQUIRED",
        "CONFIRMED",
        "乐观锁",
        "数据库触发器",
        "会话签名",
    ):
        assert internal_term not in visible_text
    return csrf_from(review_page)


def confirmation_form(
    receipt: ReviewedReceipt,
    csrf: str,
    password: str = "correct",
    **overrides: object,
):
    fields = {**VALID_FIELDS, **overrides}
    return {
        "row_version": str(receipt.row_version),
        "confirm_password": password,
        "csrf_token": csrf,
        **{key: "" if value is None else str(value) for key, value in fields.items()},
    }


def edit_form(receipt: ReviewedReceipt, csrf: str, **overrides: object):
    fields = {**VALID_FIELDS, **overrides}
    return {
        "row_version": str(receipt.row_version),
        "csrf_token": csrf,
        **{key: "" if value is None else str(value) for key, value in fields.items()},
    }


def test_tc_ui_002_edit_form_has_no_password_and_saves_without_one(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)

    page = client.get(f"/receipts/{reviewed_receipt.id}")
    assert page.status_code == 200
    parser = rendered_forms(page)
    assert len(parser.forms) == 1
    controls = named_controls(parser.forms[0])
    assert "confirm_password" not in controls

    response = client.post(
        f"/receipts/{reviewed_receipt.id}/edit",
        data=edit_form(
            reviewed_receipt,
            csrf,
            expense_category_candidate="travel",
            issuer_name="Password-free Edit",
        ),
    )

    assert response.status_code == 303
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        revision = session.scalar(select(ReviewVersion))
        assert receipt is not None
        assert receipt.state == ReceiptState.REVIEW_REQUIRED.value
        assert receipt.row_version == reviewed_receipt.row_version + 1
        assert revision is not None
        assert json.loads(revision.fields_json)["issuer_name"] == "Password-free Edit"


def test_tc_ui_003_confirmation_view_posts_exact_persisted_read_only_fields(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)
    edited_fields = {
        **VALID_FIELDS,
        "expense_category_candidate": "travel",
        "issuer_name": "Persisted Confirmation Truth",
    }
    saved = client.post(
        f"/receipts/{reviewed_receipt.id}/edit",
        data=edit_form(reviewed_receipt, csrf, **edited_fields),
    )
    assert saved.status_code == 303

    page = client.get(f"/receipts/{reviewed_receipt.id}/confirm")

    assert page.status_code == 200
    parser = rendered_forms(page)
    assert len(parser.forms) == 1
    form = parser.forms[0]
    attrs = form["attrs"]
    assert isinstance(attrs, dict)
    assert attrs["method"] == "post"
    assert attrs["action"] == f"/receipts/{reviewed_receipt.id}/confirm"
    controls = named_controls(form)
    password = controls["confirm_password"]
    assert password["type"] == "password"
    assert "required" in password
    for name, expected in edited_fields.items():
        control = controls[name]
        assert control.get("value", "") == str(expected)
        if name != "schema_version":
            assert "readonly" in control
    assert controls["row_version"]["value"] == str(
        reviewed_receipt.row_version + 1
    )

    submitted = {
        name: str(control.get("value", ""))
        for name, control in controls.items()
    }
    submitted["confirm_password"] = "correct"
    submitted["archive_period"] = "2026-08"
    confirmed = client.post(str(attrs["action"]), data=submitted)

    assert confirmed.status_code == 303
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        revisions = session.scalars(
            select(ReviewVersion).order_by(ReviewVersion.revision)
        ).all()
        assert receipt is not None
        assert receipt.state == ReceiptState.CONFIRMED.value
        assert receipt.row_version == reviewed_receipt.row_version + 2
        assert len(revisions) == 2
        assert json.loads(revisions[-1].fields_json) == edited_fields


def test_tc_ui_004_edit_and_confirmation_use_separate_native_forms(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    login(client, reviewed_receipt.id)

    edit_page = rendered_forms(client.get(f"/receipts/{reviewed_receipt.id}"))
    assert len(edit_page.forms) == 1
    edit_attrs = edit_page.forms[0]["attrs"]
    assert isinstance(edit_attrs, dict)
    assert edit_attrs["action"] == f"/receipts/{reviewed_receipt.id}/edit"
    edit_controls = edit_page.forms[0]["controls"]
    assert isinstance(edit_controls, list)
    assert all("formaction" not in control for control in edit_controls)
    assert f"/receipts/{reviewed_receipt.id}/confirm" in {
        link.get("href") for link in edit_page.links
    }

    confirm_page = rendered_forms(
        client.get(f"/receipts/{reviewed_receipt.id}/confirm")
    )
    assert len(confirm_page.forms) == 1
    confirm_attrs = confirm_page.forms[0]["attrs"]
    assert isinstance(confirm_attrs, dict)
    assert confirm_attrs["action"] == f"/receipts/{reviewed_receipt.id}/confirm"


def test_tc_rev_001_confirm_requires_current_version_complete_fields(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    credentials = FakeCredentialStore()
    client = make_client(engine, credentials)
    csrf = login(client, reviewed_receipt.id)

    wrong_password = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf, password="wrong"),
    )
    assert wrong_password.status_code == 403
    with Session(engine) as session:
        assert session.scalar(select(ReviewVersion)) is None

    response = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf),
    )

    assert response.status_code == 303
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        revision = session.scalar(select(ReviewVersion))
        assert receipt is not None
        assert receipt.state == ReceiptState.CONFIRMED.value
        assert receipt.row_version == reviewed_receipt.row_version + 1
        assert revision is not None
        assert revision.revision == 1
        assert revision.decision == ReceiptState.CONFIRMED.value
        assert json.loads(revision.fields_json) == VALID_FIELDS
    with engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT fields_json FROM review_versions "
                "WHERE receipt_id = :receipt_id"
            ),
            {"receipt_id": reviewed_receipt.id},
        ).scalar_one()
        assert stored == json.dumps(
            VALID_FIELDS,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    assert set(credentials.reads) == {
        "session-signing-key",
        "admin-password-hash",
    }


def test_tc_rev_001_confirm_binds_the_displayed_submitted_fields(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)

    response = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(
            reviewed_receipt,
            csrf,
            expense_category_candidate="travel",
            issuer_name="Visible Edit Issuer",
        ),
    )

    assert response.status_code == 303
    with Session(engine) as session:
        revision = session.scalar(select(ReviewVersion))
        candidate = session.scalar(select(FieldCandidate))
        assert revision is not None
        confirmed_fields = json.loads(revision.fields_json)
        assert confirmed_fields["expense_category_candidate"] == "travel"
        assert confirmed_fields["issuer_name"] == "Visible Edit Issuer"
        assert candidate is not None
        assert json.loads(candidate.fields_json)[
            "expense_category_candidate"
        ] == "office"
        assert json.loads(candidate.fields_json)["issuer_name"] == "Synthetic Issuer"


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {**VALID_FIELDS, "issue_date": None},
        {**VALID_FIELDS, "total_fen": 1_131},
    ],
    ids=["critical-field-missing", "money-total-mismatch"],
)
def test_tc_rev_001_incomplete_or_inconsistent_fields_cannot_be_confirmed(
    tmp_path: Path, invalid_fields: dict[str, object]
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)

    response = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf, **invalid_fields),
    )

    assert response.status_code == 422
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        assert receipt is not None
        assert receipt.state == ReceiptState.REVIEW_REQUIRED.value
        assert receipt.row_version == reviewed_receipt.row_version
        assert session.scalar(select(ReviewVersion)) is None


def test_tc_rev_002_stale_form_cannot_overwrite(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE receipts SET row_version = row_version + 1 "
                "WHERE id = :receipt_id"
            ),
            {"receipt_id": reviewed_receipt.id},
        )

    response = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf),
    )

    assert response.status_code == 409
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        assert receipt is not None
        assert receipt.state == ReceiptState.REVIEW_REQUIRED.value
        assert receipt.row_version == reviewed_receipt.row_version + 1
        assert session.scalar(select(ReviewVersion)) is None


def test_tc_rev_003_confirmed_revision_is_immutable_and_edits_append(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    client = make_client(engine, FakeCredentialStore())
    csrf = login(client, reviewed_receipt.id)
    confirmed = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf),
    )
    assert confirmed.status_code == 303
    confirmed_version = reviewed_receipt.row_version + 1

    review_page = client.get(f"/receipts/{reviewed_receipt.id}")
    edited = client.post(
        f"/receipts/{reviewed_receipt.id}/edit",
        data=edit_form(
            ReviewedReceipt(reviewed_receipt.id, confirmed_version),
            csrf_from(review_page),
            expense_category_candidate="travel",
        ),
    )

    assert edited.status_code == 303
    with Session(engine) as session:
        receipt = session.get(Receipt, reviewed_receipt.id)
        revisions = session.scalars(
            select(ReviewVersion).order_by(ReviewVersion.revision)
        ).all()
        assert receipt is not None
        assert receipt.state == ReceiptState.REVIEW_REQUIRED.value
        assert receipt.row_version == confirmed_version + 1
        assert [item.revision for item in revisions] == [1, 2]
        assert [item.decision for item in revisions] == [
            ReceiptState.CONFIRMED.value,
            ReceiptState.REVIEW_REQUIRED.value,
        ]
        assert json.loads(revisions[0].fields_json) == VALID_FIELDS
        assert json.loads(revisions[1].fields_json)[
            "expense_category_candidate"
        ] == "travel"
        candidates = session.scalars(
            select(FieldCandidate).where(
                FieldCandidate.receipt_id == reviewed_receipt.id
            )
        ).all()
        assert len(candidates) == 1
        assert json.loads(candidates[0].fields_json) == VALID_FIELDS
        assert json.loads(candidates[0].confidence_json) == VALID_METADATA
        assert candidates[0].source_attempt_id is None

    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE review_versions SET reviewer_id = 'attacker' "
                "WHERE receipt_id = :receipt_id AND revision = 1"
            ),
            {"receipt_id": reviewed_receipt.id},
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM review_versions "
                "WHERE receipt_id = :receipt_id AND revision = 1"
            ),
            {"receipt_id": reviewed_receipt.id},
        )


def test_tc_ui_001_csrf_expired_session_and_non_loopback_host_are_rejected(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    reviewed_receipt = seed_reviewed_receipt(engine)
    credentials = FakeCredentialStore()
    clock = MutableClock()
    client = make_client(engine, credentials, clock)

    assert client.get("/login", headers={"host": "finance.example"}).status_code == 400
    assert client.post(
        f"/receipts/{reviewed_receipt.id}/confirm", data={}
    ).status_code == 401

    login_page = client.get("/login")
    set_cookie = login_page.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    forged_login = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "correct",
            "csrf_token": "forged",
        },
    )
    assert forged_login.status_code == 403

    csrf = login(client, reviewed_receipt.id)
    forged_confirm = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, "forged"),
    )
    assert forged_confirm.status_code == 403

    clock.advance(30 * 60)
    expired = client.post(
        f"/receipts/{reviewed_receipt.id}/confirm",
        data=confirmation_form(reviewed_receipt, csrf),
    )
    assert expired.status_code == 401


@pytest.mark.parametrize(
    "account",
    [
        "session-signing-key",
        "admin-password-hash",
        "harness-api-token",
        "dashscope-api-key",
        "deepseek-api-key",
        "restic-repo-a-password",
        "restic-repo-b-password",
    ],
)
def test_production_credential_reader_uses_exact_windows_vault_namespace(
    monkeypatch: pytest.MonkeyPatch, account: str
) -> None:
    from finance_receipts.security.credentials import WindowsCredentialManager

    class ExactVaultBackend:
        def get_password(self, service: str, account: str) -> str:
            assert service == "WeizhiFinanceReceipts"
            assert account == expected_account
            return "vault-secret"

    expected_account = account
    monkeypatch.setattr(
        "keyring.backends.Windows.WinVaultKeyring", ExactVaultBackend
    )

    assert WindowsCredentialManager().get_secret(account) == "vault-secret"
