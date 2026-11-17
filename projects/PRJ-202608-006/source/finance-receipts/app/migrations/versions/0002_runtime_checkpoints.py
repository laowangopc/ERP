"""Add durable runtime provider checkpoints without altering existing truth."""
from alembic import op
import sqlalchemy as sa

revision = "0002_runtime_checkpoints"
down_revision = "0001_stage0_schema"
branch_labels = None
depends_on = None


def _path_check(column):
    whitespace = "char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)"
    return f"{column} IS NULL OR (length({column}) > 0 AND {column}=trim({column},{whitespace}) AND instr({column},char(0))=0 AND instr({column},':')=0 AND instr({column},'\\')=0 AND substr({column},1,1)<>'/' AND substr({column},-1,1)<>'/' AND instr({column},'//')=0 AND {column} NOT IN ('.','..') AND {column} NOT LIKE './%' AND {column} NOT LIKE '../%' AND {column} NOT LIKE '%/./%' AND {column} NOT LIKE '%/../%' AND {column} NOT LIKE '%/.' AND {column} NOT LIKE '%/..')"


def upgrade():
    op.add_column("jobs", sa.Column("lease_token", sa.String(36), sa.CheckConstraint("lease_token IS NULL OR (length(lease_token)=36 AND length(replace(lease_token,'-',''))=32 AND replace(lease_token,'-','') NOT GLOB '*[^0-9a-f]*' AND substr(lease_token,9,1)='-' AND substr(lease_token,14,1)='-' AND substr(lease_token,19,1)='-' AND substr(lease_token,24,1)='-')", name="ck_job_lease_token"), nullable=True))
    op.create_table(
        "provider_checkpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("receipt_id", sa.String(36), sa.ForeignKey("receipts.id"), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("call_number", sa.Integer(), nullable=False),
        sa.Column("ocr_attempt_id", sa.String(36), sa.ForeignKey("ocr_attempts.id")),
        sa.Column("usage_id", sa.String(36), sa.ForeignKey("provider_usage.id")),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        sa.Column("request_fingerprint", sa.String(64)),
        sa.Column("provider", sa.String(64)),
        sa.Column("model", sa.String(128)),
        sa.Column("execution_kind", sa.String(16), nullable=False),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("raw_response_path", sa.String(180)),
        sa.Column("normalized_response_path", sa.String(180)),
        sa.Column("result_json", sa.Text()),
        sa.Column("candidate_id", sa.String(36), sa.ForeignKey("field_candidates.id")),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.String(32), nullable=False),
        sa.Column("dispatched_at", sa.String(32)),
        sa.Column("result_at", sa.String(32)),
        sa.Column("last_lease_token", sa.String(36)),
        sa.UniqueConstraint("job_id", "stage", "call_number", name="uq_checkpoint_call"),
        sa.UniqueConstraint("usage_id", name="uq_checkpoint_usage"),
        sa.CheckConstraint("call_number >= 1", name="ck_checkpoint_call_positive"),
        sa.CheckConstraint("stage IN ('OCR','CLASSIFY')", name="ck_checkpoint_stage"),
        sa.CheckConstraint("execution_kind IN ('PAID','SYNTHETIC','LEGACY')", name="ck_checkpoint_execution"),
        sa.CheckConstraint("phase IN ('PREPARED','DISPATCHED','RESULT_KNOWN','APPLIED','PAUSED_RECONCILE','TERMINAL_FAILURE')", name="ck_checkpoint_phase"),
        sa.CheckConstraint("execution_kind <> 'LEGACY' OR phase = 'PAUSED_RECONCILE'", name="ck_checkpoint_legacy_paused"),
        sa.CheckConstraint("execution_kind = 'LEGACY' OR (ocr_attempt_id IS NOT NULL AND usage_id IS NOT NULL AND request_fingerprint IS NOT NULL AND provider IS NOT NULL AND model IS NOT NULL)", name="ck_checkpoint_attribution"),
        sa.CheckConstraint(_path_check("raw_response_path"), name="ck_checkpoint_raw_path"),
        sa.CheckConstraint(_path_check("normalized_response_path"), name="ck_checkpoint_normalized_path"),
        sa.CheckConstraint("result_json IS NULL OR (json_valid(result_json)=1 AND json_type(result_json)='object' AND length(CAST(result_json AS BLOB)) <= 26214400)", name="ck_checkpoint_result_json"),
    )


def downgrade():
    raise RuntimeError("Runtime checkpoint evidence cannot be destructively downgraded")
