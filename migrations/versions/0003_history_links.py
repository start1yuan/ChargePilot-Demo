"""Explicit synthetic user links without inventing source user identity."""

import sqlalchemy as sa
from alembic import op

revision = "0003_history_links"
down_revision = "0002_business"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "simulated_history_links",
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column(
            "transaction_id",
            sa.String(64),
            sa.ForeignKey("historical_transactions.id"),
            primary_key=True,
        ),
        sa.Column("mapping_source", sa.String(60), nullable=False),
        sa.Column("simulated", sa.Boolean, nullable=False),
    )


def downgrade():
    op.drop_table("simulated_history_links")
