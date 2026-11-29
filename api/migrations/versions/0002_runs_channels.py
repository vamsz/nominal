"""runs + channel catalog

Revision ID: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table("runs",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("org_id", sa.Uuid, sa.ForeignKey("orgs.id"), nullable=False, index=True),
                    sa.Column("program_id", sa.Uuid, sa.ForeignKey("programs.id"), nullable=False, index=True),
                    sa.Column("name", sa.String(200), nullable=False),
                    sa.Column("status", sa.String(16), nullable=False),
                    sa.Column("error", sa.Text, nullable=False),
                    sa.Column("filename", sa.String(255), nullable=False),
                    sa.Column("format", sa.String(16), nullable=False),
                    sa.Column("sha256", sa.String(64), nullable=False),
                    sa.Column("size_bytes", sa.BigInteger, nullable=False),
                    sa.Column("object_key", sa.String(512), nullable=False),
                    sa.Column("t_start_ns", sa.BigInteger),
                    sa.Column("t_end_ns", sa.BigInteger),
                    sa.Column("sample_count", sa.BigInteger, nullable=False),
                    sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id"), nullable=False),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
                    sa.UniqueConstraint("program_id", "sha256"))
    op.create_table("channels",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False,
                              index=True),
                    sa.Column("name", sa.String(255), nullable=False),
                    sa.Column("unit", sa.String(32), nullable=False),
                    sa.Column("sample_count", sa.BigInteger, nullable=False),
                    sa.Column("v_min", sa.Float, nullable=False),
                    sa.Column("v_max", sa.Float, nullable=False),
                    sa.UniqueConstraint("run_id", "name"))


def downgrade():
    op.drop_table("channels")
    op.drop_table("runs")
