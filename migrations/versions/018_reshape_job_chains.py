"""Reshape job_chains to match the JobChain model

Revision ID: 018
Revises: 017

Migration 001 created job_chains as a *named chain* (user_id, name,
description, is_active, updated_at) plus a job_chain_jobs junction table.
The JobChain model was later rewritten as a parent→child edge
(parent_job_id, child_job_id, condition_config), but no migration followed,
so on any migrated database the model cannot read or write the table
(e.g. `flask seed-db` fails).

Nothing in the application ever wrote to the old shape, so both tables are
expected to be empty.  The migration refuses to run if they are not, rather
than silently discarding data.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '018'
down_revision = '017'
branch_labels = None
depends_on = None


def _require_empty(table):
    count = op.get_bind().execute(sa.text(f'SELECT COUNT(*) FROM {table}')).scalar()
    if count:
        raise RuntimeError(
            f"Migration 018 expected '{table}' to be empty but it has {count} row(s). "
            f"Back up and clear the table, then re-run `flask db upgrade`."
        )


def upgrade():
    _require_empty('job_chain_jobs')
    _require_empty('job_chains')

    op.drop_table('job_chain_jobs')
    op.drop_table('job_chains')

    op.create_table(
        'job_chains',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('parent_job_id', sa.Integer(),
                  sa.ForeignKey('jobs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('child_job_id', sa.Integer(),
                  sa.ForeignKey('jobs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('condition_config', postgresql.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('parent_job_id != child_job_id', name='no_self_reference'),
    )
    op.create_index('idx_job_chains_parent', 'job_chains', ['parent_job_id'])
    op.create_index('idx_job_chains_child', 'job_chains', ['child_job_id'])
    op.create_index('idx_job_chains_both', 'job_chains',
                    ['parent_job_id', 'child_job_id'], unique=True)


def downgrade():
    _require_empty('job_chains')
    op.drop_table('job_chains')

    op.create_table(
        'job_chains',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'job_chain_jobs',
        sa.Column('chain_id', sa.Integer(), nullable=False),
        sa.Column('job_id', sa.Integer(), nullable=False),
        sa.Column('order', sa.Integer(), nullable=False),
        sa.Column('condition', sa.String(50), nullable=True),
        sa.ForeignKeyConstraint(['chain_id'], ['job_chains.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('chain_id', 'job_id'),
    )
