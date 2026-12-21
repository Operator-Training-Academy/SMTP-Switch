"""Application settings and submission counters."""
import sqlalchemy as sa
from alembic import op

revision = '8d5d330daf01'
down_revision = '35c43efca570'


def upgrade():
    op.create_table('submission_policies',
        sa.Column('message_id', sa.Integer(), sa.ForeignKey('messages.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('providers', sa.JSON(), nullable=False))
    op.create_table('application_profiles',
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('options', sa.JSON(), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('period', sa.String(16), nullable=False),
        sa.Column('minute_count', sa.Integer(), nullable=False),
        sa.Column('day_count', sa.Integer(), nullable=False),
        sa.Column('month_count', sa.Integer(), nullable=False))


def downgrade():
    op.drop_table('submission_policies')
    op.drop_table('application_profiles')
