"""allow caffe and raw_0_255 preprocess modes

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13

"""
from typing import Sequence, Union

from alembic import op

revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW = "preprocess_mode IN ('zero_to_one', 'imagenet_meanstd', 'symmetric', 'caffe', 'raw_0_255')"
_OLD = "preprocess_mode IN ('zero_to_one', 'imagenet_meanstd', 'symmetric')"


def upgrade() -> None:
    op.drop_constraint("ck_jobs_preprocess_mode", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_preprocess_mode", "jobs", _NEW)


def downgrade() -> None:
    op.execute(
        "UPDATE jobs SET preprocess_mode = 'imagenet_meanstd' "
        "WHERE preprocess_mode IN ('caffe', 'raw_0_255')"
    )
    op.drop_constraint("ck_jobs_preprocess_mode", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_preprocess_mode", "jobs", _OLD)
