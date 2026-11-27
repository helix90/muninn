"""Add app_settings table

Revision ID: 019
Revises: 018

Instance-wide key/value settings shared across processes. First use: the
scheduler pause flag toggled by `flask scheduler-stop` / `scheduler-start`.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '019'
down_revision = '018'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'app_settings',
        sa.Column('key', sa.String(100), primary_key=True),
        sa.Column('value', postgresql.JSONB(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table('app_settings')
