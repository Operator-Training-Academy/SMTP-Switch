"""Encrypted provider definitions and non-secret dashboard preferences."""
import sqlalchemy as sa
from alembic import op

revision = '35c43efca570'
down_revision = '04043399b769'


def upgrade():
    op.create_table('managed_providers',
                    sa.Column('name', sa.String(64), primary_key=True),
                    sa.Column('encrypted_config', sa.Text(), nullable=False))
    op.create_table('preferences',
                    sa.Column('key', sa.String(255), primary_key=True),
                    sa.Column('value', sa.JSON(), nullable=False))


def downgrade():
    op.drop_table('preferences')
    op.drop_table('managed_providers')
