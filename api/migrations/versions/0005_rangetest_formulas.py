"""P2 range test (requirements, plans, points, limits, results, findings) + formulas + workbooks

Revision ID: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"

TS = sa.DateTime(timezone=True)


def _id():
    return sa.Column("id", sa.Uuid, primary_key=True)


def _fk(name, target, nullable=False, ondelete=None, index=False):
    return sa.Column(name, sa.Uuid, sa.ForeignKey(target, ondelete=ondelete), nullable=nullable, index=index)


def upgrade():
    op.add_column("channels", sa.Column("formula", sa.Text))
    op.add_column("runs", sa.Column("meta", sa.JSON))
    op.create_table("requirements", _id(), _fk("org_id", "orgs.id", index=True), _fk("program_id", "programs.id", index=True),
                    sa.Column("code", sa.String(40), nullable=False), sa.Column("title", sa.String(300), nullable=False),
                    sa.Column("text", sa.Text, nullable=False), sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("program_id", "code"))
    op.create_table("test_plans", _id(), _fk("org_id", "orgs.id", index=True), _fk("program_id", "programs.id", index=True),
                    sa.Column("name", sa.String(200), nullable=False), sa.Column("description", sa.Text, nullable=False),
                    _fk("created_by", "users.id"), sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("program_id", "name"))
    op.create_table("test_points", _id(), _fk("plan_id", "test_plans.id", ondelete="CASCADE", index=True),
                    _fk("requirement_id", "requirements.id", nullable=True),
                    sa.Column("code", sa.String(40), nullable=False), sa.Column("title", sa.String(300), nullable=False),
                    sa.Column("conditions", sa.Text, nullable=False), sa.Column("status", sa.String(16), nullable=False),
                    _fk("closed_by", "users.id", nullable=True), sa.Column("closed_at", TS),
                    _fk("closure_run_id", "runs.id", nullable=True), sa.Column("closure_note", sa.Text, nullable=False),
                    sa.Column("created_at", TS, nullable=False), sa.UniqueConstraint("plan_id", "code"))
    op.create_table("limits", _id(), _fk("test_point_id", "test_points.id", ondelete="CASCADE", index=True),
                    sa.Column("channel", sa.String(255), nullable=False), sa.Column("kind", sa.String(16), nullable=False),
                    sa.Column("lo", sa.Float), sa.Column("hi", sa.Float), sa.Column("window_s", sa.Float))
    op.create_table("check_results", _id(), _fk("limit_id", "limits.id", ondelete="CASCADE", index=True),
                    _fk("test_point_id", "test_points.id", ondelete="CASCADE", index=True),
                    _fk("run_id", "runs.id", ondelete="CASCADE", index=True),
                    sa.Column("passed", sa.Boolean), sa.Column("observed", sa.Float),
                    sa.Column("detail", sa.Text, nullable=False), sa.Column("t0", sa.Float), sa.Column("t1", sa.Float),
                    sa.Column("evaluated_at", TS, nullable=False), sa.UniqueConstraint("limit_id", "run_id"))
    op.create_table("findings", _id(), _fk("org_id", "orgs.id", index=True), _fk("program_id", "programs.id", index=True),
                    _fk("run_id", "runs.id", nullable=True),
                    _fk("test_point_id", "test_points.id", nullable=True, ondelete="SET NULL"),
                    _fk("check_result_id", "check_results.id", nullable=True, ondelete="SET NULL"),
                    sa.Column("title", sa.String(300), nullable=False), sa.Column("severity", sa.String(16), nullable=False),
                    sa.Column("status", sa.String(16), nullable=False), sa.Column("body", sa.Text, nullable=False),
                    sa.Column("t0", sa.Float), sa.Column("t1", sa.Float), _fk("created_by", "users.id"),
                    sa.Column("created_at", TS, nullable=False), _fk("resolved_by", "users.id", nullable=True),
                    sa.Column("resolved_at", TS))
    op.create_table("finding_comments", _id(), _fk("finding_id", "findings.id", ondelete="CASCADE", index=True),
                    _fk("user_id", "users.id"), sa.Column("body", sa.Text, nullable=False),
                    sa.Column("created_at", TS, nullable=False))
    op.create_table("formulas", _id(), _fk("org_id", "orgs.id", index=True), _fk("program_id", "programs.id", index=True),
                    sa.Column("name", sa.String(255), nullable=False), sa.Column("unit", sa.String(32), nullable=False),
                    sa.Column("expression", sa.Text, nullable=False), _fk("created_by", "users.id"),
                    sa.Column("created_at", TS, nullable=False), sa.UniqueConstraint("program_id", "name"))
    op.create_table("workbooks", _id(), _fk("org_id", "orgs.id", index=True), _fk("program_id", "programs.id", index=True),
                    sa.Column("name", sa.String(200), nullable=False), sa.Column("spec", sa.JSON, nullable=False),
                    _fk("created_by", "users.id"), sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("program_id", "name"))


def downgrade():
    for t in ("workbooks", "formulas", "finding_comments", "findings", "check_results", "limits", "test_points",
              "test_plans", "requirements"):
        op.drop_table(t)
    op.drop_column("channels", "formula")
    op.drop_column("runs", "meta")
