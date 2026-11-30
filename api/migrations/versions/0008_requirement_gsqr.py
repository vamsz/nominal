"""requirements: GSQR category, reference, target

Revision ID: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade():
    op.add_column("requirements", sa.Column("category", sa.String(16), nullable=False, server_default="essential"))
    op.add_column("requirements", sa.Column("reference", sa.String(200), nullable=False, server_default=""))
    op.add_column("requirements", sa.Column("target", sa.String(300), nullable=False, server_default=""))


def downgrade():
    for col in ("target", "reference", "category"):
        op.drop_column("requirements", col)
