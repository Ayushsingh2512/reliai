"""Persist incident lifecycle events and comments."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "6ab771e57dd8"
down_revision = "ea30c84651e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("metadata", JSONB()),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_incident_events_incident_id", "incident_events", ["incident_id"])
    op.execute("""
        INSERT INTO incident_events (id, incident_id, event_type, message, actor, occurred_at)
        SELECT gen_random_uuid(), id, 'DETECTED', 'Incident recorded', 'system', detected_at AT TIME ZONE 'UTC'
        FROM incidents
        UNION ALL
        SELECT gen_random_uuid(), id, 'RESOLVED', 'Incident resolved', 'system', resolved_at AT TIME ZONE 'UTC'
        FROM incidents WHERE resolved_at IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_table("incident_events")
