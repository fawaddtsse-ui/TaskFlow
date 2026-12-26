import calendar
import io
import os
import re
import secrets
import smtplib
import ssl
import uuid
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from email_validator import EmailNotValidError, validate_email
from flask import (
    Flask,
    current_app,
    jsonify,
    redirect,
    render_template,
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
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

from extensions import csrf, db, login_manager, migrate
from models import Attachment, Notification, Task, TaskShare, User, utcnow
from storage import attachment_storage


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
APP_NAME = "Kraken"
APP_VERSION = "1.1"
VALID_PRIORITIES = {"low", "medium", "high"}
VALID_RECURRENCES = {"daily", "weekly", "monthly"}
TASK_FIELDS = {
    "title",
    "description",
    "priority",
    "category",
    "due_date",
    "completed",
    "recurrence",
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
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "priority": task.priority,
        "category": task.category,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "completed": bool(task.completed),
        "recurrence": task.recurrence,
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


def _visible_tasks_query():
    return select(Task).where(
        or_(
            Task.owner_id == current_user.id,
            Task.shares.any(TaskShare.user_id == current_user.id),
        )
    )


def _get_accessible_task(task_id):
    task = db.session.get(Task, task_id)
    if task is None:
        return None, None, _error("Task not found.", 404)
    permission = _task_permission(task)
    if permission is None:
        return None, None, _error("Task not found.", 404)
    return task, permission, None


def _safe_next_task(task):
    next_date = _next_due_date(task.due_date, task.recurrence)
    return Task(
        owner_id=task.owner_id,
        title=task.title,
        description=task.description,
        priority=task.priority,
        category=task.category,
        due_date=next_date,
        recurrence=task.recurrence,
        recurrence_source_id=task.id,
    )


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
        .options(selectinload(Task.shares).selectinload(TaskShare.user))
        .where(
            Task.completed.is_(False),
            Task.owner_id.is_not(None),
            Task.due_date.is_not(None),
            Task.due_date <= today,
        )
    ).all()
    notifications_to_email = []
    created_count = 0

    for task in tasks:
        recipients = {task.owner.id: task.owner}
        recipients.update({share.user.id: share.user for share in task.shares})
        for recipient in recipients.values():
            dedupe_key = f"due:{task.id}:{task.due_date.isoformat()}:{recipient.id}"
            notification = db.session.scalar(
                select(Notification).where(Notification.dedupe_key == dedupe_key)
            )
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
        KRAKEN_STORAGE_BACKEND=os.environ.get(
            "KRAKEN_STORAGE_BACKEND",
            os.environ.get("TASKFLOW_STORAGE_BACKEND", "local"),
        ).lower(),
        S3_BUCKET=os.environ.get("S3_BUCKET"),
        S3_ENDPOINT_URL=os.environ.get("S3_ENDPOINT_URL"),
        S3_REGION=os.environ.get("S3_REGION"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(
            os.environ.get("KRAKEN_COOKIE_SECURE",
                           os.environ.get("TASKFLOW_COOKIE_SECURE", "")).lower() == "true"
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
    )

    provided_config = dict(test_config or {})
    legacy_database = provided_config.pop("DATABASE", None)
    app.config.update(provided_config)
    if legacy_database is not None and "SQLALCHEMY_DATABASE_URI" not in provided_config:
        app.config["SQLALCHEMY_DATABASE_URI"] = _database_uri(legacy_database)

    if app.config["KRAKEN_STORAGE_BACKEND"] not in {"local", "s3"}:
        raise RuntimeError("KRAKEN_STORAGE_BACKEND must be local or s3.")
    if (
        app.config["KRAKEN_STORAGE_BACKEND"] == "s3"
        and not app.config.get("S3_BUCKET")
    ):
        raise RuntimeError("S3_BUCKET is required when S3 storage is enabled.")
    if app.config["SMTP_USE_TLS"] and app.config["SMTP_USE_SSL"]:
        raise RuntimeError("Configure SMTP_USE_TLS or SMTP_USE_SSL, not both.")
    if app.config["SMTP_HOST"] and not app.config["SMTP_FROM"]:
        raise RuntimeError("SMTP_FROM is required when SMTP_HOST is configured.")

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
    def not_found(_error):
        if request.path.startswith("/api/"):
            return _error("Resource not found.", 404)
        return "Not found", 404

    @app.errorhandler(405)
    def method_not_allowed(_error):
        if request.path.startswith("/api/"):
            return _error("Method not allowed.", 405)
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
        query = _visible_tasks_query().options(
            selectinload(Task.owner),
            selectinload(Task.shares),
            selectinload(Task.attachments),
        )
        search = request.args.get("search", "").strip()
        title = request.args.get("title", "").strip()
        description = request.args.get("description", "").strip()
        category = request.args.get("category", "").strip()
        priority = request.args.get("priority", "").strip().lower()
        status = request.args.get("status", "all").strip().lower()
        shared_user = request.args.get("shared_user", "").strip()
        if any(len(value) > 200 for value in (search, title, description, shared_user)):
            return _error("Search filters must be 200 characters or fewer.")
        if len(category) > 80:
            return _error("Category must be 80 characters or fewer.")
        if status not in {"all", "active", "completed"}:
            return _error("Status must be all, active, or completed.")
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
        if priority:
            query = query.where(Task.priority == priority)
        if status == "active":
            query = query.where(Task.completed.is_(False))
        elif status == "completed":
            query = query.where(Task.completed.is_(True))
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
        tasks = db.session.scalars(
            query.order_by(
                Task.completed.asc(),
                Task.due_date.is_(None),
                Task.due_date.asc(),
                Task.created_at.desc(),
            )
        ).all()
        return jsonify(tasks=[_task_json(task) for task in tasks])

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
        task = Task(owner_id=current_user.id, **values)
        db.session.add(task)
        db.session.commit()
        return jsonify(task=_task_json(task)), 201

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
        for name, value in values.items():
            setattr(task, name, value)
        if not was_completed and task.completed and task.recurrence:
            existing_next = db.session.scalar(
                select(Task.id).where(Task.recurrence_source_id == task.id)
            )
            if existing_next is None:
                db.session.add(_safe_next_task(task))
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
        db.session.delete(task)
        db.session.commit()
        return jsonify(message="Task deleted.")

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
        db.session.delete(share)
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
        _task, permission, error = _get_accessible_task(attachment.task_id)
        if error:
            return _error("Attachment not found.", 404)
        if permission == "viewer":
            return _error("Editor permission is required to delete attachments.", 403)
        attachment_storage.delete(attachment.storage_key)
        db.session.delete(attachment)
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
        visible = _visible_tasks_query().subquery()
        total = db.session.scalar(select(func.count()).select_from(visible)) or 0
        completed = db.session.scalar(
            select(func.count()).select_from(visible).where(visible.c.completed.is_(True))
        ) or 0
        overdue = db.session.scalar(
            select(func.count())
            .select_from(visible)
            .where(
                visible.c.completed.is_(False),
                visible.c.due_date.is_not(None),
                visible.c.due_date < date.today(),
            )
        ) or 0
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
        return jsonify(
            total=int(total),
            completed=int(completed),
            active=int(total - completed),
            overdue=int(overdue),
            completion_rate=round(completed * 100 / total, 1) if total else 0.0,
            by_priority=by_priority,
            categories=categories,
        )

    @app.cli.command("send-reminders")
    def send_reminders_command():
        """Create in-app reminders for due tasks and optionally email them."""
        count = _run_due_reminders()
        current_app.logger.info("Created %s new due-date notifications.", count)
        print(f"Created {count} new due-date notification(s).")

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
