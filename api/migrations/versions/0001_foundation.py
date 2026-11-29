"""foundation: orgs, users, programs, members, append-only audit log

Revision ID: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table("orgs",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("slug", sa.String(100), nullable=False, unique=True),
                    sa.Column("created_at", TS, nullable=False))
    op.create_table("users",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("org_id", sa.Uuid, sa.ForeignKey("orgs.id"), nullable=False, index=True),
                    sa.Column("sub", sa.String(255), nullable=False, unique=True),
                    sa.Column("email", sa.String(320), nullable=False),
                    sa.Column("name", sa.String(255), nullable=False),
                    sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("org_id", "email"))
    op.create_table("programs",
                    sa.Column("id", sa.Uuid, primary_key=True),
                    sa.Column("org_id", sa.Uuid, sa.ForeignKey("orgs.id"), nullable=False, index=True),
                    sa.Column("name", sa.String(200), nullable=False),
                    sa.Column("description", sa.Text, nullable=False),
                    sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id"), nullable=False),
                    sa.Column("created_at", TS, nullable=False),
                    sa.UniqueConstraint("org_id", "name"))
    op.create_table("program_members",
                    sa.Column("program_id", sa.Uuid, sa.ForeignKey("programs.id", ondelete="CASCADE"),
                              primary_key=True),
                    sa.Column("user_id", sa.Uuid, sa.ForeignKey("users.id"), primary_key=True),
                    sa.Column("role", sa.String(32), nullable=False),
                    sa.Column("added_at", TS, nullable=False))
    op.create_table("audit_log",
                    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
                    sa.Column("at", TS, nullable=False, index=True),
                    sa.Column("org_id", sa.Uuid, index=True),
                    sa.Column("actor_sub", sa.String(255), nullable=False),
                    sa.Column("actor_email", sa.String(320), nullable=False),
                    sa.Column("action", sa.String(64), nullable=False),
                    sa.Column("target_type", sa.String(64), nullable=False),
                    sa.Column("target_id", sa.String(64), nullable=False),
                    sa.Column("ip", sa.String(64), nullable=False),
                    sa.Column("detail", sa.JSON, nullable=False))
    # Append-only, enforced by the database, not just the app.
    op.execute("""
        CREATE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;
        CREATE TRIGGER audit_log_no_mutate BEFORE UPDATE OR DELETE ON audit_log
            FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();
        CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
            FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();
    """)


def downgrade():
    op.execute("DROP TABLE audit_log; DROP FUNCTION audit_log_append_only();")
    for t in ("program_members", "programs", "users", "orgs"):
        op.drop_table(t)
