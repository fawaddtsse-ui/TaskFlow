"""Add Karken 1.2 productivity tables and query indexes

Revision ID: 7d3a91c4b2e8
Revises: 0c5a61db25f8
Create Date: 2026-12-26 11:48:00

"""
from alembic import op
import sqlalchemy as sa


revision = "7d3a91c4b2e8"
down_revision = "0c5a61db25f8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "subtask",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "task_id",
            sa.Integer(),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_subtask_task_position", "subtask", ["task_id", "position", "id"])

    op.create_table(
        "task_tag",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "task_id",
            sa.Integer(),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.UniqueConstraint("task_id", "name", name="uq_task_tag_name"),
    )
    op.create_index("ix_task_tag_name", "task_tag", ["name"])

    op.create_table(
        "task_template",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("category", sa.String(length=80), nullable=False),
        sa.Column("recurrence", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_task_template_owner", "task_template", ["owner_id", "id"])

    op.create_table(
        "activity_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("task_title", sa.String(length=200), nullable=False),
        sa.Column(
            "actor_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_username", sa.String(length=32), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("details", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_activity_task_created", "activity_log", ["task_id", "created_at"])

    op.create_table(
        "query_cache",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_query_cache_expiry", "query_cache", ["expires_at"])

    op.create_table(
        "stats_cache",
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_index(
        "ix_task_owner_completed_due", "task", ["owner_id", "completed", "due_date"]
    )
    op.drop_index("ix_task_owner_id", table_name="task")
    op.drop_index("ix_notification_user_id", table_name="notification")
    op.drop_index("ix_task_share_task_id", table_name="task_share")
    op.create_index(
        "ix_notification_user_read_created",
        "notification",
        ["user_id", "read_at", "created_at"],
    )


def downgrade():
    op.drop_index("ix_notification_user_read_created", table_name="notification")
    op.drop_index("ix_task_owner_completed_due", table_name="task")
    op.create_index("ix_task_owner_id", "task", ["owner_id"])
    op.create_index("ix_notification_user_id", "notification", ["user_id"])
    op.create_index("ix_task_share_task_id", "task_share", ["task_id"])
    op.drop_index("ix_query_cache_expiry", table_name="query_cache")
    op.drop_table("stats_cache")
    op.drop_table("query_cache")
    op.drop_index("ix_activity_task_created", table_name="activity_log")
    op.drop_table("activity_log")
    op.drop_index("ix_task_template_owner", table_name="task_template")
    op.drop_table("task_template")
    op.drop_index("ix_task_tag_name", table_name="task_tag")
    op.drop_table("task_tag")
    op.drop_index("ix_subtask_task_position", table_name="subtask")
    op.drop_table("subtask")
