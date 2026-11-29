"""connections: API keys (service accounts), webhooks + delivery outbox, data-source imports

Revision ID: 0006
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"

TS = sa.DateTime(timezone=True)


def _fk(name, target, nullable=False, ondelete=None, index=False):
    return sa.Column(name, sa.Uuid, sa.ForeignKey(target, ondelete=ondelete), nullable=nullable, index=index)


def upgrade():
    op.create_table("api_keys", sa.Column("id", sa.Uuid, primary_key=True), _fk("org_id", "orgs.id", index=True),
                    _fk("program_id", "programs.id", index=True), _fk("user_id", "users.id"),
                    sa.Column("name", sa.String(100), nullable=False), sa.Column("prefix", sa.String(16), nullable=False, unique=True),
                    sa.Column("secret_hash", sa.String(64), nullable=False), sa.Column("role", sa.String(32), nullable=False),
                    _fk("created_by", "users.id"), sa.Column("created_at", TS, nullable=False), sa.Column("expires_at", TS),
                    sa.Column("last_used_at", TS), sa.Column("revoked_at", TS))
    op.create_table("webhooks", sa.Column("id", sa.Uuid, primary_key=True), _fk("org_id", "orgs.id", index=True),
                    _fk("program_id", "programs.id", index=True), sa.Column("name", sa.String(100), nullable=False),
                    sa.Column("url", sa.String(1000), nullable=False), sa.Column("secret", sa.String(64), nullable=False),
                    sa.Column("events", sa.JSON, nullable=False), sa.Column("format", sa.String(16), nullable=False),
                    sa.Column("active", sa.Boolean, nullable=False), _fk("created_by", "users.id"),
                    sa.Column("created_at", TS, nullable=False))
    op.create_table("webhook_deliveries", sa.Column("id", sa.Uuid, primary_key=True),
                    _fk("webhook_id", "webhooks.id", ondelete="CASCADE", index=True),
                    sa.Column("event", sa.String(64), nullable=False), sa.Column("payload", sa.JSON, nullable=False),
                    sa.Column("status", sa.String(16), nullable=False), sa.Column("attempts", sa.Integer, nullable=False),
                    sa.Column("response_code", sa.Integer), sa.Column("error", sa.Text, nullable=False),
                    sa.Column("created_at", TS, nullable=False, index=True), sa.Column("delivered_at", TS))
    op.create_table("imports", sa.Column("id", sa.Uuid, primary_key=True), _fk("org_id", "orgs.id", index=True),
                    _fk("program_id", "programs.id", index=True), sa.Column("source", sa.String(32), nullable=False),
                    sa.Column("ref", sa.String(1000), nullable=False), sa.Column("name", sa.String(200), nullable=False),
                    sa.Column("status", sa.String(16), nullable=False), sa.Column("error", sa.Text, nullable=False),
                    sa.Column("bytes", sa.BigInteger, nullable=False), _fk("run_id", "runs.id", nullable=True),
                    _fk("created_by", "users.id"), sa.Column("created_at", TS, nullable=False))


def downgrade():
    for t in ("imports", "webhook_deliveries", "webhooks", "api_keys"):
        op.drop_table(t)
