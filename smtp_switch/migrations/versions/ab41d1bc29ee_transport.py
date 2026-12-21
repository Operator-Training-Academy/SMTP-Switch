"""Persist transport attempts and account cooldowns."""
import sqlalchemy as sa
from alembic import op

revision = 'ab41d1bc29ee'
down_revision = '8d5d330daf01'


def upgrade():
    op.create_table('handoffs',
        sa.Column('attempt_id', sa.Integer(), sa.ForeignKey('delivery_attempts.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('transport', sa.String(16), nullable=False),
        sa.Column('token', sa.String(36), nullable=False, unique=True),
        sa.Column('http_status', sa.Integer()),
        sa.Column('remote_id', sa.String(255)))
    op.create_table('provider_cooldowns',
        sa.Column('provider', sa.String(64), primary_key=True),
        sa.Column('until', sa.DateTime(), nullable=False))


def downgrade():
    op.drop_table('provider_cooldowns')
    op.drop_table('handoffs')
