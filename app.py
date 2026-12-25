import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from flask import Flask, current_app, g, jsonify, render_template, request


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE = BASE_DIR / "instance" / "taskflow.db"
VALID_PRIORITIES = {"low", "medium", "high"}
TASK_FIELDS = {"title", "description", "priority", "category", "due_date", "completed"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    description TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'medium'
        CHECK (priority IN ('low', 'medium', 'high')),
    category TEXT NOT NULL DEFAULT 'General',
    due_date TEXT,
    completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_completed ON tasks (completed);
CREATE INDEX IF NOT EXISTS idx_tasks_category ON tasks (category);
CREATE INDEX IF NOT EXISTS idx_tasks_due_date ON tasks (due_date);
"""


def _connect(database):
    if str(database) != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _initialize_database(app):
    connection = _connect(app.config["DATABASE"])
    try:
        if str(app.config["DATABASE"]) != ":memory:":
            connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(SCHEMA)
        connection.commit()
    finally:
        connection.close()


def get_db():
    if "db" not in g:
        g.db = _connect(current_app.config["DATABASE"])
    return g.db


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _task_from_row(row):
    task = dict(row)
    task["completed"] = bool(task["completed"])
    return task


def _error(message, status=400):
    return jsonify(error=message), status


def _read_json():
    if not request.is_json:
        raise ValueError("Content-Type must be application/json.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object.")
    return payload


def _validate_task(payload, current=None):
    unknown = set(payload) - TASK_FIELDS
    if unknown:
        raise ValueError(f"Unsupported field: {sorted(unknown)[0]}.")
    if current is None and "title" not in payload:
        raise ValueError("Title is required.")
    if current is not None and not payload:
        raise ValueError("At least one task field is required.")

    values = {}
    title = payload.get("title", current["title"] if current else None)
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Title is required and must not be blank.")
    if len(title.strip()) > 200:
        raise ValueError("Title must be 200 characters or fewer.")
    values["title"] = title.strip()

    description = payload.get(
        "description", current["description"] if current else ""
    )
    if not isinstance(description, str):
        raise ValueError("Description must be a string.")
    if len(description) > 5000:
        raise ValueError("Description must be 5000 characters or fewer.")
    values["description"] = description.strip()

    priority = payload.get("priority", current["priority"] if current else "medium")
    if not isinstance(priority, str) or priority not in VALID_PRIORITIES:
        raise ValueError("Priority must be low, medium, or high.")
    values["priority"] = priority

    category = payload.get("category", current["category"] if current else "General")
    if not isinstance(category, str):
        raise ValueError("Category must be a string.")
    category = category.strip() or "General"
    if len(category) > 80:
        raise ValueError("Category must be 80 characters or fewer.")
    values["category"] = category

    due_date = payload.get("due_date", current["due_date"] if current else None)
    if due_date == "":
        due_date = None
    if due_date is not None:
        if not isinstance(due_date, str):
            raise ValueError("Due date must be a date in YYYY-MM-DD format.")
        try:
            parsed_due_date = date.fromisoformat(due_date)
        except ValueError as error:
            raise ValueError("Due date must be a date in YYYY-MM-DD format.") from error
        if parsed_due_date.isoformat() != due_date:
            raise ValueError("Due date must be a date in YYYY-MM-DD format.")
    values["due_date"] = due_date

    completed = payload.get("completed", current["completed"] if current else False)
    if not isinstance(completed, bool):
        raise ValueError("Completed must be a boolean.")
    values["completed"] = completed
    return values


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get("TASKFLOW_DATABASE", str(DEFAULT_DATABASE)),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    _initialize_database(app)

    @app.teardown_appcontext
    def close_db(_exception=None):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.errorhandler(404)
    def not_found(_error):
        return jsonify(error="Resource not found."), 404

    @app.errorhandler(405)
    def method_not_allowed(_error):
        return jsonify(error="Method not allowed."), 405

    @app.errorhandler(413)
    def request_too_large(_error):
        return jsonify(error="Request body is too large."), 413

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/health")
    def health():
        get_db().execute("SELECT 1").fetchone()
        return jsonify(status="ok")

    @app.get("/api/tasks")
    def list_tasks():
        search = request.args.get("search", "").strip()
        status = request.args.get("status", "all").lower()
        category = request.args.get("category", "").strip()
        if len(search) > 200:
            return _error("Search must be 200 characters or fewer.")
        if status not in {"all", "active", "completed"}:
            return _error("Status must be all, active, or completed.")
        if len(category) > 80:
            return _error("Category must be 80 characters or fewer.")

        clauses = []
        parameters = []
        if status == "active":
            clauses.append("completed = 0")
        elif status == "completed":
            clauses.append("completed = 1")
        if category:
            clauses.append("LOWER(category) = LOWER(?)")
            parameters.append(category)
        if search:
            escaped_search = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            pattern = f"%{escaped_search}%"
            clauses.append(
                "(LOWER(title) LIKE LOWER(?) ESCAPE '!' "
                "OR LOWER(description) LIKE LOWER(?) ESCAPE '!')"
            )
            parameters.extend([pattern, pattern])

        query = "SELECT * FROM tasks"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += (
            " ORDER BY completed ASC, "
            "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, "
            "due_date IS NULL ASC, due_date ASC, created_at DESC"
        )
        rows = get_db().execute(query, parameters).fetchall()
        return jsonify(tasks=[_task_from_row(row) for row in rows])

    @app.get("/api/tasks/<int:task_id>")
    def get_task(task_id):
        row = get_db().execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return _error("Task not found.", 404)
        return jsonify(task=_task_from_row(row))

    @app.post("/api/tasks")
    def create_task():
        try:
            values = _validate_task(_read_json())
        except ValueError as error:
            return _error(str(error))

        now = _now()
        connection = get_db()
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO tasks
                    (title, description, priority, category, due_date, completed,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    values["title"],
                    values["description"],
                    values["priority"],
                    values["category"],
                    values["due_date"],
                    int(values["completed"]),
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return jsonify(task=_task_from_row(row)), 201

    @app.route("/api/tasks/<int:task_id>", methods=["PUT", "PATCH"])
    def update_task(task_id):
        connection = get_db()
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return _error("Task not found.", 404)
            try:
                values = _validate_task(_read_json(), current=_task_from_row(row))
            except ValueError as error:
                return _error(str(error))

            values["updated_at"] = _now()
            cursor = connection.execute(
                """
                UPDATE tasks
                SET title = ?, description = ?, priority = ?, category = ?,
                    due_date = ?, completed = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    values["title"],
                    values["description"],
                    values["priority"],
                    values["category"],
                    values["due_date"],
                    int(values["completed"]),
                    values["updated_at"],
                    task_id,
                ),
            )
            if cursor.rowcount == 0:
                return _error("Task not found.", 404)
            updated_row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return jsonify(task=_task_from_row(updated_row))

    @app.delete("/api/tasks/<int:task_id>")
    def delete_task(task_id):
        connection = get_db()
        with connection:
            cursor = connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        if cursor.rowcount == 0:
            return _error("Task not found.", 404)
        return jsonify(message="Task deleted.")

    @app.get("/api/stats")
    def task_stats():
        connection = get_db()
        today = datetime.now(timezone.utc).date().isoformat()
        totals = connection.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(completed), 0) AS completed,
                   COALESCE(SUM(CASE WHEN due_date < ? AND completed = 0
                                      THEN 1 ELSE 0 END), 0) AS overdue
            FROM tasks
            """,
            (today,),
        ).fetchone()
        priority_rows = connection.execute(
            "SELECT priority, COUNT(*) AS count FROM tasks GROUP BY priority"
        ).fetchall()
        category_rows = connection.execute(
            """
            SELECT category, COUNT(*) AS count
            FROM tasks
            GROUP BY category
            ORDER BY LOWER(category)
            """
        ).fetchall()
        completed = int(totals["completed"])
        return jsonify(
            total=int(totals["total"]),
            completed=completed,
            active=int(totals["total"]) - completed,
            overdue=int(totals["overdue"]),
            by_priority={
                row["priority"]: int(row["count"]) for row in priority_rows
            },
            by_category=[
                {"category": row["category"], "count": int(row["count"])}
                for row in category_rows
            ],
        )

    @app.post("/api/seed")
    def seed_tasks():
        connection = get_db()
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if existing:
                return jsonify(created=0, message="Tasks already exist.")
            now = _now()
            connection.executemany(
                """
                INSERT INTO tasks
                    (title, description, priority, category, due_date, completed,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "Plan the week",
                        "Choose a few important tasks to focus on.",
                        "high",
                        "Planning",
                        None,
                        0,
                        now,
                        now,
                    ),
                    (
                        "Review project notes",
                        "Collect decisions and follow-up items.",
                        "medium",
                        "Work",
                        None,
                        0,
                        now,
                        now,
                    ),
                    (
                        "Take a short break",
                        "Step away from the screen for a few minutes.",
                        "low",
                        "Personal",
                        None,
                        0,
                        now,
                        now,
                    ),
                ],
            )
        return jsonify(created=3, message="Sample tasks added.")

    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    create_app().run(host="0.0.0.0", port=port)
