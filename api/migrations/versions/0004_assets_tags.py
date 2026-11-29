"""assets (vehicles/serials), run tags/notes/asset link, channel mean

Revision ID: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table("assets",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("org_id", sa.Uuid, sa.ForeignKey("orgs.id"), nullable=False, index=True),
                    sa.Column("name", sa.String(200), nullable=False),
                    sa.Column("kind", sa.String(32), nullable=False),
                    sa.Column("serial", sa.String(100), nullable=False),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
                    sa.UniqueConstraint("org_id", "name"))
    op.add_column("runs", sa.Column("asset_id", sa.Uuid, sa.ForeignKey("assets.id"), index=True))
    op.add_column("runs", sa.Column("tags", sa.JSON, nullable=False, server_default="[]"))
    op.add_column("runs", sa.Column("notes", sa.Text, nullable=False, server_default=""))
    op.add_column("channels", sa.Column("v_mean", sa.Float))


def downgrade():
    op.drop_column("channels", "v_mean")
    for col in ("notes", "tags", "asset_id"):
        op.drop_column("runs", col)
    op.drop_table("assets")
