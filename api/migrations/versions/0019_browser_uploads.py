"""Resumable browser uploads reuse chunked_uploads: an upload belongs to a device (edge agent) or a user (browser).

Revision ID: 0019
"""
import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"


def upgrade():
    op.alter_column("chunked_uploads", "device_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("chunked_uploads", sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), index=True))
    op.add_column("chunked_uploads", sa.Column("opts", sa.JSON()))


def downgrade():
    # Browser uploads have no device and cannot exist in the old schema; they are staging state, not data.
    op.execute("DELETE FROM chunked_uploads WHERE device_id IS NULL")
    op.drop_column("chunked_uploads", "opts")
    op.drop_column("chunked_uploads", "user_id")
    op.alter_column("chunked_uploads", "device_id", existing_type=sa.Uuid(), nullable=False)
