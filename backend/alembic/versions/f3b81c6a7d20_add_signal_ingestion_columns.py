"""Add signal ingestion columns

Revision ID: f3b81c6a7d20
Revises: 8a4f2c7d1e63
Create Date: 2026-12-02 09:00:00.000000

Adds the wide rolling-window columns the Phase 4 collector writes per poll, and
turns log snapshots into per-line rows that can exist without an incident.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3b81c6a7d20"
down_revision: str | Sequence[str] | None = "8a4f2c7d1e63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add collector columns to metric and log snapshots."""
    op.add_column("metric_snapshots", sa.Column("window_seconds", sa.Integer(), nullable=True))
    op.add_column("metric_snapshots", sa.Column("request_count", sa.Integer(), nullable=True))
    op.add_column("metric_snapshots", sa.Column("error_count", sa.Integer(), nullable=True))
    op.add_column("metric_snapshots", sa.Column("error_rate", sa.Float(), nullable=True))
    op.add_column("metric_snapshots", sa.Column("p50_ms", sa.Float(), nullable=True))
    op.add_column("metric_snapshots", sa.Column("p95_ms", sa.Float(), nullable=True))
    op.add_column(
        "metric_snapshots",
        sa.Column(
            "collection_status",
            sa.String(length=20),
            server_default=sa.text("'ok'"),
            nullable=False,
        ),
    )
    op.add_column("metric_snapshots", sa.Column("error_message", sa.Text(), nullable=True))
    op.alter_column(
        "metric_snapshots",
        "value",
        existing_type=sa.Float(),
        nullable=True,
    )

    op.alter_column(
        "log_snapshots",
        "incident_id",
        existing_type=sa.UUID(),
        nullable=True,
    )
    op.add_column("log_snapshots", sa.Column("level", sa.String(length=20), nullable=True))
    op.add_column("log_snapshots", sa.Column("message", sa.Text(), nullable=True))
    op.add_column("log_snapshots", sa.Column("fingerprint", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_log_snapshots_service_window_start",
        "log_snapshots",
        ["service_id", "window_start"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_log_snapshots_service_fingerprint",
        "log_snapshots",
        ["service_id", "fingerprint"],
    )


def downgrade() -> None:
    """Remove collector columns and restore the original constraints."""
    op.drop_constraint(
        "uq_log_snapshots_service_fingerprint", "log_snapshots", type_="unique"
    )
    op.drop_index("ix_log_snapshots_service_window_start", table_name="log_snapshots")
    op.drop_column("log_snapshots", "fingerprint")
    op.drop_column("log_snapshots", "message")
    op.drop_column("log_snapshots", "level")
    op.alter_column(
        "log_snapshots",
        "incident_id",
        existing_type=sa.UUID(),
        nullable=False,
    )

    op.alter_column(
        "metric_snapshots",
        "value",
        existing_type=sa.Float(),
        nullable=False,
    )
    op.drop_column("metric_snapshots", "error_message")
    op.drop_column("metric_snapshots", "collection_status")
    op.drop_column("metric_snapshots", "p95_ms")
    op.drop_column("metric_snapshots", "p50_ms")
    op.drop_column("metric_snapshots", "error_rate")
    op.drop_column("metric_snapshots", "error_count")
    op.drop_column("metric_snapshots", "request_count")
    op.drop_column("metric_snapshots", "window_seconds")
