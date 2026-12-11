"""device measurement columns and partial pending index

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("job_candidates", sa.Column("benchmark_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("job_candidates", sa.Column("benchmark_runs", sa.Integer(), nullable=True))
    op.add_column("job_candidates", sa.Column("warmup_runs", sa.Integer(), nullable=True))
    op.add_column("job_candidates", sa.Column("agent_version", sa.Text(), nullable=True))
    op.add_column("job_candidates", sa.Column("bench_version", sa.Text(), nullable=True))

    op.add_column("jobs", sa.Column("winner_recipe", sa.Text(), nullable=True))

    op.create_index(
        "job_candidates_pending_by_device",
        "job_candidates",
        ["status"],
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("job_candidates_pending_by_device", table_name="job_candidates")
    op.drop_column("jobs", "winner_recipe")
    op.drop_column("job_candidates", "bench_version")
    op.drop_column("job_candidates", "agent_version")
    op.drop_column("job_candidates", "warmup_runs")
    op.drop_column("job_candidates", "benchmark_runs")
    op.drop_column("job_candidates", "benchmark_started_at")
