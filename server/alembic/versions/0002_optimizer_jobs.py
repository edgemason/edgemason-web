"""optimizer jobs, job_candidates, and artifacts

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "artifacts",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("upload_id", sa.Text(), nullable=False, unique=True),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("kind IN ('model', 'dataset')", name="ck_artifacts_kind"),
    )
    op.create_index("ix_artifacts_owner_id_upload_id", "artifacts", ["owner_id", "upload_id"])

    op.create_table(
        "jobs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("device_id", sa.BigInteger(), sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("model_path", sa.Text(), nullable=False),
        sa.Column("dataset_path", sa.Text(), nullable=True),
        sa.Column("limit_latency_ms", sa.Integer(), nullable=False),
        sa.Column("limit_memory_mb", sa.Integer(), nullable=False),
        sa.Column("limit_accuracy_drop", sa.Float(precision=53), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("progress_current", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_label", sa.Text(), nullable=True),
        sa.Column("sensitivity_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("winner_candidate_id", sa.BigInteger(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','no_fit','failed','cancelled')",
            name="ck_jobs_status",
        ),
    )
    op.create_index(
        "ix_jobs_owner_id_created_at",
        "jobs",
        ["owner_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "job_candidates",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "job_id",
            sa.BigInteger(),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("recipe", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("artifact_path", sa.Text(), nullable=True),
        sa.Column("accuracy", sa.Float(precision=53), nullable=True),
        sa.Column("accuracy_drop", sa.Float(precision=53), nullable=True),
        sa.Column("latency_p50_ms", sa.Float(precision=53), nullable=True),
        sa.Column("memory_peak_mb", sa.Float(precision=53), nullable=True),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','completed','failed','skipped')",
            name="ck_job_candidates_status",
        ),
        sa.UniqueConstraint("job_id", "recipe", name="uq_job_candidates_job_id_recipe"),
    )
    op.create_index("ix_job_candidates_job_id", "job_candidates", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_job_candidates_job_id", table_name="job_candidates")
    op.drop_table("job_candidates")
    op.drop_index("ix_jobs_owner_id_created_at", table_name="jobs")
    op.drop_table("jobs")
    op.drop_index("ix_artifacts_owner_id_upload_id", table_name="artifacts")
    op.drop_table("artifacts")
