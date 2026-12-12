"""Clerk auth schema: replace users.handle with clerk_user_id, email, email_verified.

Note: upgrade() wipes dev-only rows from reports, job_candidates, jobs,
artifacts, device_codes, and users before altering the users table. This data
wipe is one-way; downgrade() restores the schema cleanly but does not restore
deleted dev data.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM reports")
    op.execute("DELETE FROM job_candidates")
    op.execute("DELETE FROM jobs")
    op.execute("DELETE FROM artifacts")
    op.execute("DELETE FROM device_codes")
    op.execute("DELETE FROM devices")
    op.execute("DELETE FROM users")

    op.drop_column("users", "handle")
    op.add_column("users", sa.Column("clerk_user_id", sa.Text(), nullable=False))
    op.create_unique_constraint("uq_users_clerk_user_id", "users", ["clerk_user_id"])
    op.add_column("users", sa.Column("email", sa.Text(), nullable=False))
    op.add_column(
        "users",
        sa.Column(
            "email_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "email_verified")
    op.drop_column("users", "email")
    op.drop_constraint("uq_users_clerk_user_id", "users", type_="unique")
    op.drop_column("users", "clerk_user_id")
    op.add_column("users", sa.Column("handle", sa.Text(), nullable=True))
    op.create_unique_constraint("users_handle_key", "users", ["handle"])
