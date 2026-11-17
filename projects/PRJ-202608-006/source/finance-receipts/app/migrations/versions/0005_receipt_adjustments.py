"""Record immutable invoice red-letter/void relations and field snapshots.

This migration adds workflow evidence only.  It does not assert tax validity
and deliberately requires a human-confirmed pair before the application can
create a relation.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from finance_receipts.persistence.models import (
    canonical_uuid_check,
    canonical_utc_timestamp_check,
    json_object_check,
)


revision: str = "0005_receipt_adjustments"
down_revision: str | None = "0004_monthly_handovers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "receipt_adjustments",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("original_receipt_id", sa.String(36), nullable=False),
        sa.Column("adjustment_receipt_id", sa.String(36), nullable=False),
        sa.Column("relation_type", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("effective_on", sa.String(10), nullable=False),
        sa.Column("original_revision", sa.Integer(), nullable=False),
        sa.Column("adjustment_revision", sa.Integer(), nullable=False),
        sa.Column("original_fields_json", sa.Text(), nullable=False),
        sa.Column("adjustment_fields_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        sa.CheckConstraint(
            "original_receipt_id <> adjustment_receipt_id",
            name="ck_receipt_adjustment_distinct_receipts",
        ),
        sa.CheckConstraint(
            "relation_type IN ('RED_LETTER','VOID')",
            name="ck_receipt_adjustment_relation_type",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) > 0 AND length(reason) <= 500",
            name="ck_receipt_adjustment_reason",
        ),
        sa.CheckConstraint(
            "effective_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'",
            name="ck_receipt_adjustment_effective_date",
        ),
        sa.CheckConstraint(
            "original_revision >= 1 AND adjustment_revision >= 1",
            name="ck_receipt_adjustment_revisions_positive",
        ),
        sa.CheckConstraint(
            json_object_check("original_fields_json"),
            name="ck_receipt_adjustment_original_fields_json",
        ),
        sa.CheckConstraint(
            json_object_check("adjustment_fields_json"),
            name="ck_receipt_adjustment_adjustment_fields_json",
        ),
        sa.CheckConstraint(
            canonical_uuid_check("id"), name="ck_receipt_adjustment_id_uuid"
        ),
        sa.CheckConstraint(
            canonical_uuid_check("correlation_id"),
            name="ck_receipt_adjustment_correlation_uuid",
        ),
        sa.CheckConstraint(
            canonical_utc_timestamp_check("created_at"),
            name="ck_receipt_adjustment_created_at",
        ),
        sa.ForeignKeyConstraint(["original_receipt_id"], ["receipts.id"]),
        sa.ForeignKeyConstraint(["adjustment_receipt_id"], ["receipts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "original_receipt_id",
            "adjustment_receipt_id",
            "relation_type",
            name="uq_receipt_adjustment_pair",
        ),
    )
    # Relations are evidence.  Correcting a mistaken relation must be an
    # explicit new workflow action, never a silent UPDATE/DELETE.
    op.execute(
        """
        CREATE TRIGGER trg_receipt_adjustments_no_update
        BEFORE UPDATE ON receipt_adjustments
        FOR EACH ROW
        BEGIN
            SELECT RAISE(ABORT, 'receipt adjustments are immutable');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_receipt_adjustments_no_delete
        BEFORE DELETE ON receipt_adjustments
        FOR EACH ROW
        BEGIN
            SELECT RAISE(ABORT, 'receipt adjustments are immutable');
        END
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "receipt adjustment evidence is immutable; restore a pre-upgrade backup"
    )
