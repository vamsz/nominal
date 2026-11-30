"""maritime suite: vessel profiles, vessel logs, sea trial reports

Revision ID: 0016
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade():
    op.create_table(
        "vessel_profiles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("orgs.id"), nullable=False, index=True),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, unique=True,
                  index=True),
        sa.Column("imo", sa.String(32), nullable=False, server_default=""),
        sa.Column("mmsi", sa.String(32), nullable=False, server_default=""),
        sa.Column("callsign", sa.String(32), nullable=False, server_default=""),
        sa.Column("hull_class", sa.String(100), nullable=False, server_default=""),
        sa.Column("max_depth_m", sa.Float(), nullable=True),
        sa.Column("baseline_hours", sa.Float(), nullable=False, server_default="0"),
        sa.Column("service_interval_hours", sa.Float(), nullable=False, server_default="250"),
        sa.Column("last_service_hours", sa.Float(), nullable=False, server_default="0"),
        sa.Column("last_service_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("config_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "vessel_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("orgs.id"), nullable=False, index=True),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("hours_at_event", sa.Float(), nullable=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sea_trial_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("orgs.id"), nullable=False, index=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, unique=True,
                  index=True),
        sa.Column("vessel_asset_id", sa.Uuid(), sa.ForeignKey("assets.id", ondelete="SET NULL"), nullable=True,
                  index=True),
        sa.Column("verdict", sa.String(24), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("weather", sa.JSON(), nullable=False),
        sa.Column("certified_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("certified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("sea_trial_reports")
    op.drop_table("vessel_logs")
    op.drop_table("vessel_profiles")
