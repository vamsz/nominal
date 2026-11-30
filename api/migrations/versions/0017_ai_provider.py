"""orgs.ai_provider: which model serves the AI Analyst (local air-gapped model, or Claude when the site allows it)

Revision ID: 0017
"""
import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"


def upgrade():
    op.add_column("orgs", sa.Column("ai_provider", sa.String(16), nullable=False, server_default="local"))


def downgrade():
    op.drop_column("orgs", "ai_provider")
