"""add job idempotency_key and idempotency_fingerprint

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009"
down_revision: Union[str, Sequence[str], None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("idempotency_key", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("idempotency_fingerprint", sa.Text(), nullable=True))
    op.create_index(
        "ix_jobs_owner_id_idempotency_key",
        "jobs",
        ["owner_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_owner_id_idempotency_key", table_name="jobs")
    op.drop_column("jobs", "idempotency_fingerprint")
    op.drop_column("jobs", "idempotency_key")
