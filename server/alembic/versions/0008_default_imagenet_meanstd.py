"""change default preprocess_mode to imagenet_meanstd

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13

"""
from typing import Sequence, Union

from alembic import op

revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "jobs",
        "preprocess_mode",
        server_default="imagenet_meanstd",
    )


def downgrade() -> None:
    op.alter_column(
        "jobs",
        "preprocess_mode",
        server_default="zero_to_one",
    )
