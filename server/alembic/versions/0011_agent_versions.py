"""remember the versions agents report

Revision ID: 0011_agent_versions
Revises: 0010_local_scan
Create Date: 2026-12-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0011_agent_versions"
down_revision: Union[str, Sequence[str], None] = "0010_local_scan"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("agent_version", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("scan_agent_version", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "scan_agent_version")
    op.drop_column("devices", "agent_version")
