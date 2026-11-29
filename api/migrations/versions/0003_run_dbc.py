"""runs.dbc_key: CAN decode database stored alongside the raw log

Revision ID: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.add_column("runs", sa.Column("dbc_key", sa.String(512)))


def downgrade():
    op.drop_column("runs", "dbc_key")
