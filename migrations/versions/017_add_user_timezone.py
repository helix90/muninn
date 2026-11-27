"""Add user timezone preference

Revision ID: 017
Revises: 016

Adds a nullable ``timezone`` column (IANA name) to users.  NULL means "use the
instance default from the TIMEZONE environment variable".
"""
from alembic import op
import sqlalchemy as sa

revision = '017'
down_revision = '016'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('timezone', sa.String(64), nullable=True))


def downgrade():
    op.drop_column('users', 'timezone')
