"""S3 leases, invocations, approval bindings and model response journal."""

import sqlalchemy as sa
from alembic import op

revision = "0005_harness"
down_revision = "0004_agent"
branch_labels = None
depends_on = None


def upgrade():
    for column in [
        sa.Column("pause_requested", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("lease_owner", sa.String(64)),
        sa.Column("lease_version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lease_until", sa.Float, nullable=False, server_default="0"),
        sa.Column("active_seconds", sa.Float, nullable=False, server_default="0"),
        sa.Column("model_inflight", sa.Boolean, nullable=False, server_default=sa.false()),
    ]:
        op.add_column("agent_runs", column)
    op.create_table(
        "tool_invocations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(64), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("tool_call_id", sa.String(200), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("version", sa.String(30), nullable=False),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("args", sa.JSON, nullable=False),
        sa.Column("args_hash", sa.String(64), nullable=False),
        sa.Column("read_only", sa.Boolean, nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("result", sa.JSON),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("run_id", "tool_call_id"),
    )
    op.create_index("ix_tool_invocations_run_id", "tool_invocations", ["run_id"])
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(64), sa.ForeignKey("tool_invocations.id"), primary_key=True),
        sa.Column("run_id", sa.String(64), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("args_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON, nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("expires_at", sa.Float, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    for col in ("run_id", "user_id"):
        op.create_index("ix_approvals_" + col, "approvals", [col])
    op.create_table(
        "model_responses",
        sa.Column("run_id", sa.String(64), sa.ForeignKey("agent_runs.id"), primary_key=True),
        sa.Column("step", sa.String(40), primary_key=True),
        sa.Column("response", sa.JSON, nullable=False),
    )


def downgrade():
    for table in ("model_responses", "approvals", "tool_invocations"):
        op.drop_table(table)
    for col in (
        "model_inflight",
        "active_seconds",
        "lease_until",
        "lease_version",
        "lease_owner",
        "pause_requested",
    ):
        op.drop_column("agent_runs", col)
