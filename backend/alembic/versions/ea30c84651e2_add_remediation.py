"""Add human review for remediation recommendations."""

import sqlalchemy as sa

from alembic import op

revision = "ea30c84651e2"
down_revision = "da926e1c71bd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "remediation_recommendations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ai_analysis_id", sa.Uuid(), sa.ForeignKey("ai_analyses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("risk", sa.String(10), nullable=False),
        sa.Column("status", sa.String(10), server_default="PENDING", nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('PENDING','APPROVED','REJECTED')", name="ck_remediation_status"),
    )
    op.create_index("ix_remediation_recommendations_incident_id", "remediation_recommendations", ["incident_id"])


def downgrade() -> None:
    op.drop_table("remediation_recommendations")
