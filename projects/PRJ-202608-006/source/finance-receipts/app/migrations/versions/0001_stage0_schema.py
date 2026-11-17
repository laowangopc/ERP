"""Create the Stage 0 finance receipt schema.

Revision ID: 0001_stage0_schema
Revises:
Create Date: 2026-08-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "0001_stage0_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _controlled_relative_path_check(column: str, *, nullable: bool = False) -> str:
    whitespace = (
        "char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, "
        "8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, "
        "8202, 8232, 8233, 8239, 8287, 12288)"
    )
    conditions = (
        f"length({column}) > 0",
        f"{column} = trim({column}, {whitespace})",
        f"instr({column}, char(0)) = 0",
        f"instr({column}, ':') = 0",
        f"instr({column}, '\\') = 0",
        f"substr({column}, 1, 1) <> '/'",
        f"substr({column}, -1, 1) <> '/'",
        f"instr({column}, '//') = 0",
        f"{column} <> '.'",
        f"{column} <> '..'",
        f"{column} NOT LIKE './%'",
        f"{column} NOT LIKE '../%'",
        f"{column} NOT LIKE '%/./%'",
        f"{column} NOT LIKE '%/../%'",
        f"{column} NOT LIKE '%/.'",
        f"{column} NOT LIKE '%/..'",
    )
    expression = " AND ".join(conditions)
    if nullable:
        return f"{column} IS NULL OR ({expression})"
    return expression


def _json_object_check(column: str) -> str:
    return f"json_valid({column}) = 1 AND json_type({column}) = 'object'"


def upgrade() -> None:
    op.create_table(
        "receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(length=80), nullable=False),
        sa.Column("evidence_path", sa.String(length=180), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("row_version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "byte_size >= 0", name="ck_receipt_byte_size_nonnegative"
        ),
        sa.CheckConstraint(
            "row_version >= 1", name="ck_receipt_row_version_positive"
        ),
        sa.CheckConstraint(
            _controlled_relative_path_check("evidence_path"),
            name="ck_receipt_evidence_path_controlled",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sha256", "byte_size", name="uq_receipt_content"),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=260), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.String(length=32), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.String(length=32), nullable=True),
        sa.CheckConstraint("attempt >= 0", name="ck_job_attempt_nonnegative"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_job_idempotency_key"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("occurred_at", sa.String(length=32), nullable=False),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("object_id", sa.String(length=64), nullable=False),
        sa.Column("before_version", sa.Integer(), nullable=True),
        sa.Column("after_version", sa.Integer(), nullable=True),
        sa.Column("result", sa.String(length=32), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=True),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "provider_usage",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("reserved_fen", sa.Integer(), nullable=False),
        sa.Column("actual_fen", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "actual_fen >= 0", name="ck_usage_actual_nonnegative"
        ),
        sa.CheckConstraint(
            "reserved_fen >= 0", name="ck_usage_reserved_nonnegative"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "export_packages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("path", sa.String(length=180), nullable=False),
        sa.CheckConstraint(
            _controlled_relative_path_check("path"),
            name="ck_export_package_path_controlled",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "backup_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("repository_id", sa.String(length=32), nullable=False),
        sa.Column("snapshot_id", sa.String(length=128), nullable=True),
        sa.Column("started_at", sa.String(length=32), nullable=False),
        sa.Column("finished_at", sa.String(length=32), nullable=True),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "receipt_sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("source_name", sa.String(length=260), nullable=False),
        sa.Column("source_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("discovered_at", sa.String(length=32), nullable=False),
        sa.Column("duplicate_of_receipt_id", sa.String(length=36), nullable=True),
        sa.Column("receipt_id", sa.String(length=36), nullable=True),
        sa.ForeignKeyConstraint(["duplicate_of_receipt_id"], ["receipts.id"]),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_fingerprint", name="uq_receipt_source_fingerprint"
        ),
    )
    op.create_table(
        "ocr_attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("raw_response_path", sa.String(length=180), nullable=True),
        sa.Column("cost_fen", sa.Integer(), nullable=False),
        sa.CheckConstraint("cost_fen >= 0", name="ck_ocr_attempt_cost_nonnegative"),
        sa.CheckConstraint(
            _controlled_relative_path_check("raw_response_path", nullable=True),
            name="ck_ocr_raw_response_path_controlled",
        ),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "field_candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("fields_json", sa.Text(), nullable=False),
        sa.Column("confidence_json", sa.Text(), nullable=False),
        sa.Column("source_attempt_id", sa.String(length=36), nullable=True),
        sa.CheckConstraint(
            _json_object_check("confidence_json"),
            name="ck_candidate_confidence_json_object",
        ),
        sa.CheckConstraint(
            _json_object_check("fields_json"),
            name="ck_candidate_fields_json_object",
        ),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipts.id"]),
        sa.ForeignKeyConstraint(["source_attempt_id"], ["ocr_attempts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "review_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("fields_json", sa.Text(), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("reviewed_at", sa.String(length=32), nullable=False),
        sa.Column("reviewer_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            _json_object_check("fields_json"),
            name="ck_review_fields_json_object",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_review_revision_positive"),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "receipt_id", "revision", name="uq_review_receipt_revision"
        ),
    )
    op.execute(
        """
        CREATE TRIGGER trg_review_versions_confirmed_no_update
        BEFORE UPDATE ON review_versions
        FOR EACH ROW
        WHEN OLD.decision = 'CONFIRMED'
        BEGIN
            SELECT RAISE(ABORT, 'confirmed review versions are immutable');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_review_versions_confirmed_no_delete
        BEFORE DELETE ON review_versions
        FOR EACH ROW
        WHEN OLD.decision = 'CONFIRMED'
        BEGIN
            SELECT RAISE(ABORT, 'confirmed review versions are immutable');
        END
        """
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("confirmed_revision", sa.Integer(), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("document_kind", sa.String(length=64), nullable=False),
        sa.Column("amounts_json", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "confirmed_revision >= 1", name="ck_ledger_revision_positive"
        ),
        sa.CheckConstraint(
            _json_object_check("amounts_json"),
            name="ck_ledger_amounts_json_object",
        ),
        sa.ForeignKeyConstraint(
            ["receipt_id", "confirmed_revision"],
            ["review_versions.receipt_id", "review_versions.revision"],
            name="fk_ledger_confirmed_review",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("receipt_id", name="uq_ledger_receipt"),
    )
    op.create_table(
        "export_package_items",
        sa.Column("package_id", sa.String(length=36), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("confirmed_revision", sa.Integer(), nullable=False),
        sa.Column("original_sha256", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "confirmed_revision >= 1", name="ck_export_item_revision_positive"
        ),
        sa.ForeignKeyConstraint(
            ["receipt_id", "confirmed_revision"],
            ["review_versions.receipt_id", "review_versions.revision"],
            name="fk_export_item_confirmed_review",
        ),
        sa.ForeignKeyConstraint(["package_id"], ["export_packages.id"]),
        sa.PrimaryKeyConstraint("package_id", "receipt_id"),
    )


def downgrade() -> None:
    op.drop_table("export_package_items")
    op.drop_table("ledger_entries")
    op.execute("DROP TRIGGER IF EXISTS trg_review_versions_confirmed_no_delete")
    op.execute("DROP TRIGGER IF EXISTS trg_review_versions_confirmed_no_update")
    op.drop_table("review_versions")
    op.drop_table("field_candidates")
    op.drop_table("ocr_attempts")
    op.drop_table("receipt_sources")
    op.drop_table("backup_runs")
    op.drop_table("export_packages")
    op.drop_table("provider_usage")
    op.drop_table("audit_events")
    op.drop_table("jobs")
    op.drop_table("receipts")
