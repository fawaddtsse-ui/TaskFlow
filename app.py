import calendar
import csv
import hashlib
import io
import json
import os
import re
import secrets
import smtplib
import ssl
import uuid
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode

from email_validator import EmailNotValidError, validate_email
from flask import (
    Flask,
    current_app,
    jsonify,
    redirect,
    render_template,
    Response,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import (
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_wtf.csrf import CSRFError, generate_csrf
from sqlalchemy import case, delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

from arena_client import (
    ArenaError,
    arena_client_from_config,
    normalize_arena_base_url,
)
from extensions import csrf, db, login_manager, migrate
from models import (
    ActivityLog,
    Attachment,
    Notification,
    QueryCache,
    StatsCache,
    Subtask,
    Task,
    TaskDependency,
    TaskShare,
    TaskTag,
    TaskTemplate,
    User,
    utcnow,
)
from storage import attachment_storage


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
APP_NAME = "Karken"
APP_VERSION = "1.4"
VALID_PRIORITIES = {"low", "medium", "high"}
VALID_RECURRENCES = {"daily", "weekly", "monthly"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 50
READ_CACHE_TTL = timedelta(seconds=15)
TASK_FIELDS = {
    "title",
    "description",
    "priority",
    "category",
    "due_date",
    "completed",
    "recurrence",
    "tags",
}
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
ALLOWED_FILE_TYPES = {
    ".pdf": ("application/pdf", lambda data: data.startswith(b"%PDF-")),
    ".png": ("image/png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    ".jpg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".gif": ("image/gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
    ".webp": (
        "image/webp",
        lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
    ),
    ".txt": (
        "text/plain",
        lambda data: b"\x00" not in data and _is_utf8(data),
    ),
    ".csv": (
        "text/csv",
        lambda data: b"\x00" not in data and _is_utf8(data),
    ),
}


def _is_utf8(data):
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _database_uri(value):
    if not value:
        return f"sqlite:///{BASE_DIR / 'instance' / 'kraken.db'}"
    value = str(value)
    if value == ":memory:":
        return "sqlite:///:memory:"
    if value.startswith(("sqlite:", "postgresql+psycopg:")):
        return value
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value[len("postgres://") :]
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://") :]
    return f"sqlite:///{Path(value).expanduser().resolve()}"


def _env_positive_float(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a number.") from None
    if value <= 0:
        raise RuntimeError(f"{name} must be positive.")
    return value


def _read_json():
    if not request.is_json:
        raise ValueError("Content-Type must be application/json.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object.")
    return payload


def _error(message, status=400):
    return jsonify(error=message), status


def _user_json(user):
    return {"id": user.id, "username": user.username, "email": user.email}


def _task_permission(task):
    if task.owner_id == current_user.id:
        return "owner"
    for share in task.shares:
        if share.user_id == current_user.id:
            return share.permission
    return None


def _task_json(task):
    permission = _task_permission(task)
    subtasks = task.subtasks
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "priority": task.priority,
        "category": task.category,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "completed": bool(task.completed),
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "blocked_by": [dep.depends_on_id for dep in task.dependencies],
        "blocking": [dep.task_id for dep in task.dependents],
        "is_blocked": any(
            dep.depends_on is not None and not dep.depends_on.completed
            for dep in task.dependencies
        ),
        "recurrence": task.recurrence,
        "tags": [tag.name for tag in task.tags],
        "subtask_count": len(subtasks),
        "completed_subtask_count": sum(subtask.completed for subtask in subtasks),
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
        "owner": task.owner.username if task.owner else "Migrated tasks",
        "permission": permission,
        "can_edit": permission in {"owner", "editor"},
        "can_share": permission == "owner",
        "can_delete": permission == "owner",
        "attachment_count": len(task.attachments),
    }


def _notification_json(notification):
    return {
        "id": notification.id,
        "task_id": notification.task_id,
        "title": notification.title,
        "message": notification.message,
        "created_at": notification.created_at.isoformat(),
        "read": notification.read_at is not None,
    }


def _validate_task(payload, current=None):
    unknown = set(payload) - TASK_FIELDS
    if unknown:
        raise ValueError(f"Unsupported field: {sorted(unknown)[0]}.")
    if current is None and "title" not in payload:
        raise ValueError("Title is required.")
    if current is not None and not payload:
        raise ValueError("At least one task field is required.")

    values = {}
    title = payload.get("title", current.title if current else None)
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Title is required and must not be blank.")
    if len(title.strip()) > 200:
        raise ValueError("Title must be 200 characters or fewer.")
    values["title"] = title.strip()

    description = payload.get("description", current.description if current else "")
    if not isinstance(description, str):
        raise ValueError("Description must be a string.")
    if len(description) > 5000:
        raise ValueError("Description must be 5000 characters or fewer.")
    values["description"] = description.strip()

    priority = payload.get("priority", current.priority if current else "medium")
    if not isinstance(priority, str) or priority not in VALID_PRIORITIES:
        raise ValueError("Priority must be low, medium, or high.")
    values["priority"] = priority

    category = payload.get("category", current.category if current else "General")
    if not isinstance(category, str):
        raise ValueError("Category must be a string.")
    category = category.strip() or "General"
    if len(category) > 80:
        raise ValueError("Category must be 80 characters or fewer.")
    values["category"] = category

    due_date = payload.get("due_date", current.due_date if current else None)
    if due_date == "":
        due_date = None
    if due_date is not None and not isinstance(due_date, date):
        if not isinstance(due_date, str):
            raise ValueError("Due date must use YYYY-MM-DD format.")
        try:
            parsed_due_date = date.fromisoformat(due_date)
        except ValueError as error:
            raise ValueError("Due date must use YYYY-MM-DD format.") from error
        if parsed_due_date.isoformat() != due_date:
            raise ValueError("Due date must use YYYY-MM-DD format.")
        due_date = parsed_due_date
    values["due_date"] = due_date

    completed = payload.get("completed", current.completed if current else False)
    if not isinstance(completed, bool):
        raise ValueError("Completed must be a boolean.")
    values["completed"] = completed

    recurrence = payload.get("recurrence", current.recurrence if current else None)
    if recurrence == "":
        recurrence = None
    if recurrence is not None and (
        not isinstance(recurrence, str) or recurrence not in VALID_RECURRENCES
    ):
        raise ValueError("Recurrence must be daily, weekly, monthly, or null.")
    values["recurrence"] = recurrence

    tags = payload.get(
        "tags",
        [tag.name for tag in current.tags] if current is not None else [],
    )
    if not isinstance(tags, list) or len(tags) > 20:
        raise ValueError("Tags must be a list containing at most 20 items.")
    normalized_tags = []
    seen_tags = set()
    for tag in tags:
        if not isinstance(tag, str) or not tag.strip() or len(tag.strip()) > 40:
            raise ValueError("Each tag must be a non-empty string of 40 characters or fewer.")
        tag = tag.strip()
        normalized = tag.casefold()
        if normalized not in seen_tags:
            normalized_tags.append(tag)
            seen_tags.add(normalized)
    values["tags"] = normalized_tags
    return values


def _next_due_date(due_date, recurrence):
    if due_date is None:
        return None
    if recurrence == "daily":
        return due_date + timedelta(days=1)
    if recurrence == "weekly":
        return due_date + timedelta(weeks=1)
    month_index = due_date.month % 12 + 1
    year = due_date.year + (due_date.month == 12)
    return date(year, month_index, min(due_date.day, calendar.monthrange(year, month_index)[1]))


WEEKDAY_TOKENS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}


def _parse_quick_add(text, today=None):
    """Parse shorthand task text into task values.

    Supported tokens anywhere in the text: ``#tag``, ``!high``/``!medium``/
    ``!low``, ``@Category``, ``today``, ``tomorrow``, weekday names
    (``friday``), ``in 3d``/``in 3 days``/``in 2w``/``in 2 weeks``, and
    explicit ``YYYY-MM-DD`` dates. Remaining words form the title.
    """
    if not isinstance(text, str):
        raise ValueError("Quick-add text must be a string.")
    today = today or date.today()
    title_words = []
    tags = []
    seen_tags = set()
    priority = None
    category = None
    due_date = None
    tokens = text.split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        lowered = token.lower()
        if lowered.startswith("#") and len(token) > 1:
            tag = token[1:].strip(",")
            if not tag or len(tag) > 40:
                raise ValueError("Quick-add tags must be 40 characters or fewer.")
            normalized = tag.casefold()
            if normalized not in seen_tags and len(tags) < 20:
                seen_tags.add(normalized)
                tags.append(tag)
            continue
        if lowered.startswith("!") and lowered[1:] in VALID_PRIORITIES:
            priority = lowered[1:]
            continue
        if lowered.startswith("@") and len(token) > 1:
            category = token[1:].strip(",")
            if len(category) > 80:
                raise ValueError(
                    "Quick-add category must be 80 characters or fewer."
                )
            continue
        if lowered == "today":
            due_date = today
            continue
        if lowered == "tomorrow":
            due_date = today + timedelta(days=1)
            continue
        if lowered in WEEKDAY_TOKENS:
            due_date = today + timedelta(
                days=(WEEKDAY_TOKENS[lowered] - today.weekday()) % 7
            )
            continue
        if lowered == "on" and index < len(tokens):
            following = tokens[index].lower()
            if (
                following in WEEKDAY_TOKENS
                or following in {"today", "tomorrow"}
                or re.fullmatch(r"\d{4}-\d{2}-\d{2}", following)
            ):
                continue
        relative_days = None
        compact = re.fullmatch(r"in(\d+)([dw])", lowered)
        if compact:
            relative_days = int(compact.group(1)) * (
                7 if compact.group(2) == "w" else 1
            )
        elif lowered == "in" and index < len(tokens):
            spaced = re.fullmatch(
                r"(\d+)(d|w|day|days|week|weeks)", tokens[index].lower()
            )
            if spaced:
                relative_days = int(spaced.group(1)) * (
                    7 if spaced.group(2).startswith("w") else 1
                )
                index += 1
            else:
                amount = re.fullmatch(r"\d+", tokens[index].lower())
                if amount and index + 1 < len(tokens):
                    unit = tokens[index + 1].lower()
                    if unit in {"d", "day", "days", "w", "week", "weeks"}:
                        relative_days = int(amount.group(0)) * (
                            7 if unit.startswith("w") else 1
                        )
                        index += 2
        if relative_days is not None:
            if relative_days > 3650:
                raise ValueError(
                    "Quick-add relative dates are limited to about 10 years."
                )
            due_date = today + timedelta(days=relative_days)
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
            try:
                due_date = date.fromisoformat(token)
            except ValueError as error:
                raise ValueError(
                    "Quick-add dates must use YYYY-MM-DD format."
                ) from error
            continue
        title_words.append(token)
    title = " ".join(title_words).strip()
    if not title:
        raise ValueError("Quick-add text must include a task title.")
    if len(title) > 200:
        raise ValueError("Title must be 200 characters or fewer.")
    return {
        "title": title,
        "priority": priority or "medium",
        "category": category or "General",
        "due_date": due_date,
        "tags": tags,
    }


def _ics_escape(value):
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\n")
        .replace("\n", "\\n")
    )


def _ics_fold(line):
    if len(line) <= 75:
        return [line]
    folded = [line[:75]]
    rest = line[75:]
    while rest:
        folded.append(" " + rest[:74])
        rest = rest[74:]
    return folded


def _visible_tasks_query():
    return select(Task).where(
        or_(
            Task.owner_id == current_user.id,
            Task.shares.any(TaskShare.user_id == current_user.id),
        )
    )


def _task_load_options():
    return (
        selectinload(Task.owner),
        selectinload(Task.shares).selectinload(TaskShare.user),
        selectinload(Task.attachments).selectinload(Attachment.uploaded_by),
        selectinload(Task.tags),
        selectinload(Task.subtasks),
        selectinload(Task.dependencies).selectinload(TaskDependency.depends_on),
        selectinload(Task.dependents),
    )


def _get_accessible_task(task_id):
    task = db.session.scalar(
        select(Task).options(*_task_load_options()).where(Task.id == task_id)
    )
    if task is None:
        return None, None, _error("Task not found.", 404)
    permission = _task_permission(task)
    if permission is None:
        return None, None, _error("Task not found.", 404)
    return task, permission, None


def _apply_task_tags(task, names):
    task.tags = [TaskTag(name=name) for name in names]


def _is_blocked(task):
    return any(
        dep.depends_on is not None and not dep.depends_on.completed
        for dep in task.dependencies
    )


def _would_create_cycle(task_id, depends_on_id):
    """True if making task depend on depends_on would create a cycle."""
    seen = set()
    stack = [depends_on_id]
    while stack:
        current = stack.pop()
        if current == task_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(
            db.session.scalars(
                select(TaskDependency.depends_on_id).where(
                    TaskDependency.task_id == current
                )
            ).all()
        )
    return False


def _template_tag_list(template):
    try:
        parsed = json.loads(template.tags or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _record_activity(task, action, details=""):
    db.session.add(
        ActivityLog(
            task_id=task.id,
            task_title=task.title,
            actor_id=current_user.id if current_user.is_authenticated else None,
            actor_username=current_user.username if current_user.is_authenticated else None,
            action=action,
            details=details[:500],
        )
    )


def _invalidate_read_caches():
    db.session.execute(delete(QueryCache))
    db.session.execute(delete(StatsCache))


def _task_query_cache_key():
    query = urlencode(sorted(request.args.items()))
    digest = hashlib.sha256(f"{current_user.id}:{query}".encode()).hexdigest()
    return digest


def _cached_stats():
    cached = db.session.scalar(
        select(StatsCache).where(
            StatsCache.user_id == current_user.id,
            StatsCache.expires_at > utcnow(),
        )
    )
    return cached.payload if cached is not None else None


def _cache_is_fresh(cache_entry):
    if cache_entry is None:
        return False
    expires_at = cache_entry.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > utcnow()


def _parse_positive_int(value, name, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be a positive integer.") from error
    if parsed < 1 or (maximum is not None and parsed > maximum):
        if maximum is not None:
            raise ValueError(f"{name} must be between 1 and {maximum}.")
        raise ValueError(f"{name} must be a positive integer.")
    return parsed


def _subtask_json(subtask):
    return {
        "id": subtask.id,
        "task_id": subtask.task_id,
        "title": subtask.title,
        "completed": bool(subtask.completed),
        "position": subtask.position,
    }


def _safe_next_task(task):
    next_date = _next_due_date(task.due_date, task.recurrence)
    next_task = Task(
        owner_id=task.owner_id,
        title=task.title,
        description=task.description,
        priority=task.priority,
        category=task.category,
        due_date=next_date,
        recurrence=task.recurrence,
        recurrence_source_id=task.id,
    )
    next_task.tags = [TaskTag(name=tag.name) for tag in task.tags]
    return next_task


def _like_pattern(value):
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _parse_date_filter(value, name):
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} must use YYYY-MM-DD format.") from error
    if parsed.isoformat() != value:
        raise ValueError(f"{name} must use YYYY-MM-DD format.")
    return parsed


def _send_email(recipient, subject, body):
    host = current_app.config.get("SMTP_HOST")
    if not host:
        return False
    sender = current_app.config.get("SMTP_FROM")
    username = current_app.config.get("SMTP_USERNAME")
    password = current_app.config.get("SMTP_PASSWORD")
    if not sender:
        raise RuntimeError("SMTP_FROM is required when SMTP_HOST is configured.")
    if bool(username) != bool(password):
        raise RuntimeError("SMTP_USERNAME and SMTP_PASSWORD must be configured together.")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)

    context = ssl.create_default_context()
    if current_app.config["SMTP_USE_SSL"]:
        client = smtplib.SMTP_SSL(
            host, current_app.config["SMTP_PORT"], context=context, timeout=20
        )
    else:
        client = smtplib.SMTP(host, current_app.config["SMTP_PORT"], timeout=20)
    with client:
        if current_app.config["SMTP_USE_TLS"] and not current_app.config["SMTP_USE_SSL"]:
            client.starttls(context=context)
        if username:
            client.login(username, password)
        client.send_message(message)
    return True


def _run_due_reminders():
    today = datetime.now(timezone.utc).date()
    tasks = db.session.scalars(
        select(Task)
        .options(selectinload(Task.owner))
        .options(selectinload(Task.shares).selectinload(TaskShare.user))
        .where(
            Task.completed.is_(False),
            Task.owner_id.is_not(None),
            Task.due_date.is_not(None),
            Task.due_date <= today,
        )
    ).all()
    recipients_by_key = {}
    for task in tasks:
        recipients = {task.owner.id: task.owner}
        recipients.update({share.user.id: share.user for share in task.shares})
        for recipient in recipients.values():
            key = f"due:{task.id}:{task.due_date.isoformat()}:{recipient.id}"
            recipients_by_key[key] = (task, recipient)

    existing = {}
    dedupe_keys = list(recipients_by_key)
    for start in range(0, len(dedupe_keys), 500):
        existing.update(
            {
                notification.dedupe_key: notification
                for notification in db.session.scalars(
                    select(Notification).where(
                        Notification.dedupe_key.in_(dedupe_keys[start : start + 500])
                    )
                ).all()
            }
        )
    notifications_to_email = []
    created_count = 0

    for dedupe_key, (task, recipient) in recipients_by_key.items():
        notification = existing.get(dedupe_key)
        if notification is None:
            notification = Notification(
                user_id=recipient.id,
                task_id=task.id,
                dedupe_key=dedupe_key,
                title="Task due",
                message=f'"{task.title}" is due {task.due_date.isoformat()}.',
            )
            db.session.add(notification)
            created_count += 1
        if notification.email_sent_at is None:
            notifications_to_email.append((notification, recipient.email))

    db.session.commit()
    if current_app.config.get("SMTP_HOST"):
        for notification, email in notifications_to_email:
            _send_email(email, notification.title, notification.message)
            notification.email_sent_at = utcnow()
            db.session.commit()
    return created_count


def create_app(test_config=None):
    app = Flask(__name__)
    app_env = os.environ.get("APP_ENV", "development").lower()
    secret_key = os.environ.get("SECRET_KEY")
    if app_env == "production" and not secret_key:
        raise RuntimeError("SECRET_KEY must be configured in production.")

    app.config.from_mapping(
        SECRET_KEY=secret_key or secrets.token_hex(32),
        APP_NAME=APP_NAME,
        APP_VERSION=APP_VERSION,
        SQLALCHEMY_DATABASE_URI=_database_uri(
            os.environ.get("DATABASE_URL")
            or os.environ.get("KRAKEN_DATABASE")
            or os.environ.get("TASKFLOW_DATABASE")
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        MAX_ATTACHMENT_SIZE=MAX_ATTACHMENT_SIZE,
        MAX_CONTENT_LENGTH=MAX_ATTACHMENT_SIZE + 64 * 1024,
        UPLOAD_FOLDER=os.environ.get(
            "UPLOAD_FOLDER", str(BASE_DIR / "instance" / "uploads")
        ),
        KARKEN_STORAGE_BACKEND=os.environ.get(
            "KARKEN_STORAGE_BACKEND",
            os.environ.get(
                "KRAKEN_STORAGE_BACKEND",
                os.environ.get("TASKFLOW_STORAGE_BACKEND", "local"),
            ),
        ).lower(),
        S3_BUCKET=os.environ.get("S3_BUCKET"),
        S3_ENDPOINT_URL=os.environ.get("S3_ENDPOINT_URL"),
        S3_REGION=os.environ.get("S3_REGION"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(
            os.environ.get(
                "KARKEN_COOKIE_SECURE",
                os.environ.get(
                    "KRAKEN_COOKIE_SECURE",
                    os.environ.get("TASKFLOW_COOKIE_SECURE", ""),
                ),
            ).lower()
            == "true"
            or app_env == "production"
        ),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        SESSION_REFRESH_EACH_REQUEST=False,
        SMTP_HOST=os.environ.get("SMTP_HOST"),
        SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USERNAME=os.environ.get("SMTP_USERNAME"),
        SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD"),
        SMTP_FROM=os.environ.get("SMTP_FROM"),
        SMTP_USE_TLS=os.environ.get("SMTP_USE_TLS", "true").lower() == "true",
        SMTP_USE_SSL=os.environ.get("SMTP_USE_SSL", "false").lower() == "true",
        # Optional Arena AI API integration. Leave ARENA_API_KEY unset/empty
        # to disable it; the key is read from the environment only and is
        # never exposed through the API.
        ARENA_API_KEY=os.environ.get("ARENA_API_KEY", "").strip() or None,
        ARENA_BASE_URL=os.environ.get("ARENA_BASE_URL", "https://api.arena.ai/v1"),
        ARENA_MODEL=os.environ.get("ARENA_MODEL") or "arena-auto",
        ARENA_TIMEOUT_SECONDS=_env_positive_float("ARENA_TIMEOUT_SECONDS", 30.0),
    )

    provided_config = dict(test_config or {})
    legacy_database = provided_config.pop("DATABASE", None)
    app.config.update(provided_config)
    if legacy_database is not None and "SQLALCHEMY_DATABASE_URI" not in provided_config:
        app.config["SQLALCHEMY_DATABASE_URI"] = _database_uri(legacy_database)

    if app.config["KARKEN_STORAGE_BACKEND"] not in {"local", "s3"}:
        raise RuntimeError("KARKEN_STORAGE_BACKEND must be local or s3.")
    if (
        app.config["KARKEN_STORAGE_BACKEND"] == "s3"
        and not app.config.get("S3_BUCKET")
    ):
        raise RuntimeError("S3_BUCKET is required when S3 storage is enabled.")
    if app.config["SMTP_USE_TLS"] and app.config["SMTP_USE_SSL"]:
        raise RuntimeError("Configure SMTP_USE_TLS or SMTP_USE_SSL, not both.")
    if app.config["SMTP_HOST"] and not app.config["SMTP_FROM"]:
        raise RuntimeError("SMTP_FROM is required when SMTP_HOST is configured.")
    try:
        app.config["ARENA_BASE_URL"] = normalize_arena_base_url(
            app.config.get("ARENA_BASE_URL")
        )
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    app.config["ARENA_MODEL"] = (
        str(app.config.get("ARENA_MODEL") or "").strip() or "arena-auto"
    )

    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"].setdefault(
            "connect_args", {"timeout": 10, "check_same_thread": False}
        )
        sqlite_path = app.config["SQLALCHEMY_DATABASE_URI"].removeprefix("sqlite:///")
        if sqlite_path != ":memory:":
            Path(sqlite_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db, compare_type=True)
    login_manager.init_app(app)
    login_manager.session_protection = "strong"
    csrf.init_app(app)

    if app.testing:
        with app.app_context():
            db.create_all()

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; form-action 'self'; "
            "base-uri 'self'; frame-ancestors 'none'; object-src 'none'",
        )
        return response

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        return _error(error.description or "CSRF validation failed.", 400)

    @app.errorhandler(404)
    def not_found(not_found_error):
        if request.path.startswith("/api/"):
            return _error("Resource not found.", not_found_error.code)
        return "Not found", 404

    @app.errorhandler(405)
    def method_not_allowed(method_error):
        if request.path.startswith("/api/"):
            return _error("Method not allowed.", method_error.code)
        return "Method not allowed", 405

    @app.errorhandler(413)
    def request_too_large(_error):
        return _error("Request body is too large.", 413)

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return _error("Authentication required.", 401)
        return redirect(url_for("index"))

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/health")
    def health():
        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok", name=APP_NAME, version=APP_VERSION)

    @app.get("/api/arena/status")
    @login_required
    def arena_status():
        # Connection metadata only; the API key is never returned.
        return jsonify(
            configured=bool(app.config.get("ARENA_API_KEY")),
            base_url=app.config["ARENA_BASE_URL"],
            model=app.config["ARENA_MODEL"],
        )

    @app.get("/api/auth/me")
    def auth_me():
        if not current_user.is_authenticated:
            return jsonify(authenticated=False, user=None)
        return jsonify(authenticated=True, user=_user_json(current_user))

    @app.post("/api/auth/register")
    def register():
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        username = payload.get("username")
        email = payload.get("email")
        password = payload.get("password")
        if not isinstance(username, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{3,32}", username.strip()
        ):
            return _error("Username must be 3–32 letters, numbers, dots, underscores, or hyphens.")
        if not isinstance(email, str) or len(email) > 254:
            return _error("A valid email address is required.")
        try:
            email = validate_email(email.strip(), check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            return _error("A valid email address is required.")
        if not isinstance(password, str) or not 12 <= len(password) <= 128:
            return _error("Password must be between 12 and 128 characters.")
        username = username.strip().lower()
        user = User(username=username, email=email)
        user.set_password(password)
        first_user = (db.session.scalar(select(func.count(User.id))) or 0) == 0
        db.session.add(user)
        try:
            db.session.flush()
            if first_user:
                db.session.execute(
                    update(Task)
                    .where(Task.owner_id.is_(None))
                    .values(owner_id=user.id)
                )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _error("Username or email is already registered.", 409)
        session.clear()
        login_user(user, fresh=True)
        token = generate_csrf()
        return jsonify(user=_user_json(user), csrf_token=token), 201

    @app.post("/api/auth/login")
    def login():
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        identity = payload.get("identity")
        password = payload.get("password")
        if (
            not isinstance(identity, str)
            or len(identity) > 254
            or not isinstance(password, str)
            or len(password) > 128
        ):
            return _error("Identity and password are required.")
        identity = identity.strip().lower()
        user = db.session.scalar(
            select(User).where(
                or_(func.lower(User.username) == identity, func.lower(User.email) == identity)
            )
        )
        if user is None or not user.check_password(password):
            return _error("Invalid username/email or password.", 401)
        session.clear()
        login_user(user, fresh=True)
        token = generate_csrf()
        return jsonify(user=_user_json(user), csrf_token=token)

    @app.post("/api/auth/logout")
    @login_required
    def logout():
        logout_user()
        session.clear()
        token = generate_csrf()
        return jsonify(message="Logged out.", csrf_token=token)

    @app.get("/api/tasks")
    @login_required
    def list_tasks():
        try:
            page = _parse_positive_int(
                request.args.get("page", "1"), "page", maximum=1_000_000
            )
            per_page = _parse_positive_int(
                request.args.get("per_page", str(DEFAULT_PAGE_SIZE)),
                "per_page",
                maximum=MAX_PAGE_SIZE,
            )
        except ValueError as error:
            return _error(str(error))
        cache_key = _task_query_cache_key()
        cache_entry = db.session.get(QueryCache, cache_key)
        if _cache_is_fresh(cache_entry):
            return jsonify(cache_entry.payload)

        query = _visible_tasks_query().options(
            *_task_load_options(),
        )
        search = request.args.get("search", "").strip()
        title = request.args.get("title", "").strip()
        description = request.args.get("description", "").strip()
        category = request.args.get("category", "").strip()
        tag = request.args.get("tag", "").strip()
        priority = request.args.get("priority", "").strip().lower()
        status = request.args.get("status", "all").strip().lower()
        shared_user = request.args.get("shared_user", "").strip()
        if any(len(value) > 200 for value in (search, title, description, shared_user)):
            return _error("Search filters must be 200 characters or fewer.")
        if len(category) > 80:
            return _error("Category must be 80 characters or fewer.")
        if len(tag) > 40:
            return _error("Tag must be 40 characters or fewer.")
        if status not in {"all", "active", "completed", "overdue", "today", "upcoming"}:
            return _error(
                "Status must be all, active, completed, overdue, today, or upcoming."
            )
        if priority and priority not in VALID_PRIORITIES:
            return _error("Priority must be low, medium, or high.")
        try:
            due_from = _parse_date_filter(request.args.get("due_from", ""), "due_from")
            due_to = _parse_date_filter(request.args.get("due_to", ""), "due_to")
        except ValueError as error:
            return _error(str(error))
        if due_from and due_to and due_from > due_to:
            return _error("due_from must be on or before due_to.")

        if search:
            pattern = _like_pattern(search)
            query = query.where(
                or_(Task.title.ilike(pattern, escape="\\"), Task.description.ilike(pattern, escape="\\"))
            )
        if title:
            query = query.where(Task.title.ilike(_like_pattern(title), escape="\\"))
        if description:
            query = query.where(
                Task.description.ilike(_like_pattern(description), escape="\\")
            )
        if category:
            query = query.where(func.lower(Task.category) == category.lower())
        if tag:
            query = query.where(
                Task.tags.any(func.lower(TaskTag.name) == tag.casefold())
            )
        if priority:
            query = query.where(Task.priority == priority)
        if status == "active":
            query = query.where(Task.completed.is_(False))
        elif status == "completed":
            query = query.where(Task.completed.is_(True))
        elif status == "overdue":
            query = query.where(
                Task.completed.is_(False), Task.due_date < date.today()
            )
        elif status == "today":
            query = query.where(
                Task.completed.is_(False), Task.due_date == date.today()
            )
        elif status == "upcoming":
            query = query.where(
                Task.completed.is_(False),
                Task.due_date >= date.today(),
                Task.due_date <= date.today() + timedelta(days=6),
            )
        if due_from:
            query = query.where(Task.due_date >= due_from)
        if due_to:
            query = query.where(Task.due_date <= due_to)
        if shared_user:
            shared_pattern = _like_pattern(shared_user)
            query = query.where(
                Task.owner_id == current_user.id,
                Task.shares.any(
                    TaskShare.user.has(
                        or_(
                            User.username.ilike(shared_pattern, escape="\\"),
                            User.email.ilike(shared_pattern, escape="\\"),
                        )
                    )
                ),
            )
        total = db.session.scalar(
            select(func.count()).select_from(query.order_by(None).subquery())
        ) or 0
        tasks = db.session.scalars(
            query.order_by(
                Task.completed.asc(),
                Task.due_date.is_(None),
                Task.due_date.asc(),
                Task.created_at.desc(),
                Task.id.desc(),
            )
            .offset((page - 1) * per_page)
            .limit(per_page)
        ).all()
        page_count = (total + per_page - 1) // per_page
        payload = {
            "tasks": [_task_json(task) for task in tasks],
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": int(total),
                "pages": page_count,
                "has_next": page < page_count,
                "has_previous": page > 1 and page_count > 0,
            },
        }
        db.session.execute(
            delete(QueryCache).where(
                QueryCache.expires_at <= utcnow(),
                QueryCache.key != cache_key,
            )
        )
        if cache_entry is None:
            cache_entry = QueryCache(
                key=cache_key,
                user_id=current_user.id,
                payload=payload,
                expires_at=utcnow() + READ_CACHE_TTL,
            )
            db.session.add(cache_entry)
        else:
            cache_entry.payload = payload
            cache_entry.expires_at = utcnow() + READ_CACHE_TTL
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
        return jsonify(payload)

    @app.get("/api/tasks/<int:task_id>")
    @login_required
    def get_task(task_id):
        task, _permission, error = _get_accessible_task(task_id)
        if error:
            return error
        return jsonify(task=_task_json(task))

    @app.post("/api/tasks")
    @login_required
    def create_task():
        try:
            values = _validate_task(_read_json())
        except ValueError as error:
            return _error(str(error))
        tags = values.pop("tags")
        task = Task(owner_id=current_user.id, **values)
        if task.completed:
            task.completed_at = utcnow()
        _apply_task_tags(task, tags)
        db.session.add(task)
        db.session.flush()
        _record_activity(task, "created", "Task created.")
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(task=_task_json(task)), 201

    @app.post("/api/tasks/bulk")
    @login_required
    def bulk_update_tasks():
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        unknown = set(payload) - {"task_ids", "action", "priority"}
        if unknown:
            return _error(f"Unsupported field: {sorted(unknown)[0]}.")
        task_ids = payload.get("task_ids")
        action = payload.get("action")
        if not isinstance(task_ids, list) or not task_ids or len(task_ids) > 100:
            return _error("task_ids must contain between 1 and 100 task IDs.")
        if any(
            not isinstance(task_id, int) or isinstance(task_id, bool)
            for task_id in task_ids
        ):
            return _error("Each task ID must be an integer.")
        if action not in {"complete", "reopen", "delete", "set_priority"}:
            return _error(
                "Action must be complete, reopen, delete, or set_priority."
            )
        priority = payload.get("priority")
        if action == "set_priority" and priority not in VALID_PRIORITIES:
            return _error("Priority must be low, medium, or high.")

        unique_ids = list(dict.fromkeys(task_ids))
        tasks = db.session.scalars(
            select(Task)
            .options(*_task_load_options())
            .where(Task.id.in_(unique_ids))
        ).all()
        by_id = {task.id: task for task in tasks}
        updated = []
        skipped = []
        for task_id in unique_ids:
            task = by_id.get(task_id)
            permission = _task_permission(task) if task is not None else None
            if task is None or permission is None:
                skipped.append(task_id)
                continue
            if action == "delete":
                if permission != "owner":
                    skipped.append(task_id)
                    continue
                for attachment in task.attachments:
                    attachment_storage.delete(attachment.storage_key)
                _record_activity(task, "deleted", "Task deleted in bulk.")
                db.session.delete(task)
                updated.append(task_id)
                continue
            if permission == "viewer":
                skipped.append(task_id)
                continue
            changed = False
            if (
                action == "complete"
                and not task.completed
                and not _is_blocked(task)
            ):
                task.completed = True
                task.completed_at = utcnow()
                changed = True
                _record_activity(task, "completed", "Task completed in bulk.")
                if task.recurrence:
                    existing_next = db.session.scalar(
                        select(Task.id).where(
                            Task.recurrence_source_id == task.id
                        )
                    )
                    if existing_next is None:
                        db.session.add(_safe_next_task(task))
            elif action == "reopen" and task.completed:
                task.completed = False
                task.completed_at = None
                changed = True
                _record_activity(task, "updated", "Task reopened in bulk.")
            elif action == "set_priority" and task.priority != priority:
                task.priority = priority
                changed = True
                _record_activity(
                    task, "updated", f"Priority set to {priority} in bulk."
                )
            (updated if changed else skipped).append(task_id)
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(action=action, updated=updated, skipped=skipped)

    @app.post("/api/tasks/quick")
    @login_required
    def quick_create_task():
        try:
            payload = _read_json()
            unknown = set(payload) - {"text"}
            if unknown:
                raise ValueError(f"Unsupported field: {sorted(unknown)[0]}.")
            values = _parse_quick_add(payload.get("text"))
        except ValueError as error:
            return _error(str(error))
        tags = values.pop("tags")
        due_date = values.pop("due_date")
        task = Task(owner_id=current_user.id, due_date=due_date, **values)
        _apply_task_tags(task, tags)
        db.session.add(task)
        db.session.flush()
        _record_activity(task, "created", "Task created via quick add.")
        _invalidate_read_caches()
        db.session.commit()
        return (
            jsonify(
                task=_task_json(task),
                parsed={
                    "priority": task.priority,
                    "category": task.category,
                    "due_date": task.due_date.isoformat() if task.due_date else None,
                    "tags": tags,
                },
            ),
            201,
        )

    @app.post("/api/seed")
    @login_required
    def seed_tasks():
        existing = db.session.scalar(
            select(func.count(Task.id)).where(Task.owner_id == current_user.id)
        )
        if existing:
            return jsonify(created=0, message="Tasks already exist.")
        samples = [
            ("Plan the week", "Choose a few important tasks to focus on.", "high", "Planning"),
            ("Review project notes", "Collect decisions and follow-up items.", "medium", "Work"),
            ("Take a short break", "Step away from the screen for a few minutes.", "low", "Personal"),
        ]
        db.session.add_all(
            [
                Task(
                    owner_id=current_user.id,
                    title=title,
                    description=description,
                    priority=priority,
                    category=category,
                )
                for title, description, priority, category in samples
            ]
        )
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(created=len(samples), message="Sample tasks added.")

    @app.route("/api/tasks/<int:task_id>", methods=["PUT", "PATCH"])
    @login_required
    def update_task(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission == "viewer":
            return _error("Editor permission is required.", 403)
        try:
            values = _validate_task(_read_json(), current=task)
        except ValueError as error:
            return _error(str(error))

        was_completed = task.completed
        if values["completed"] and not was_completed and _is_blocked(task):
            return _error("Task is blocked by incomplete tasks.", 409)
        tags = values.pop("tags")
        changed_fields = sorted(
            name for name, value in values.items() if getattr(task, name) != value
        )
        if tags != [tag.name for tag in task.tags]:
            changed_fields.append("tags")
        for name, value in values.items():
            setattr(task, name, value)
        if not was_completed and task.completed:
            task.completed_at = utcnow()
        elif was_completed and not task.completed:
            task.completed_at = None
        if "tags" in changed_fields:
            _apply_task_tags(task, tags)
        if not was_completed and task.completed and task.recurrence:
            existing_next = db.session.scalar(
                select(Task.id).where(Task.recurrence_source_id == task.id)
            )
            if existing_next is None:
                db.session.add(_safe_next_task(task))
        if changed_fields:
            _record_activity(
                task,
                "completed" if not was_completed and task.completed else "updated",
                f"Updated fields: {', '.join(changed_fields)}.",
            )
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(task=_task_json(task))

    @app.delete("/api/tasks/<int:task_id>")
    @login_required
    def delete_task(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission != "owner":
            return _error("Only the task owner can delete a task.", 403)
        for attachment in task.attachments:
            attachment_storage.delete(attachment.storage_key)
        _record_activity(task, "deleted", "Task deleted.")
        _invalidate_read_caches()
        db.session.delete(task)
        db.session.commit()
        return jsonify(message="Task deleted.")

    @app.route("/api/tasks/<int:task_id>/subtasks", methods=["GET", "POST"])
    @login_required
    def task_subtasks(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if request.method == "GET":
            return jsonify(subtasks=[_subtask_json(item) for item in task.subtasks])
        if permission == "viewer":
            return _error("Editor permission is required.", 403)
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        title = payload.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
            return _error("Subtask title is required and must be 200 characters or fewer.")
        if len(task.subtasks) >= 100:
            return _error("A task may contain at most 100 checklist items.")
        subtask = Subtask(
            task_id=task.id,
            title=title.strip(),
            position=len(task.subtasks),
        )
        db.session.add(subtask)
        _record_activity(task, "subtask_created", f"Added checklist item: {subtask.title}")
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(subtask=_subtask_json(subtask)), 201

    @app.route("/api/subtasks/<int:subtask_id>", methods=["PATCH", "DELETE"])
    @login_required
    def update_subtask(subtask_id):
        subtask = db.session.get(Subtask, subtask_id)
        if subtask is None:
            return _error("Subtask not found.", 404)
        task, permission, error = _get_accessible_task(subtask.task_id)
        if error:
            return _error("Subtask not found.", 404)
        if permission == "viewer":
            return _error("Editor permission is required.", 403)
        if request.method == "DELETE":
            _record_activity(task, "subtask_deleted", f"Removed checklist item: {subtask.title}")
            db.session.delete(subtask)
        else:
            try:
                payload = _read_json()
            except ValueError as error:
                return _error(str(error))
            if set(payload) - {"title", "completed"} or not payload:
                return _error("Provide a subtask title or completed state.")
            if "title" in payload:
                title = payload["title"]
                if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
                    return _error("Subtask title is required and must be 200 characters or fewer.")
                subtask.title = title.strip()
            if "completed" in payload:
                if not isinstance(payload["completed"], bool):
                    return _error("Completed must be a boolean.")
                subtask.completed = payload["completed"]
            _record_activity(task, "subtask_updated", f"Updated checklist item: {subtask.title}")
        _invalidate_read_caches()
        db.session.commit()
        if request.method == "DELETE":
            return jsonify(message="Subtask deleted.")
        return jsonify(subtask=_subtask_json(subtask))

    @app.post("/api/tasks/<int:task_id>/dependencies")
    @login_required
    def create_task_dependency(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission == "viewer":
            return _error("Editor permission is required.", 403)
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        unknown = set(payload) - {"depends_on_id"}
        if unknown:
            return _error(f"Unsupported field: {sorted(unknown)[0]}.")
        depends_on_id = payload.get("depends_on_id")
        if not isinstance(depends_on_id, int) or isinstance(depends_on_id, bool):
            return _error("depends_on_id must be an integer.")
        if depends_on_id == task.id:
            return _error("A task cannot depend on itself.")
        blocker = db.session.scalar(
            select(Task)
            .options(*_task_load_options())
            .where(Task.id == depends_on_id)
        )
        if blocker is None or _task_permission(blocker) is None:
            return _error("Dependency task not found.", 404)
        existing = db.session.scalar(
            select(TaskDependency).where(
                TaskDependency.task_id == task.id,
                TaskDependency.depends_on_id == depends_on_id,
            )
        )
        if existing is not None:
            return _error("Task already depends on this task.")
        if _would_create_cycle(task.id, depends_on_id):
            return _error("Dependency would create a cycle.", 409)
        db.session.add(
            TaskDependency(task_id=task.id, depends_on_id=depends_on_id)
        )
        _record_activity(task, "dependency_added", f"Blocked by: {blocker.title}")
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(task=_task_json(task)), 201

    @app.delete("/api/tasks/<int:task_id>/dependencies/<int:depends_on_id>")
    @login_required
    def delete_task_dependency(task_id, depends_on_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission == "viewer":
            return _error("Editor permission is required.", 403)
        dependency = db.session.scalar(
            select(TaskDependency).where(
                TaskDependency.task_id == task.id,
                TaskDependency.depends_on_id == depends_on_id,
            )
        )
        if dependency is None:
            return _error("Dependency not found.", 404)
        _record_activity(
            task, "dependency_removed", f"No longer blocked by task {depends_on_id}."
        )
        db.session.delete(dependency)
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(task=_task_json(task))

    @app.get("/api/tasks/<int:task_id>/activity")
    @login_required
    def task_activity(task_id):
        _task, _permission, error = _get_accessible_task(task_id)
        if error:
            return error
        activity = db.session.scalars(
            select(ActivityLog)
            .where(ActivityLog.task_id == task_id)
            .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
            .limit(100)
        ).all()
        return jsonify(
            activity=[
                {
                    "id": item.id,
                    "task_title": item.task_title,
                    "actor": item.actor_username or "Former user",
                    "action": item.action,
                    "details": item.details,
                    "created_at": item.created_at.isoformat(),
                }
                for item in activity
            ]
        )

    @app.route("/api/templates", methods=["GET", "POST"])
    @login_required
    def task_templates():
        if request.method == "GET":
            templates = db.session.scalars(
                select(TaskTemplate)
                .where(TaskTemplate.owner_id == current_user.id)
                .order_by(TaskTemplate.name)
            ).all()
            return jsonify(
                templates=[
                    {
                        "id": item.id,
                        "name": item.name,
                        "title": item.title,
                        "description": item.description,
                        "priority": item.priority,
                        "category": item.category,
                        "recurrence": item.recurrence,
                        "tags": _template_tag_list(item),
                    }
                    for item in templates
                ]
            )
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        if set(payload) - {"name", "title", "description", "priority", "category", "recurrence", "tags"}:
            return _error("Template contains an unsupported field.")
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            return _error("Template name is required and must be 80 characters or fewer.")
        task_payload = {key: value for key, value in payload.items() if key != "name"}
        try:
            values = _validate_task(task_payload)
        except ValueError as error:
            return _error(str(error))
        template = TaskTemplate(
            owner_id=current_user.id,
            name=name.strip(),
            title=values["title"],
            description=values["description"],
            priority=values["priority"],
            category=values["category"],
            recurrence=values["recurrence"],
            tags=json.dumps(values["tags"]),
        )
        db.session.add(template)
        db.session.commit()
        return jsonify(template={"id": template.id, "name": template.name}), 201

    @app.get("/api/templates/<int:template_id>")
    @login_required
    def get_task_template(template_id):
        template = db.session.scalar(
            select(TaskTemplate).where(
                TaskTemplate.id == template_id,
                TaskTemplate.owner_id == current_user.id,
            )
        )
        if template is None:
            return _error("Template not found.", 404)
        return jsonify(
            template={
                "id": template.id,
                "name": template.name,
                "title": template.title,
                "description": template.description,
                "priority": template.priority,
                "category": template.category,
                "recurrence": template.recurrence,
                "tags": _template_tag_list(template),
            }
        )

    @app.post("/api/templates/<int:template_id>/apply")
    @login_required
    def apply_task_template(template_id):
        template = db.session.scalar(
            select(TaskTemplate).where(
                TaskTemplate.id == template_id,
                TaskTemplate.owner_id == current_user.id,
            )
        )
        if template is None:
            return _error("Template not found.", 404)
        task = Task(
            owner_id=current_user.id,
            title=template.title,
            description=template.description,
            priority=template.priority,
            category=template.category,
            recurrence=template.recurrence,
        )
        _apply_task_tags(task, _template_tag_list(template))
        db.session.add(task)
        db.session.flush()
        _record_activity(task, "created", f"Created from template: {template.name}")
        _invalidate_read_caches()
        db.session.commit()
        task = db.session.scalar(
            select(Task).options(*_task_load_options()).where(Task.id == task.id)
        )
        return jsonify(task=_task_json(task)), 201

    @app.delete("/api/templates/<int:template_id>")
    @login_required
    def delete_task_template(template_id):
        template = db.session.scalar(
            select(TaskTemplate).where(
                TaskTemplate.id == template_id,
                TaskTemplate.owner_id == current_user.id,
            )
        )
        if template is None:
            return _error("Template not found.", 404)
        db.session.delete(template)
        db.session.commit()
        return jsonify(message="Template deleted.")

    @app.get("/api/export")
    @login_required
    def export_tasks():
        export_format = request.args.get("format", "json").lower()
        if export_format not in {"json", "csv"}:
            return _error("Export format must be json or csv.")
        tasks = db.session.scalars(
            select(Task)
            .options(*_task_load_options())
            .where(Task.owner_id == current_user.id)
            .order_by(Task.id)
        ).all()
        records = []
        for task in tasks:
            records.append(
                {
                    "title": task.title,
                    "description": task.description,
                    "priority": task.priority,
                    "category": task.category,
                    "due_date": task.due_date.isoformat() if task.due_date else "",
                    "completed": bool(task.completed),
                    "recurrence": task.recurrence or "",
                    "tags": [tag.name for tag in task.tags],
                    "subtasks": [
                        {"title": item.title, "completed": bool(item.completed)}
                        for item in task.subtasks
                    ],
                }
            )
        if export_format == "json":
            data = json.dumps({"tasks": records}, ensure_ascii=False, indent=2)
            return send_file(
                io.BytesIO(data.encode()),
                mimetype="application/json",
                as_attachment=True,
                download_name="karken-tasks.json",
            )
        output = io.StringIO(newline="")
        fields = [
            "title", "description", "priority", "category", "due_date",
            "completed", "recurrence", "tags", "subtasks",
        ]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for record in records:
            row = {key: value for key, value in record.items() if key in fields}
            row["tags"] = "|".join(record["tags"])
            row["subtasks"] = json.dumps(record["subtasks"], ensure_ascii=False)
            for key, value in row.items():
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    row[key] = "'" + value
            writer.writerow(row)
        return send_file(
            io.BytesIO(output.getvalue().encode()),
            mimetype="text/csv",
            as_attachment=True,
            download_name="karken-tasks.csv",
        )

    @app.get("/api/calendar.ics")
    @login_required
    def export_calendar():
        tasks = db.session.scalars(
            select(Task)
            .options(*_task_load_options())
            .where(
                Task.owner_id == current_user.id,
                Task.due_date.is_not(None),
            )
            .order_by(Task.due_date.asc(), Task.id.asc())
        ).all()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Karken//TaskFlow//EN",
            "CALSCALE:GREGORIAN",
        ]
        for task in tasks:
            description = f"Category: {task.category}; Priority: {task.priority}"
            if task.tags:
                description += "; Tags: " + ", ".join(
                    f"#{tag.name}" for tag in task.tags
                )
            lines.append("BEGIN:VEVENT")
            lines.append(f"UID:{task.id}@karken")
            lines.append(f"DTSTAMP:{stamp}")
            lines.append(
                f"DTSTART;VALUE=DATE:{task.due_date.strftime('%Y%m%d')}"
            )
            lines.append(
                "DTEND;VALUE=DATE:"
                + (task.due_date + timedelta(days=1)).strftime("%Y%m%d")
            )
            lines.append(f"SUMMARY:{_ics_escape(task.title)}")
            lines.append(f"DESCRIPTION:{_ics_escape(description)}")
            if task.completed:
                lines.append("STATUS:COMPLETED")
            lines.append("END:VEVENT")
        lines.append("END:VCALENDAR")
        folded = [part for line in lines for part in _ics_fold(line)]
        payload = "\r\n".join(folded) + "\r\n"
        response = Response(
            payload.encode("utf-8"), content_type="text/calendar; charset=utf-8"
        )
        response.headers["Content-Disposition"] = (
            'attachment; filename="karken-calendar.ics"'
        )
        return response

    @app.post("/api/import")
    @login_required
    def import_tasks():
        try:
            if request.is_json:
                payload = _read_json()
                records = payload.get("tasks")
                if not isinstance(records, list):
                    raise ValueError("JSON import must contain a tasks list.")
            elif request.mimetype == "text/csv":
                records = list(csv.DictReader(io.StringIO(request.get_data(as_text=True))))
            elif "file" in request.files:
                uploaded = request.files["file"]
                if Path(uploaded.filename or "").suffix.lower() == ".json":
                    payload = json.load(uploaded.stream)
                    records = payload.get("tasks") if isinstance(payload, dict) else None
                    if not isinstance(records, list):
                        raise ValueError("JSON import must contain a tasks list.")
                else:
                    records = list(
                        csv.DictReader(io.StringIO(uploaded.stream.read().decode("utf-8-sig")))
                    )
            else:
                raise ValueError("Provide a JSON body or a CSV/JSON file.")
            if not records or len(records) > 500:
                raise ValueError("Import must contain between 1 and 500 tasks.")
            parsed_records = []
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError("Each imported task must be an object.")
                if any(not isinstance(key, str) for key in record):
                    raise ValueError("CSV rows must use named columns.")
                task_payload = dict(record)
                raw_subtasks = task_payload.pop("subtasks", [])
                if isinstance(task_payload.get("tags"), str):
                    task_payload["tags"] = [
                        tag.strip() for tag in task_payload["tags"].split("|") if tag.strip()
                    ]
                if isinstance(task_payload.get("completed"), str):
                    completed = task_payload["completed"].strip().lower()
                    if completed not in {"true", "false", "1", "0"}:
                        raise ValueError("CSV completed values must be true or false.")
                    task_payload["completed"] = completed in {"true", "1"}
                if isinstance(raw_subtasks, str):
                    raw_subtasks = json.loads(raw_subtasks) if raw_subtasks else []
                if not isinstance(raw_subtasks, list) or len(raw_subtasks) > 100:
                    raise ValueError("Each task may contain at most 100 subtasks.")
                values = _validate_task(task_payload)
                parsed_subtasks = []
                for item in raw_subtasks:
                    if not isinstance(item, dict):
                        raise ValueError("Each imported subtask must be an object.")
                    title = item.get("title")
                    completed = item.get("completed", False)
                    if (
                        not isinstance(title, str)
                        or not title.strip()
                        or len(title.strip()) > 200
                        or not isinstance(completed, bool)
                    ):
                        raise ValueError("Imported subtasks require a title and boolean completed state.")
                    parsed_subtasks.append((title.strip(), completed))
                parsed_records.append((values, parsed_subtasks))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError, csv.Error) as error:
            return _error(str(error))
        for values, subtasks in parsed_records:
            tags = values.pop("tags")
            task = Task(owner_id=current_user.id, **values)
            if task.completed:
                task.completed_at = utcnow()
            _apply_task_tags(task, tags)
            db.session.add(task)
            db.session.flush()
            task.subtasks.extend(
                Subtask(title=title, completed=completed, position=index)
                for index, (title, completed) in enumerate(subtasks)
            )
            _record_activity(task, "created", "Task imported.")
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(imported=len(parsed_records)), 201

    @app.get("/api/tasks/<int:task_id>/shares")
    @login_required
    def list_task_shares(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission != "owner":
            return _error("Only the task owner can manage sharing.", 403)
        return jsonify(
            shares=[
                {
                    "user_id": share.user.id,
                    "username": share.user.username,
                    "email": share.user.email,
                    "permission": share.permission,
                }
                for share in task.shares
            ]
        )

    @app.post("/api/tasks/<int:task_id>/shares")
    @login_required
    def create_task_share(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission != "owner":
            return _error("Only the task owner can manage sharing.", 403)
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        identity = payload.get("user")
        share_permission = payload.get("permission")
        if (
            not isinstance(identity, str)
            or not identity.strip()
            or len(identity.strip()) > 254
        ):
            return _error("A registered username or email is required.")
        if not isinstance(share_permission, str) or share_permission not in {
            "viewer",
            "editor",
        }:
            return _error("Permission must be viewer or editor.")
        user = db.session.scalar(
            select(User).where(
                or_(
                    func.lower(User.username) == identity.strip().lower(),
                    func.lower(User.email) == identity.strip().lower(),
                )
            )
        )
        if user is None:
            return _error("No registered user matches that username or email.", 404)
        if user.id == task.owner_id:
            return _error("A task cannot be shared with its owner.")
        share = db.session.scalar(
            select(TaskShare).where(
                TaskShare.task_id == task.id, TaskShare.user_id == user.id
            )
        )
        if share is None:
            share = TaskShare(
                task_id=task.id, user_id=user.id, permission=share_permission
            )
            db.session.add(share)
        else:
            share.permission = share_permission
        _record_activity(task, "shared", f"Shared with {user.username} as {share_permission}.")
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(
            share={
                "user_id": user.id,
                "username": user.username,
                "email": user.email,
                "permission": share.permission,
            }
        ), 201

    @app.delete("/api/tasks/<int:task_id>/shares/<int:user_id>")
    @login_required
    def delete_task_share(task_id, user_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission != "owner":
            return _error("Only the task owner can manage sharing.", 403)
        share = db.session.scalar(
            select(TaskShare).where(
                TaskShare.task_id == task.id, TaskShare.user_id == user_id
            )
        )
        if share is None:
            return _error("Share not found.", 404)
        _record_activity(task, "share_revoked", f"Removed access for {share.user.username}.")
        db.session.delete(share)
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(message="Access removed.")

    @app.get("/api/tasks/<int:task_id>/attachments")
    @login_required
    def list_attachments(task_id):
        task, _permission, error = _get_accessible_task(task_id)
        if error:
            return error
        return jsonify(
            attachments=[
                {
                    "id": attachment.id,
                    "filename": attachment.original_filename,
                    "content_type": attachment.content_type,
                    "size": attachment.size,
                    "uploaded_by": attachment.uploaded_by.username,
                    "created_at": attachment.created_at.isoformat(),
                }
                for attachment in task.attachments
            ]
        )

    @app.post("/api/tasks/<int:task_id>/attachments")
    @login_required
    def upload_attachment(task_id):
        task, permission, error = _get_accessible_task(task_id)
        if error:
            return error
        if permission == "viewer":
            return _error("Editor permission is required to upload attachments.", 403)
        uploaded = request.files.get("file")
        if uploaded is None or not uploaded.filename:
            return _error("Choose a file to upload.")
        safe_name = secure_filename(uploaded.filename)
        extension = Path(safe_name).suffix.lower()
        allowed_type = ALLOWED_FILE_TYPES.get(extension)
        if not safe_name or allowed_type is None:
            return _error("File type is not allowed.")
        content = uploaded.stream.read(current_app.config["MAX_ATTACHMENT_SIZE"] + 1)
        if len(content) > current_app.config["MAX_ATTACHMENT_SIZE"]:
            return _error("Attachment exceeds the 10 MB size limit.", 413)
        content_type, validator = allowed_type
        if not validator(content):
            return _error("File content does not match its extension.")
        base_name, file_extension = os.path.splitext(safe_name)
        safe_name = f"{base_name[:255 - len(file_extension)]}{file_extension}"
        storage_key = f"{uuid.uuid4().hex}{extension}"
        attachment_storage.save(storage_key, io.BytesIO(content), content_type)
        attachment = Attachment(
            task_id=task.id,
            uploaded_by_id=current_user.id,
            storage_key=storage_key,
            original_filename=safe_name,
            content_type=content_type,
            size=len(content),
        )
        db.session.add(attachment)
        _record_activity(task, "attachment_added", f"Added attachment: {safe_name}")
        _invalidate_read_caches()
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            attachment_storage.delete(storage_key)
            raise
        return jsonify(
            attachment={
                "id": attachment.id,
                "filename": attachment.original_filename,
                "content_type": attachment.content_type,
                "size": attachment.size,
            }
        ), 201

    @app.get("/api/attachments/<int:attachment_id>/download")
    @login_required
    def download_attachment(attachment_id):
        attachment = db.session.get(Attachment, attachment_id)
        if attachment is None:
            return _error("Attachment not found.", 404)
        _task, _permission, error = _get_accessible_task(attachment.task_id)
        if error:
            return _error("Attachment not found.", 404)
        content = attachment_storage.read(attachment.storage_key)
        response = send_file(
            io.BytesIO(content),
            mimetype=attachment.content_type,
            as_attachment=True,
            download_name=attachment.original_filename,
            max_age=0,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.delete("/api/attachments/<int:attachment_id>")
    @login_required
    def delete_attachment(attachment_id):
        attachment = db.session.get(Attachment, attachment_id)
        if attachment is None:
            return _error("Attachment not found.", 404)
        task, permission, error = _get_accessible_task(attachment.task_id)
        if error:
            return _error("Attachment not found.", 404)
        if permission == "viewer":
            return _error("Editor permission is required to delete attachments.", 403)
        _record_activity(task, "attachment_deleted",
                         f"Removed attachment: {attachment.original_filename}")
        attachment_storage.delete(attachment.storage_key)
        db.session.delete(attachment)
        _invalidate_read_caches()
        db.session.commit()
        return jsonify(message="Attachment deleted.")

    @app.get("/api/notifications")
    @login_required
    def list_notifications():
        unread_only = request.args.get("unread", "false").lower() == "true"
        query = select(Notification).where(Notification.user_id == current_user.id)
        if unread_only:
            query = query.where(Notification.read_at.is_(None))
        notifications = db.session.scalars(
            query.order_by(Notification.created_at.desc()).limit(50)
        ).all()
        unread_count = db.session.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == current_user.id,
                Notification.read_at.is_(None),
            )
        )
        return jsonify(
            notifications=[_notification_json(item) for item in notifications],
            unread_count=unread_count,
        )

    @app.patch("/api/notifications/<int:notification_id>")
    @login_required
    def update_notification(notification_id):
        try:
            payload = _read_json()
        except ValueError as error:
            return _error(str(error))
        read = payload.get("read")
        if not isinstance(read, bool):
            return _error("Read must be a boolean.")
        notification = db.session.scalar(
            select(Notification).where(
                Notification.id == notification_id,
                Notification.user_id == current_user.id,
            )
        )
        if notification is None:
            return _error("Notification not found.", 404)
        notification.read_at = utcnow() if read else None
        db.session.commit()
        return jsonify(notification=_notification_json(notification))

    @app.get("/api/stats")
    @login_required
    def task_stats():
        cached = _cached_stats()
        if cached is not None:
            return jsonify(cached)
        visible = _visible_tasks_query().subquery()
        totals = db.session.execute(
            select(
                func.count().label("total"),
                func.sum(case((visible.c.completed.is_(True), 1), else_=0)).label(
                    "completed"
                ),
                func.sum(
                    case(
                        (
                            visible.c.completed.is_(False)
                            & visible.c.due_date.is_not(None)
                            & (visible.c.due_date < date.today()),
                            1,
                        ),
                        else_=0,
                    )
                ).label("overdue"),
            ).select_from(visible)
        ).one()
        total = int(totals.total or 0)
        completed = int(totals.completed or 0)
        overdue = int(totals.overdue or 0)
        priority_counts = dict(
            db.session.execute(
                select(visible.c.priority, func.count())
                .group_by(visible.c.priority)
            ).all()
        )
        categories = db.session.scalars(
            select(visible.c.category)
            .distinct()
            .order_by(visible.c.category)
        ).all()
        by_priority = {
            priority: int(priority_counts.get(priority, 0))
            for priority in ("high", "medium", "low")
        }
        today = date.today()
        week_end = today + timedelta(days=6)
        active = visible.c.completed.is_(False)
        in_week = active & (visible.c.due_date >= today) & (visible.c.due_date <= week_end)
        due_today = int(
            db.session.scalar(
                select(func.count())
                .select_from(visible)
                .where(active & (visible.c.due_date == today))
            )
            or 0
        )
        due_next_7_days = int(
            db.session.scalar(
                select(func.count()).select_from(visible).where(in_week)
            )
            or 0
        )
        workload_rows = db.session.execute(
            select(visible.c.due_date, func.count())
            .select_from(visible)
            .where(in_week)
            .group_by(visible.c.due_date)
        ).all()
        workload_counts = {row[0]: int(row[1]) for row in workload_rows}
        workload_next_7_days = [
            {
                "date": (today + timedelta(days=offset)).isoformat(),
                "count": workload_counts.get(today + timedelta(days=offset), 0),
            }
            for offset in range(7)
        ]
        completed_last_7_days = int(
            db.session.scalar(
                select(func.count())
                .select_from(visible)
                .where(visible.c.completed_at >= utcnow() - timedelta(days=7))
            )
            or 0
        )
        streak_rows = db.session.execute(
            select(func.date(visible.c.completed_at))
            .distinct()
            .select_from(visible)
            .where(visible.c.completed_at >= utcnow() - timedelta(days=366))
        ).all()
        completed_dates = {
            date.fromisoformat(str(row[0])) for row in streak_rows if row[0]
        }
        completion_streak_days = 0
        streak_cursor = today if today in completed_dates else today - timedelta(days=1)
        while streak_cursor in completed_dates:
            completion_streak_days += 1
            streak_cursor -= timedelta(days=1)
        focus_tasks = db.session.scalars(
            _visible_tasks_query()
            .where(Task.completed.is_(False), Task.due_date.is_not(None))
            .order_by(
                Task.due_date.asc(),
                case(
                    (Task.priority == "high", 0),
                    (Task.priority == "medium", 1),
                    else_=2,
                ),
                Task.id.asc(),
            )
            .limit(5)
        ).all()
        focus = [
            {
                "id": item.id,
                "title": item.title,
                "priority": item.priority,
                "due_date": item.due_date.isoformat() if item.due_date else None,
            }
            for item in focus_tasks
        ]
        payload = {
            "total": total,
            "completed": completed,
            "active": total - completed,
            "overdue": overdue,
            "completion_rate": round(completed * 100 / total, 1) if total else 0.0,
            "by_priority": by_priority,
            "categories": categories,
            "due_today": due_today,
            "due_next_7_days": due_next_7_days,
            "workload_next_7_days": workload_next_7_days,
            "completed_last_7_days": completed_last_7_days,
            "completion_streak_days": completion_streak_days,
            "focus": focus,
        }
        cached = db.session.get(StatsCache, current_user.id)
        if cached is None:
            cached = StatsCache(user_id=current_user.id, payload=payload)
            db.session.add(cached)
        cached.payload = payload
        cached.expires_at = utcnow() + READ_CACHE_TTL
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
        return jsonify(payload)

    @app.cli.command("send-reminders")
    def send_reminders_command():
        """Create in-app reminders for due tasks and optionally email them."""
        count = _run_due_reminders()
        current_app.logger.info("Created %s new due-date notifications.", count)
        print(f"Created {count} new due-date notification(s).")

    @app.cli.command("check-arena")
    def check_arena_command():
        """Verify Arena API credentials by listing available models."""
        try:
            client = arena_client_from_config(current_app.config)
        except ValueError as error:
            print(f"Arena API configuration error: {error}")
            raise SystemExit(1) from error
        if not client.configured:
            print(
                "Arena API is not configured. Set ARENA_API_KEY in the "
                "environment (see .env.example)."
            )
            raise SystemExit(1)
        try:
            payload = client.list_models()
        except ArenaError as error:
            print(f"Arena API check failed: {error}")
            raise SystemExit(1) from error
        entries = payload.get("data")
        model_ids = [
            entry["id"]
            for entry in (entries if isinstance(entries, list) else [])
            if isinstance(entry, dict) and entry.get("id")
        ]
        print(
            f"Arena API connection OK ({client.config.base_url}); "
            f"{len(model_ids)} model(s) available."
        )
        if model_ids:
            shown = ", ".join(model_ids[:20])
            extra = len(model_ids) - 20
            print(f"Models: {shown}" + (f" (+{extra} more)" if extra > 0 else ""))

    return app


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
