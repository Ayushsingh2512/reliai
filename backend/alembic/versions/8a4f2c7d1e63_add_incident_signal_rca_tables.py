"""Add incident, signal, and RCA tables

Revision ID: 8a4f2c7d1e63
Revises: e9ec795b58e4
Create Date: 2026-12-01 10:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '8a4f2c7d1e63'
down_revision: str | Sequence[str] | None = 'e9ec795b58e4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create incident, signal, and RCA result tables."""
    op.create_table('incidents',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('title', sa.String(length=255), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('severity', sa.String(length=50), nullable=False),
    sa.Column('status', sa.String(length=50), server_default=sa.text("'OPEN'"), nullable=False),
    sa.Column('detection_mode', sa.String(length=50), server_default=sa.text("'HYBRID_CORRELATION'"), nullable=False),
    sa.Column('detected_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('resolved_at', sa.DateTime(), nullable=True),
    sa.Column('created_by_rule', sa.String(length=100), nullable=True),
    sa.Column('correlation_score', sa.Float(), nullable=True),
    sa.Column('blast_radius', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_incidents_detected_at', 'incidents', ['detected_at'], unique=False)
    op.create_index('ix_incidents_severity', 'incidents', ['severity'], unique=False)
    op.create_index('ix_incidents_status', 'incidents', ['status'], unique=False)

    op.create_table('metric_snapshots',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('service_id', sa.UUID(), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=True),
    sa.Column('metric_name', sa.String(length=100), nullable=False),
    sa.Column('metric_labels', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('value', sa.Float(), nullable=False),
    sa.Column('timestamp', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['service_id'], ['services.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_metric_snapshots_incident_id', 'metric_snapshots', ['incident_id'], unique=False)
    op.create_index('ix_metric_snapshots_service_timestamp', 'metric_snapshots', ['service_id', 'timestamp'], unique=False)

    op.create_table('log_snapshots',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('service_id', sa.UUID(), nullable=False),
    sa.Column('window_start', sa.DateTime(), nullable=False),
    sa.Column('window_end', sa.DateTime(), nullable=False),
    sa.Column('entries', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('entry_count', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['service_id'], ['services.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_log_snapshots_incident_id', 'log_snapshots', ['incident_id'], unique=False)

    op.create_table('ai_analyses',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('rca_mode', sa.String(length=50), nullable=True),
    sa.Column('model_used', sa.String(length=100), nullable=True),
    sa.Column('is_mock', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('root_cause_summary', sa.Text(), nullable=False),
    sa.Column('affected_component', sa.String(length=100), nullable=True),
    sa.Column('failure_type', sa.String(length=50), nullable=True),
    sa.Column('llm_confidence', sa.Float(), nullable=True),
    sa.Column('adjusted_confidence', sa.Float(), nullable=True),
    sa.Column('evidence_used', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('alternative_hypotheses', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('suggested_investigation', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('full_output', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('evidence_count', sa.Integer(), nullable=True),
    sa.Column('analysis_duration_ms', sa.Integer(), nullable=True),
    sa.Column('prompt_tokens', sa.Integer(), nullable=True),
    sa.Column('completion_tokens', sa.Integer(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('incident_id')
    )


def downgrade() -> None:
    """Drop incident, signal, and RCA result tables."""
    op.drop_table('ai_analyses')
    op.drop_index('ix_log_snapshots_incident_id', table_name='log_snapshots')
    op.drop_table('log_snapshots')
    op.drop_index('ix_metric_snapshots_service_timestamp', table_name='metric_snapshots')
    op.drop_index('ix_metric_snapshots_incident_id', table_name='metric_snapshots')
    op.drop_table('metric_snapshots')
    op.drop_index('ix_incidents_status', table_name='incidents')
    op.drop_index('ix_incidents_severity', table_name='incidents')
    op.drop_index('ix_incidents_detected_at', table_name='incidents')
    op.drop_table('incidents')
