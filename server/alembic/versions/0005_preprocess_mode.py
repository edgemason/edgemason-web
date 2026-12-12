"""add preprocess_mode to jobs

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "preprocess_mode",
            sa.Text(),
            nullable=False,
            server_default="zero_to_one",
        ),
    )
    op.create_check_constraint(
        "ck_jobs_preprocess_mode",
        "jobs",
        "preprocess_mode IN ('zero_to_one', 'imagenet_meanstd', 'symmetric')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_jobs_preprocess_mode", "jobs", type_="check")
    op.drop_column("jobs", "preprocess_mode")
