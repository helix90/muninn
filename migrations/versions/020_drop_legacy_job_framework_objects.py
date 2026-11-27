"""Drop unused legacy tables and columns from the original job framework

Revision ID: 020
Revises: 019

Migration 001 created these for a job framework later replaced by agents.
Nothing in the application reads or writes them:
  - tables job_dependencies, job_logs
  - columns job_runs.execution_time, job_runs.cpu_usage, job_runs.memory_usage

Any rows they still hold are discarded (counts are logged). The downgrade
recreates the structures empty; the data cannot be restored.
"""
import logging

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '020'
down_revision = '019'
branch_labels = None
depends_on = None

logger = logging.getLogger('alembic.runtime.migration')

LEGACY_COLUMNS = ('execution_time', 'cpu_usage', 'memory_usage')


def _log_discarded():
    bind = op.get_bind()
    for table in ('job_logs', 'job_dependencies'):
        count = bind.execute(sa.text(f'SELECT COUNT(*) FROM {table}')).scalar()
        if count:
            logger.warning(f'020: dropping {table} with {count} row(s)')
    filled = bind.execute(sa.text(
        'SELECT COUNT(*) FROM job_runs WHERE '
        + ' OR '.join(f'{c} IS NOT NULL' for c in LEGACY_COLUMNS)
    )).scalar()
    if filled:
        logger.warning(f'020: dropping {", ".join(LEGACY_COLUMNS)} from job_runs '
                       f'({filled} row(s) had values)')


def upgrade():
    _log_discarded()
    op.drop_table('job_logs')          # FK to job_runs, so before the column changes
    op.drop_table('job_dependencies')
    for column in LEGACY_COLUMNS:
        op.drop_column('job_runs', column)


def downgrade():
    op.add_column('job_runs', sa.Column('execution_time', sa.Float(), nullable=True))
    op.add_column('job_runs', sa.Column('cpu_usage', sa.Float(), nullable=True))
    op.add_column('job_runs', sa.Column('memory_usage', sa.Integer(), nullable=True))

    op.create_table('job_dependencies',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('job_id', sa.Integer(), nullable=False),
        sa.Column('dependency_job_id', sa.Integer(), nullable=False),
        sa.Column('condition_type', sa.String(50), nullable=False),
        sa.Column('condition_config', postgresql.JSONB(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['dependency_job_id'], ['jobs.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('job_id', 'dependency_job_id', name='uq_job_dependency'),
    )
    op.create_index('idx_job_dependencies_job', 'job_dependencies', ['job_id'])
    op.create_index('idx_job_dependencies_dependency', 'job_dependencies', ['dependency_job_id'])

    op.create_table('job_logs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('job_run_id', sa.Integer(), nullable=False),
        sa.Column('level', sa.String(20), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('timestamp', sa.DateTime(), nullable=False),
        sa.Column('context', postgresql.JSONB(), nullable=True),
        sa.ForeignKeyConstraint(['job_run_id'], ['job_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('idx_job_logs_run_timestamp', 'job_logs', ['job_run_id', 'timestamp'])
    op.create_index('idx_job_logs_level_timestamp', 'job_logs', ['level', 'timestamp'])
