"""add accuracy_top5 to job_candidates

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "job_candidates",
        sa.Column("accuracy_top5", sa.Float(precision=53), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("job_candidates", "accuracy_top5")
