"""procedures + executions (step windows on the run timeline)

Revision ID: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"

TS = sa.DateTime(timezone=True)


def _fk(name, target, nullable=False, ondelete=None, index=False):
    return sa.Column(name, sa.Uuid, sa.ForeignKey(target, ondelete=ondelete), nullable=nullable, index=index)


def upgrade():
    op.create_table("procedures", sa.Column("id", sa.Uuid, primary_key=True), _fk("org_id", "orgs.id", index=True),
                    _fk("program_id", "programs.id", index=True), sa.Column("name", sa.String(200), nullable=False),
                    sa.Column("description", sa.Text, nullable=False), sa.Column("steps", sa.JSON, nullable=False),
                    _fk("created_by", "users.id"), sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("program_id", "name"))
    op.create_table("executions", sa.Column("id", sa.Uuid, primary_key=True),
                    _fk("procedure_id", "procedures.id", index=True), _fk("run_id", "runs.id", ondelete="CASCADE", index=True),
                    sa.Column("status", sa.String(16), nullable=False), sa.Column("steps", sa.JSON, nullable=False),
                    _fk("started_by", "users.id"), sa.Column("started_at", TS, nullable=False),
                    sa.Column("finished_at", TS))


def downgrade():
    op.drop_table("executions")
    op.drop_table("procedures")
