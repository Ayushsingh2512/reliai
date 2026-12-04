"""Store the order-service p99 request latency alongside each collected window."""

import sqlalchemy as sa

from alembic import op

revision = "8c713aa394b6"
down_revision = "6ab771e57dd8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_snapshots", sa.Column("p99_ms", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("metric_snapshots", "p99_ms")
