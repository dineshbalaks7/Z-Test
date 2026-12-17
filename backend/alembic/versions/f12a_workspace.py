"""Local assistant conversations and exact-scope retest approvals.

Revision ID: f12a_workspace
Revises: 3ede8502752f
"""
from alembic import op
import sqlalchemy as sa
revision = "f12a_workspace"
down_revision = "3ede8502752f"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("assistant_conversations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False, index=True),
        sa.Column("application_id", sa.String(32), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("execution_id", sa.String(32), sa.ForeignKey("test_executions.id"), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=False))
    op.create_table("workspace_action_approvals",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False, index=True),
        sa.Column("execution_id", sa.String(32), sa.ForeignKey("test_executions.id"), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False))


def downgrade():
    op.drop_table("workspace_action_approvals")
    op.drop_table("assistant_conversations")
