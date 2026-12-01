"""Scoped limits: a test point judges only the runs linked to it (or every run when scope is 'program'),
and optionally only inside an evaluation window (a channel condition such as nav_state == 3).

Existing test points keep their previous behaviour (scope 'program'); new ones default to 'linked'.

Revision ID: 0018
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"


def upgrade():
    op.add_column("test_points", sa.Column("scope", sa.String(16), nullable=False, server_default="program"))
    op.alter_column("test_points", "scope", server_default="linked")
    op.add_column("test_points", sa.Column("window_channel", sa.String(255)))
    op.add_column("test_points", sa.Column("window_op", sa.String(2)))
    op.add_column("test_points", sa.Column("window_value", sa.Float))
    op.create_table(
        "test_point_runs",
        sa.Column("test_point_id", sa.Uuid, sa.ForeignKey("test_points.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True, index=True),
        sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("test_point_runs")
    for col in ("window_value", "window_op", "window_channel", "scope"):
        op.drop_column("test_points", col)
