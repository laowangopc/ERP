from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Lock
from time import sleep

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from finance_receipts.config import Settings
from finance_receipts.persistence import database as database_module
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import (
    FieldCandidate,
    LedgerEntry,
    Receipt,
    ReceiptSource,
)


EXPECTED = {
    "receipt_sources",
    "receipts",
    "ocr_attempts",
    "field_candidates",
    "review_versions",
    "ledger_entries",
    "jobs",
    "audit_events",
    "provider_usage",
    "export_packages",
    "export_package_items",
    "backup_runs",
    "receipt_adjustments",
}

EXPECTED_COLUMNS = {
    "receipt_sources": {
        "id",
        "channel",
        "source_name",
        "source_fingerprint",
        "state",
        "discovered_at",
        "duplicate_of_receipt_id",
        "receipt_id",
    },
    "receipts": {
        "id",
        "sha256",
        "byte_size",
        "mime_type",
        "evidence_path",
        "state",
        "row_version",
    },
    "ocr_attempts": {
        "id",
        "receipt_id",
        "provider",
        "model",
        "request_fingerprint",
        "status",
        "raw_response_path",
        "cost_fen",
    },
    "field_candidates": {
        "id",
        "receipt_id",
        "schema_version",
        "fields_json",
        "confidence_json",
        "source_attempt_id",
    },
    "review_versions": {
        "id",
        "receipt_id",
        "revision",
        "fields_json",
        "decision",
        "reviewed_at",
        "reviewer_id",
    },
    "ledger_entries": {
        "id",
        "receipt_id",
        "confirmed_revision",
        "period",
        "document_kind",
        "amounts_json",
    },
    "jobs": {
        "id",
        "idempotency_key",
        "operation",
        "status",
        "attempt",
        "next_run_at",
        "lease_owner",
        "lease_until",
    },
    "audit_events": {
        "id",
        "occurred_at",
        "actor_type",
        "actor_id",
        "action",
        "object_type",
        "object_id",
        "before_version",
        "after_version",
        "result",
        "correlation_id",
        "prev_hash",
        "event_hash",
    },
    "provider_usage": {
        "id",
        "provider",
        "model",
        "reserved_fen",
        "actual_fen",
        "status",
        "correlation_id",
    },
    "export_packages": {
        "id",
        "period",
        "created_at",
        "manifest_sha256",
        "status",
        "path",
    },
    "export_package_items": {
        "package_id",
        "receipt_id",
        "confirmed_revision",
        "original_sha256",
    },
    "backup_runs": {
        "id",
        "repository_id",
        "snapshot_id",
        "started_at",
        "finished_at",
        "verification_status",
    },
    "receipt_adjustments": {
        "id",
        "original_receipt_id",
        "adjustment_receipt_id",
        "relation_type",
        "reason",
        "effective_on",
        "original_revision",
        "adjustment_revision",
        "original_fields_json",
        "adjustment_fields_json",
        "created_at",
        "actor_id",
        "correlation_id",
    },
}

NULLABLE_COLUMNS = {
    ("receipt_sources", "duplicate_of_receipt_id"),
    ("receipt_sources", "receipt_id"),
    ("ocr_attempts", "raw_response_path"),
    ("field_candidates", "source_attempt_id"),
    ("jobs", "next_run_at"),
    ("jobs", "lease_owner"),
    ("jobs", "lease_until"),
    ("audit_events", "actor_id"),
    ("audit_events", "before_version"),
    ("audit_events", "after_version"),
    ("audit_events", "prev_hash"),
    ("backup_runs", "snapshot_id"),
    ("backup_runs", "finished_at"),
}

EXPECTED_FOREIGN_KEYS = {
    "receipt_sources": {
        (("duplicate_of_receipt_id",), "receipts", ("id",)),
        (("receipt_id",), "receipts", ("id",)),
    },
    "ocr_attempts": {(("receipt_id",), "receipts", ("id",))},
    "field_candidates": {
        (("receipt_id",), "receipts", ("id",)),
        (("source_attempt_id",), "ocr_attempts", ("id",)),
    },
    "review_versions": {(("receipt_id",), "receipts", ("id",))},
    "ledger_entries": {
        (
            ("receipt_id", "confirmed_revision"),
            "review_versions",
            ("receipt_id", "revision"),
        )
    },
    "export_package_items": {
        (("package_id",), "export_packages", ("id",)),
        (
            ("receipt_id", "confirmed_revision"),
            "review_versions",
            ("receipt_id", "revision"),
        ),
    },
    "receipt_adjustments": {
        (("original_receipt_id",), "receipts", ("id",)),
        (("adjustment_receipt_id",), "receipts", ("id",)),
    },
}

INVALID_CONTROLLED_PATHS = [
    "",
    ".",
    "./evidence/file.pdf",
    "../evidence/file.pdf",
    "evidence/../file.pdf",
    "evidence/..",
    "C:/evidence/file.pdf",
    r"\\server\share\file.pdf",
    "/rooted/file.pdf",
    r"evidence\file.pdf",
    "\tevidence/file.pdf",
    "evidence/file.pdf\t",
    "\nevidence/file.pdf",
    "evidence/file.pdf\n",
    "safe\x00tail",
]

CONTROLLED_PATH_CHECKS = {
    "receipts": ("ck_receipt_evidence_path_controlled", "evidence_path"),
    "ocr_attempts": ("ck_ocr_raw_response_path_controlled", "raw_response_path"),
    "export_packages": ("ck_export_package_path_controlled", "path"),
}

EXPECTED_PYTHON_312_STRIP_CODEPOINTS = (
    9,
    10,
    11,
    12,
    13,
    28,
    29,
    30,
    31,
    32,
    133,
    160,
    5760,
    8192,
    8193,
    8194,
    8195,
    8196,
    8197,
    8198,
    8199,
    8200,
    8201,
    8202,
    8232,
    8233,
    8239,
    8287,
    12288,
)


def migrated_engine(tmp_path: Path) -> Engine:
    upgrade_database(tmp_path)
    return create_engine_for_root(tmp_path)


def insert_receipt(engine: Engine, *, receipt_id: str = "receipt-1") -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO receipts
                    (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
                VALUES
                    (:id, :sha256, 123, 'application/pdf', 'sha256/aa/evidence',
                     'REVIEW_REQUIRED', 1)
                """
            ),
            {"id": receipt_id, "sha256": "a" * 64},
        )


def insert_confirmed_review(engine: Engine) -> None:
    insert_receipt(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO review_versions
                    (id, receipt_id, revision, fields_json, decision,
                     reviewed_at, reviewer_id)
                VALUES
                    ('review-1', 'receipt-1', 1, '{}', 'CONFIRMED',
                     '2026-08-22T00:00:00.000000Z', 'user-1')
                """
            )
        )


def insert_export_package(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO export_packages
                    (id, period, created_at, manifest_sha256, status, path)
                VALUES
                    ('package-1', '2026-08', '2026-08-22T00:00:00.000000Z',
                     :manifest_sha256, 'READY', 'exports/2026-08/package.zip')
                """
            ),
            {"manifest_sha256": "b" * 64},
        )


def test_engine_does_not_create_schema_without_migration(tmp_path: Path) -> None:
    engine = create_engine_for_root(tmp_path)

    assert inspect(engine).get_table_names() == []


def test_schema_and_sqlite_safety_pragmas(tmp_path: Path) -> None:
    # Preserve the frozen 0001 schema contract independently of current head.
    from alembic import command
    from alembic.config import Config
    from finance_receipts.persistence.migrations import APP_ROOT
    config = Config(str(APP_ROOT / "alembic.ini"))
    config.attributes["data_root"] = tmp_path
    command.upgrade(config, "0001")
    engine = create_engine_for_root(tmp_path)

    inspector = inspect(engine)
    expected_0001 = EXPECTED - {"receipt_adjustments"}
    expected_columns_0001 = {
        table: columns
        for table, columns in EXPECTED_COLUMNS.items()
        if table != "receipt_adjustments"
    }
    expected_foreign_keys_0001 = {
        table: foreign_keys
        for table, foreign_keys in EXPECTED_FOREIGN_KEYS.items()
        if table != "receipt_adjustments"
    }
    assert set(inspector.get_table_names()) == expected_0001 | {"alembic_version"}
    assert {
        table: {column["name"] for column in inspector.get_columns(table)}
        for table in expected_0001
    } == expected_columns_0001
    for table in expected_0001:
        for column in inspector.get_columns(table):
            key = (table, column["name"])
            assert column["nullable"] is (key in NULLABLE_COLUMNS), key
            assert column["default"] is None, key

    for table, expected in expected_foreign_keys_0001.items():
        actual = {
            (
                tuple(foreign_key["constrained_columns"]),
                foreign_key["referred_table"],
                tuple(foreign_key["referred_columns"]),
            )
            for foreign_key in inspector.get_foreign_keys(table)
        }
        assert actual == expected, table
        assert all(
            foreign_key["options"].get("ondelete") is None
            for foreign_key in inspector.get_foreign_keys(table)
        ), table
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar_one() == 5_000


def test_engine_is_singleton_per_absolute_data_root(tmp_path: Path) -> None:
    assert create_engine_for_root(tmp_path) is create_engine_for_root(tmp_path.resolve())


def test_migration_controlled_path_checks_cover_whitespace_and_nul(
    tmp_path: Path,
) -> None:
    inspector = inspect(migrated_engine(tmp_path))
    codepoints = ",".join(
        str(codepoint) for codepoint in EXPECTED_PYTHON_312_STRIP_CODEPOINTS
    )

    for table, (constraint_name, column) in CONTROLLED_PATH_CHECKS.items():
        checks = {
            constraint["name"]: constraint["sqltext"]
            for constraint in inspector.get_check_constraints(table)
        }
        assert constraint_name in checks, table
        definition = "".join(checks[constraint_name].lower().split())
        assert f"instr({column},char(0))=0" in definition, table
        expected_trim = f"{column}=trim({column},char({codepoints}))"
        assert expected_trim in definition, table


def test_concurrent_engine_cache_miss_returns_one_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_create_engine = database_module.create_engine
    call_count = 0
    count_lock = Lock()
    start = Barrier(8)

    def slow_create_engine(*args: object, **kwargs: object) -> Engine:
        nonlocal call_count
        with count_lock:
            call_count += 1
        sleep(0.05)
        return real_create_engine(*args, **kwargs)

    monkeypatch.setattr(database_module, "create_engine", slow_create_engine)

    def get_engine() -> Engine:
        start.wait()
        return create_engine_for_root(tmp_path)

    with ThreadPoolExecutor(max_workers=8) as executor:
        engines = list(executor.map(lambda _: get_engine(), range(8)))

    try:
        assert call_count == 1
        assert len({id(engine) for engine in engines}) == 1
    finally:
        for engine in {id(item): item for item in engines}.values():
            engine.dispose()


def test_settings_reject_relative_data_root() -> None:
    with pytest.raises(ValidationError, match="WZ_FINANCE_DATA_ROOT must be absolute"):
        Settings(data_root=Path("relative-data"))


def test_receipt_content_identity_is_unique(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO receipts
                    (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
                VALUES
                    ('receipt-2', :sha256, 123, 'application/pdf',
                     'sha256/aa/duplicate', 'REVIEW_REQUIRED', 1)
                """
            ),
            {"sha256": "a" * 64},
        )


def test_receipt_source_fingerprint_is_unique(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO receipt_sources
                    (id, channel, source_name, source_fingerprint, state,
                     discovered_at)
                VALUES
                    ('source-1', 'inbox', 'first.pdf', :fingerprint, 'RECEIVED',
                     '2026-08-22T00:00:00.000000Z')
                """
            ),
            {"fingerprint": "f" * 64},
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO receipt_sources
                    (id, channel, source_name, source_fingerprint, state,
                     discovered_at)
                VALUES
                    ('source-2', 'inbox', 'second.pdf', :fingerprint, 'RECEIVED',
                     '2026-08-22T00:01:00.000000Z')
                """
            ),
            {"fingerprint": "f" * 64},
        )


def test_job_idempotency_key_is_unique(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO jobs
                    (id, idempotency_key, operation, status, attempt)
                VALUES ('job-1', 'receipt-1:ocr:v1:qwen', 'OCR', 'PENDING', 0)
                """
            )
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO jobs
                    (id, idempotency_key, operation, status, attempt)
                VALUES ('job-2', 'receipt-1:ocr:v1:qwen', 'OCR', 'PENDING', 0)
                """
            )
        )


def test_review_revision_is_unique_and_receipt_cannot_cascade_delete(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO review_versions
                    (id, receipt_id, revision, fields_json, decision,
                     reviewed_at, reviewer_id)
                VALUES
                    ('review-1', 'receipt-1', 1, '{}', 'CONFIRMED',
                     '2026-08-22T00:00:00.000000Z', 'user-1')
                """
            )
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO review_versions
                    (id, receipt_id, revision, fields_json, decision,
                     reviewed_at, reviewer_id)
                VALUES
                    ('review-2', 'receipt-1', 1, '{}', 'CONFIRMED',
                     '2026-08-22T00:01:00.000000Z', 'user-1')
                """
            )
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("DELETE FROM receipts WHERE id = 'receipt-1'"))


def test_confirmed_review_rows_are_immutable_from_initial_migration(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO review_versions
                    (id, receipt_id, revision, fields_json, decision,
                     reviewed_at, reviewer_id)
                VALUES
                    ('review-2', 'receipt-1', 2, '{}', 'REVIEW_REQUIRED',
                     '2026-08-22T00:01:00.000000Z', 'user-1')
                """
            )
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE review_versions SET reviewer_id='attacker' "
                "WHERE id='review-1'"
            )
        )
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("DELETE FROM review_versions WHERE id='review-1'"))

    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE review_versions SET reviewer_id='user-2' "
                "WHERE id='review-2'"
            )
        )
        conn.execute(text("DELETE FROM review_versions WHERE id='review-2'"))
        trigger_names = set(
            conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='trigger' AND tbl_name='review_versions'"
                )
            ).scalars()
        )
    assert trigger_names == {
        "trg_review_versions_confirmed_no_update",
        "trg_review_versions_confirmed_no_delete",
    }


def test_ledger_requires_existing_confirmed_review_revision(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO ledger_entries
                    (id, receipt_id, confirmed_revision, period, document_kind,
                     amounts_json)
                VALUES
                    ('ledger-1', 'receipt-1', 2, '2026-08', 'ordinary_invoice', '{}')
                """
            )
        )


def test_ledger_reference_prevents_confirmed_review_delete(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO ledger_entries
                    (id, receipt_id, confirmed_revision, period, document_kind,
                     amounts_json)
                VALUES
                    ('ledger-1', 'receipt-1', 1, '2026-08', 'ordinary_invoice', '{}')
                """
            )
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("DELETE FROM review_versions WHERE id = 'review-1'"))


def test_export_item_requires_existing_confirmed_review_revision(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)
    insert_export_package(engine)

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO export_package_items
                    (package_id, receipt_id, confirmed_revision, original_sha256)
                VALUES ('package-1', 'receipt-1', 2, :original_sha256)
                """
            ),
            {"original_sha256": "a" * 64},
        )


def test_export_item_reference_prevents_confirmed_review_delete(
    tmp_path: Path,
) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)
    insert_export_package(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO export_package_items
                    (package_id, receipt_id, confirmed_revision, original_sha256)
                VALUES ('package-1', 'receipt-1', 1, :original_sha256)
                """
            ),
            {"original_sha256": "a" * 64},
        )

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("DELETE FROM review_versions WHERE id = 'review-1'"))


def test_illegal_foreign_key_is_rejected(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO receipt_sources
                    (id, channel, source_name, source_fingerprint, state,
                     discovered_at, receipt_id)
                VALUES
                    ('source-1', 'inbox', 'missing.pdf', :fingerprint, 'RECEIVED',
                     '2026-08-22T00:00:00.000000Z', 'missing-receipt')
                """
            ),
            {"fingerprint": "f" * 64},
        )


def test_json_is_stored_as_canonical_utf8_text(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)
    with Session(engine) as session:
        session.add(
            FieldCandidate(
                id="candidate-1",
                receipt_id="receipt-1",
                schema_version="receipt-fields/v1",
                fields_json=' { "键": "值", "b": 1 } ',
                confidence_json='{"total_fen": 0.95}',
                source_attempt_id=None,
            )
        )
        session.commit()

    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT fields_json FROM field_candidates WHERE id='candidate-1'")
        ).scalar_one() == '{"b":1,"键":"值"}'


@pytest.mark.parametrize("invalid_json", ["1", "[]", "null"])
def test_json_object_columns_reject_non_objects(
    tmp_path: Path, invalid_json: str
) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)
    with Session(engine) as session:
        session.add(
            FieldCandidate(
                id="candidate-1",
                receipt_id="receipt-1",
                schema_version="receipt-fields/v1",
                fields_json=invalid_json,
                confidence_json="{}",
                source_attempt_id=None,
            )
        )
        with pytest.raises(StatementError):
            session.commit()


@pytest.mark.parametrize("invalid_json", ['{"value": NaN}', '{"value": Infinity}'])
def test_json_object_columns_reject_nonfinite_numbers(
    tmp_path: Path, invalid_json: str
) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)
    with Session(engine) as session:
        session.add(
            FieldCandidate(
                id="candidate-1",
                receipt_id="receipt-1",
                schema_version="receipt-fields/v1",
                fields_json=invalid_json,
                confidence_json="{}",
                source_attempt_id=None,
            )
        )
        with pytest.raises(StatementError):
            session.commit()


@pytest.mark.parametrize(
    "invalid_amounts",
    ['{"total_fen": 1.5}', '{"total_fen": true}', '{"nested": {"tax_fen": 2.5}}'],
)
def test_amounts_json_rejects_non_integer_fen_values(
    tmp_path: Path, invalid_amounts: str
) -> None:
    engine = migrated_engine(tmp_path)
    insert_confirmed_review(engine)
    with Session(engine) as session:
        session.add(
            LedgerEntry(
                id="ledger-1",
                receipt_id="receipt-1",
                confirmed_revision=1,
                period="2026-08",
                document_kind="ordinary_invoice",
                amounts_json=invalid_amounts,
            )
        )
        with pytest.raises(StatementError):
            session.commit()


@pytest.mark.parametrize(
    "target",
    ["field_candidates.fields_json", "field_candidates.confidence_json", "review_versions.fields_json", "ledger_entries.amounts_json"],
)
def test_database_rejects_non_object_json_without_orm(
    tmp_path: Path, target: str
) -> None:
    engine = migrated_engine(tmp_path)
    insert_receipt(engine)

    if target == "field_candidates.fields_json":
        statement = """
            INSERT INTO field_candidates
                (id, receipt_id, schema_version, fields_json, confidence_json)
            VALUES ('candidate-1', 'receipt-1', 'receipt-fields/v1', '[]', '{}')
        """
    elif target == "field_candidates.confidence_json":
        statement = """
            INSERT INTO field_candidates
                (id, receipt_id, schema_version, fields_json, confidence_json)
            VALUES ('candidate-1', 'receipt-1', 'receipt-fields/v1', '{}', 'null')
        """
    elif target == "review_versions.fields_json":
        statement = """
            INSERT INTO review_versions
                (id, receipt_id, revision, fields_json, decision, reviewed_at,
                 reviewer_id)
            VALUES ('review-1', 'receipt-1', 1, '1', 'CONFIRMED',
                    '2026-08-22T00:00:00.000000Z', 'user-1')
        """
    else:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO review_versions
                        (id, receipt_id, revision, fields_json, decision,
                         reviewed_at, reviewer_id)
                    VALUES ('review-1', 'receipt-1', 1, '{}', 'CONFIRMED',
                            '2026-08-22T00:00:00.000000Z', 'user-1')
                    """
                )
            )
        statement = """
            INSERT INTO ledger_entries
                (id, receipt_id, confirmed_revision, period, document_kind,
                 amounts_json)
            VALUES ('ledger-1', 'receipt-1', 1, '2026-08',
                    'ordinary_invoice', '[]')
        """

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text(statement))


@pytest.mark.parametrize("invalid_path", INVALID_CONTROLLED_PATHS)
def test_orm_rejects_non_controlled_relative_paths(
    tmp_path: Path, invalid_path: str
) -> None:
    engine = migrated_engine(tmp_path)
    with Session(engine) as session:
        session.add(
            Receipt(
                id="receipt-1",
                sha256="a" * 64,
                byte_size=123,
                mime_type="application/pdf",
                evidence_path=invalid_path,
                state="REVIEW_REQUIRED",
                row_version=1,
            )
        )
        with pytest.raises(StatementError):
            session.commit()


@pytest.mark.parametrize(
    "target", ["receipts.evidence_path", "ocr_attempts.raw_response_path", "export_packages.path"]
)
@pytest.mark.parametrize("invalid_path", INVALID_CONTROLLED_PATHS)
def test_database_rejects_non_controlled_paths_without_orm(
    tmp_path: Path, target: str, invalid_path: str
) -> None:
    engine = migrated_engine(tmp_path)

    if target == "receipts.evidence_path":
        statement = """
            INSERT INTO receipts
                (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
            VALUES ('receipt-1', :sha256, 123, 'application/pdf', :path,
                    'REVIEW_REQUIRED', 1)
        """
        parameters = {"sha256": "a" * 64, "path": invalid_path}
    elif target == "ocr_attempts.raw_response_path":
        insert_receipt(engine)
        statement = """
            INSERT INTO ocr_attempts
                (id, receipt_id, provider, model, request_fingerprint, status,
                 raw_response_path, cost_fen)
            VALUES ('attempt-1', 'receipt-1', 'provider', 'model', :fingerprint,
                    'SUCCEEDED', :path, 0)
        """
        parameters = {"fingerprint": "c" * 64, "path": invalid_path}
    else:
        statement = """
            INSERT INTO export_packages
                (id, period, created_at, manifest_sha256, status, path)
            VALUES ('package-1', '2026-08', '2026-08-22T00:00:00.000000Z',
                    :manifest_sha256, 'READY', :path)
        """
        parameters = {"manifest_sha256": "b" * 64, "path": invalid_path}

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text(statement), parameters)


def test_controlled_relative_path_round_trips_without_rewriting(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    with Session(engine) as session:
        session.add(
            Receipt(
                id="receipt-1",
                sha256="a" * 64,
                byte_size=123,
                mime_type="application/pdf",
                evidence_path="evidence/sha256/ab/file.pdf",
                state="REVIEW_REQUIRED",
                row_version=1,
            )
        )
        session.commit()

    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT evidence_path FROM receipts WHERE id='receipt-1'")
        ).scalar_one() == "evidence/sha256/ab/file.pdf"


def test_system_timestamp_round_trips_as_utc_aware_datetime(tmp_path: Path) -> None:
    engine = migrated_engine(tmp_path)
    source_time = datetime(
        2026, 8, 22, 8, 30, tzinfo=timezone(timedelta(hours=8))
    )
    with Session(engine) as session:
        session.add(
            ReceiptSource(
                id="source-1",
                channel="inbox",
                source_name="sample.pdf",
                source_fingerprint="f" * 64,
                state="RECEIVED",
                discovered_at=source_time,
                receipt_id=None,
                duplicate_of_receipt_id=None,
            )
        )
        session.commit()
        session.expunge_all()

        loaded = session.get(ReceiptSource, "source-1")

    assert loaded is not None
    assert loaded.discovered_at == datetime(2026, 8, 22, 0, 30, tzinfo=timezone.utc)
    assert loaded.discovered_at.tzinfo is timezone.utc


def test_money_columns_are_integer_fen(tmp_path: Path) -> None:
    inspector = inspect(migrated_engine(tmp_path))

    assert str(inspector.get_columns("ocr_attempts")[-1]["type"]).upper() == "INTEGER"
    usage_types = {
        column["name"]: str(column["type"]).upper()
        for column in inspector.get_columns("provider_usage")
    }
    assert usage_types["reserved_fen"] == "INTEGER"
    assert usage_types["actual_fen"] == "INTEGER"
