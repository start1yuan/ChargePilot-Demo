"""Initialize S0 schema and enable PostGIS on PostgreSQL."""

import sqlalchemy as sa
from alembic import op

revision = "0001_bootstrap"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.create_table(
        "bootstrap_state",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("schema_label", sa.String(64), nullable=False),
        sa.Column("simulation_only", sa.Boolean, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.bulk_insert(
        sa.table(
            "bootstrap_state",
            sa.column("id", sa.Integer),
            sa.column("schema_label", sa.String),
            sa.column("simulation_only", sa.Boolean),
        ),
        [{"id": 1, "schema_label": "S0 bootstrap", "simulation_only": True}],
    )


def downgrade():
    op.drop_table("bootstrap_state")
    # Never drop a potentially shared PostGIS extension during rollback.
