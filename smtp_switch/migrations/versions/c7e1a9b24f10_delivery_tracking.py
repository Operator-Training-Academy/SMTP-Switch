"""Provider delivery status and event history."""
import sqlalchemy as sa
from alembic import op

revision = "c7e1a9b24f10"
down_revision = "ab41d1bc29ee"


def upgrade():
    op.add_column("messages", sa.Column(
        "provider_status", sa.String(32), nullable=False, server_default="unavailable"))
    op.create_table(
        "delivery_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("recipient", sa.String(320)),
        sa.Column("external_id", sa.String(255)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_delivery_events_message_id", "delivery_events", ["message_id"])
    op.create_index("ix_delivery_events_created_at", "delivery_events", ["created_at"])
    op.create_index("ix_delivery_events_source_external", "delivery_events",
                    ["source", "external_id"], unique=True)


def downgrade():
    op.drop_index("ix_delivery_events_source_external", table_name="delivery_events")
    op.drop_index("ix_delivery_events_created_at", table_name="delivery_events")
    op.drop_index("ix_delivery_events_message_id", table_name="delivery_events")
    op.drop_table("delivery_events")
    op.drop_column("messages", "provider_status")
