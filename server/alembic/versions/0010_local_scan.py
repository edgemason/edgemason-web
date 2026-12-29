"""local scan agent: retry counter, scan token columns, nullable model_path

Active jobs are failed: they were built by the server, which no longer does that.

Revision ID: 0010_local_scan
Revises: 0009
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010_local_scan"
down_revision: Union[str, Sequence[str], None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "job_candidates",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("jobs", sa.Column("scan_token_hash", sa.LargeBinary(), nullable=True))
    op.add_column("jobs", sa.Column("scan_token_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("scan_last_seen_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("jobs", "model_path", existing_type=sa.Text(), nullable=True)
    op.execute(
        "UPDATE jobs SET status = 'failed', finished_at = now(), failure_reason = "
        "'This test was started before EdgeMason moved preparation to your computer. "
        "Please start a new test.' "
        "WHERE status IN ('pending', 'running')"
    )


def downgrade() -> None:
    op.execute("UPDATE jobs SET model_path = '' WHERE model_path IS NULL")
    op.alter_column("jobs", "model_path", existing_type=sa.Text(), nullable=False)
    op.drop_column("jobs", "scan_last_seen_at")
    op.drop_column("jobs", "scan_token_expires_at")
    op.drop_column("jobs", "scan_token_hash")
    op.drop_column("job_candidates", "retry_count")
