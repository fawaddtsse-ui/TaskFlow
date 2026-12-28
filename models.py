from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(32), unique=True, nullable=False, index=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    tasks = db.relationship("Task", back_populates="owner", cascade="all, delete-orphan")
    shares = db.relationship("TaskShare", back_populates="user", cascade="all, delete-orphan")
    notifications = db.relationship(
        "Notification", back_populates="user", cascade="all, delete-orphan"
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Task(db.Model):
    __table_args__ = (
        db.Index("ix_task_owner_completed_due", "owner_id", "completed", "due_date"),
        db.Index("ix_task_owner_completed_at", "owner_id", "completed_at"),
        db.CheckConstraint(
            "priority IN ('low', 'medium', 'high')", name="ck_task_priority"
        ),
        db.CheckConstraint(
            "recurrence IS NULL OR recurrence IN ('daily', 'weekly', 'monthly')",
            name="ck_task_recurrence",
        ),
        db.UniqueConstraint("recurrence_source_id", name="uq_task_recurrence_source"),
    )

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False, default="")
    priority = db.Column(db.String(16), nullable=False, default="medium")
    category = db.Column(db.String(80), nullable=False, default="General", index=True)
    due_date = db.Column(db.Date, nullable=True, index=True)
    completed = db.Column(db.Boolean, nullable=False, default=False, index=True)
    completed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    recurrence = db.Column(db.String(16), nullable=True)
    recurrence_source_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="SET NULL"), nullable=True
    )
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    owner = db.relationship("User", back_populates="tasks", foreign_keys=[owner_id])
    shares = db.relationship(
        "TaskShare", back_populates="task", cascade="all, delete-orphan"
    )
    attachments = db.relationship(
        "Attachment", back_populates="task", cascade="all, delete-orphan"
    )
    subtasks = db.relationship(
        "Subtask",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="Subtask.position, Subtask.id",
    )
    tags = db.relationship(
        "TaskTag",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="TaskTag.name",
    )
    recurrence_source = db.relationship(
        "Task", remote_side=[id], foreign_keys=[recurrence_source_id]
    )
    dependencies = db.relationship(
        "TaskDependency",
        back_populates="task",
        cascade="all, delete-orphan",
        primaryjoin="Task.id == TaskDependency.task_id",
    )
    dependents = db.relationship(
        "TaskDependency",
        back_populates="depends_on",
        cascade="all, delete-orphan",
        primaryjoin="Task.id == TaskDependency.depends_on_id",
    )


class TaskDependency(db.Model):
    """A "blocked by" edge: task cannot complete until depends_on completes."""

    __table_args__ = (
        db.UniqueConstraint("task_id", "depends_on_id", name="uq_task_dependency"),
        db.CheckConstraint(
            "task_id != depends_on_id", name="ck_task_dependency_not_self"
        ),
        db.Index("ix_task_dependency_task", "task_id"),
        db.Index("ix_task_dependency_depends_on", "depends_on_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(
        db.Integer,
        db.ForeignKey("task.id", ondelete="CASCADE"),
        nullable=False,
    )
    depends_on_id = db.Column(
        db.Integer,
        db.ForeignKey("task.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    task = db.relationship(
        "Task", back_populates="dependencies", foreign_keys=[task_id]
    )
    depends_on = db.relationship(
        "Task", back_populates="dependents", foreign_keys=[depends_on_id]
    )


class TaskShare(db.Model):
    __table_args__ = (
        db.UniqueConstraint("task_id", "user_id", name="uq_task_share_user"),
        db.CheckConstraint(
            "permission IN ('viewer', 'editor')", name="ck_task_share_permission"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="CASCADE"), nullable=False
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    permission = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    task = db.relationship("Task", back_populates="shares")
    user = db.relationship("User", back_populates="shares")


class Attachment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="CASCADE"), nullable=False, index=True
    )
    uploaded_by_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="RESTRICT"), nullable=False
    )
    storage_key = db.Column(db.String(255), unique=True, nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(100), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    task = db.relationship("Task", back_populates="attachments")
    uploaded_by = db.relationship("User")


class Notification(db.Model):
    __table_args__ = (
        db.Index("ix_notification_user_read_created", "user_id", "read_at", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    task_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="SET NULL"), nullable=True
    )
    dedupe_key = db.Column(db.String(255), unique=True, nullable=True)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    read_at = db.Column(db.DateTime(timezone=True), nullable=True)
    email_sent_at = db.Column(db.DateTime(timezone=True), nullable=True)

    user = db.relationship("User", back_populates="notifications")
    task = db.relationship("Task")


class Subtask(db.Model):
    __table_args__ = (db.Index("ix_subtask_task_position", "task_id", "position", "id"),)

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="CASCADE"), nullable=False
    )
    title = db.Column(db.String(200), nullable=False)
    completed = db.Column(db.Boolean, nullable=False, default=False)
    position = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    task = db.relationship("Task", back_populates="subtasks")


class TaskTag(db.Model):
    __table_args__ = (
        db.UniqueConstraint("task_id", "name", name="uq_task_tag_name"),
        db.Index("ix_task_tag_name", "name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(
        db.Integer, db.ForeignKey("task.id", ondelete="CASCADE"), nullable=False
    )
    name = db.Column(db.String(40), nullable=False)

    task = db.relationship("Task", back_populates="tags")


class TaskTemplate(db.Model):
    __table_args__ = (db.Index("ix_task_template_owner", "owner_id", "id"),)

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    name = db.Column(db.String(80), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False, default="")
    priority = db.Column(db.String(16), nullable=False, default="medium")
    category = db.Column(db.String(80), nullable=False, default="General")
    recurrence = db.Column(db.String(16), nullable=True)
    tags = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class ActivityLog(db.Model):
    __table_args__ = (db.Index("ix_activity_task_created", "task_id", "created_at"),)

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, nullable=True)
    task_title = db.Column(db.String(200), nullable=False)
    actor_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    actor_username = db.Column(db.String(32), nullable=True)
    action = db.Column(db.String(40), nullable=False)
    details = db.Column(db.String(500), nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class QueryCache(db.Model):
    __table_args__ = (db.Index("ix_query_cache_expiry", "expires_at"),)

    key = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    payload = db.Column(db.JSON, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)


class StatsCache(db.Model):
    user_id = db.Column(
        db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    payload = db.Column(db.JSON, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
