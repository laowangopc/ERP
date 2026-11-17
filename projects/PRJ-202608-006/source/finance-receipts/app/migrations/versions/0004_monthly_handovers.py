"""Add monthly handover history without changing receipts or published packages."""
from alembic import op
import sqlalchemy as sa

revision = "0004_monthly_handovers"
down_revision = "0003_checkpoint_invariants"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("monthly_handovers", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("period", sa.String(7), nullable=False, unique=True),
        sa.Column("version", sa.Integer(), nullable=False), sa.Column("data_json", sa.Text(), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_handover_version"))
    op.create_table("handover_events", sa.Column("command_id", sa.String(36), primary_key=True),
        sa.Column("handover_id", sa.String(36), sa.ForeignKey("monthly_handovers.id"), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False), sa.Column("result_json", sa.Text(), nullable=False))
    op.create_table("handover_files", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("handover_id", sa.String(36), sa.ForeignKey("monthly_handovers.id"), nullable=False),
        sa.Column("filename", sa.String(160), nullable=False), sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False), sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("byte_size > 0", name="ck_handover_file_size"))


def downgrade():
    # A binary rollback must not silently discard issued packages and signoff history.
    raise RuntimeError("handover downgrade requires a verified pre-upgrade backup; records retained")
