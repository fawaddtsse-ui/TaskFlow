<p align="center">
  <img src="static/img/karken-icon.svg" width="112" height="112" alt="Karken logo">
</p>

# Karken 1.4

Karken 1.4 is a Flask task manager with private accounts, SQLite or PostgreSQL
storage, task sharing, due-date reminders, recurring tasks, protected file
attachments, checklists, tags, reusable task templates, import/export, activity
history, advanced search, bulk operations, quick-add capture, productivity
insights, iCalendar export, task dependencies, smart filters, and a
responsive dashboard.

## What's new in 1.4

- **Task dependencies ("blocked by")** — mark a task as blocked by another
  task with `POST /api/tasks/<id>/dependencies`. Blocked tasks cannot be
  completed (single update returns `409`; bulk completion skips them) until
  every blocker is done. Cycles are rejected, duplicates are prevented, and
  deleting a blocker automatically unblocks its dependents. Task responses
  include `blocked_by`, `blocking`, and `is_blocked`; the dashboard shows a
  Blocked badge.
- **Smart status filters** — `GET /api/tasks?status=` now also accepts
  `overdue`, `today`, and `upcoming` (active tasks due within the next
  7 days), alongside `all`, `active`, and `completed`. All three are
  available in the dashboard status dropdown.
- **Smarter quick-add** — relative dates accept `in 3 days` / `in 2 weeks`
  as well as `in 3d` / `in 2w`; bare weekday names (`friday`) resolve to the
  next occurrence; a dangling `on` before a date or weekday
  (`Submit on 2027-01-15`) no longer leaks into the title.
- **Template tags fixed** — templates now store and apply tags. Creating a
  template with `tags` and applying it produces a task with those tags,
  instead of silently dropping them.
- **Focus list** — `/api/stats` adds `focus`: up to five active dated tasks
  ordered by due date (then priority), for "what now?" widgets.
- **iCalendar correctness** — all-day events now include an exclusive
  `DTEND` (the following day), as RFC 5545 recommends.
- **Efficiency** — dependency lookups are eager-loaded in task responses
  (no per-task queries) and indexed in the database.

Run `flask --app app db upgrade` before deploying 1.4 (the Docker
entrypoint does this automatically).

## What's new in 1.3

- **Bulk operations** — select tasks in the dashboard (or call
  `POST /api/tasks/bulk`) to complete, reopen, set priority on, or delete up
  to 100 tasks in one request. Permissions still apply per task: editors can
  complete/reopen/reprioritize shared tasks, viewers cannot, and only owners
  can delete. Inaccessible or unchanged tasks are reported as `skipped`.
  Completing recurring tasks in bulk spawns the next occurrence, just like
  completing one at a time.
- **Quick-add capture** — type shorthand in the dashboard's quick-add box or
  `POST /api/tasks/quick` with `{"text": "..."}`. Supported tokens anywhere
  in the text: `#tag`, `!high`/`!medium`/`!low`, `@Category`, `today`,
  `tomorrow`, `in 3d`, `in 2w`, and explicit `YYYY-MM-DD` dates. The remaining
  words become the title.
- **Productivity insights** — `GET /api/stats` now also returns `due_today`,
  `due_next_7_days`, `workload_next_7_days` (per-day counts for the coming
  week), `completed_last_7_days`, and `completion_streak_days`. Tasks now
  record `completed_at` whenever they are completed (and clear it on
  reopen), which powers the new insights and is exposed in task responses.
  Run `flask --app app db upgrade` to apply the migration (the Docker
  entrypoint does this automatically).
- **iCalendar export** — `GET /api/calendar.ics` downloads your dated tasks
  as an iCalendar feed you can subscribe to in calendar apps. Completed
  tasks are included with `STATUS:COMPLETED`.

## Local setup

Use Python 3.10 or newer. Copy `.env.example` to `.env`, set a strong unique
`SECRET_KEY`, then create a virtual environment and install dependencies:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
# Put the generated value in .env as SECRET_KEY.
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
flask --app app db upgrade
python app.py
```

Open <http://127.0.0.1:5000> and register an account. The SQLite database and
local uploads are stored under `instance/`; that directory is ignored by Git.
The first account claims any tasks imported from the original SQLite schema.

The development server is not intended for public production traffic. Set
`APP_ENV=production`, configure a persistent `SECRET_KEY`, and use HTTPS so the
session cookie is secure.

## Configuration

All credentials are supplied through environment variables or an excluded
`.env` file. Never commit `.env`.

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Flask signing and CSRF key; required when `APP_ENV=production` |
| `APP_ENV` | Use `production` to require a key and secure session cookies |
| `DATABASE_URL` | SQLAlchemy URL; defaults to local SQLite |
| `KARKEN_STORAGE_BACKEND` | `local` (default) or `s3` |
| `UPLOAD_FOLDER` | Local attachment directory |
| `S3_BUCKET` | Required for S3-compatible storage |
| `S3_ENDPOINT_URL` | Optional S3-compatible endpoint, such as a private object store |
| `S3_REGION` | Optional S3 region |
| `SMTP_HOST`, `SMTP_PORT` | Enable optional reminder email by setting the SMTP host |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Optional SMTP authentication; provide both or neither |
| `SMTP_FROM` | Sender address; required when `SMTP_HOST` is set |
| `SMTP_USE_TLS`, `SMTP_USE_SSL` | Choose STARTTLS (default) or implicit TLS, not both |
| `KARKEN_COOKIE_SECURE` | Force secure cookies outside production when set to `true` |
| `PORT` | HTTP port (default `5000`) |
| `ARENA_API_KEY` | Optional Arena API key; leave empty to disable the Arena integration |
| `ARENA_BASE_URL` | Arena OpenAI-compatible base URL (default `https://api.arena.ai/v1`) |
| `ARENA_MODEL` | Default Arena model ID (default `arena-auto`) |
| `ARENA_TIMEOUT_SECONDS` | Arena request timeout in seconds (default `30`) |

The default SQLite filename remains `kraken.db` to preserve data from earlier
releases. Legacy `KRAKEN_*` and `TASKFLOW_*` configuration names are also
accepted during upgrades; use the `KARKEN_*` names for new deployments.

For PostgreSQL, set `DATABASE_URL` to a `postgresql+psycopg://...` URL obtained
from your deployment secret manager. The `psycopg` driver is included. SQLite
remains the default for local development and tests.

S3 authentication uses the standard boto3 credential chain (environment,
instance role, or workload identity); access keys are never embedded in the
application. Uploaded files are private and served only through authenticated,
permission-checked download routes.

## Arena AI (optional)

TaskFlow/Karken does not join an Arena chat or agent workspace as a
participant; there is no supported way to invite an Arena agent into this
application. The supported connection is the [Arena API](https://platform.arena.ai/docs/api):
an external, OpenAI-compatible model service reached with an API key. If
you want Arena's agent mode itself, run it separately at
<https://arena.ai/agent> and bring results back through the existing
JSON/CSV import (`POST /api/import`).

To configure the API connection:

1. Create an API key on the
   [Arena API Keys page](https://platform.arena.ai/dashboard/keys) and store
   it only in `.env` or your secret manager. Never commit it.
2. Set `ARENA_API_KEY`, and optionally `ARENA_BASE_URL`, `ARENA_MODEL`, and
   `ARENA_TIMEOUT_SECONDS` (see `.env.example`). Leave `ARENA_API_KEY` empty
   to disable the integration; the app runs normally without it.
3. Verify the connection without starting the server:

   ```bash
   flask --app app check-arena
   ```

   The command lists the models your key can call and never prints the key.
   A signed-in user can also check `GET /api/arena/status`, which returns
   only `configured`, `base_url`, and `model` — never the key.

Programmatic use goes through the dependency-free client in
`arena_client.py`:

```python
from arena_client import arena_client_from_config

with app.app_context():
    client = arena_client_from_config(app.config)
    models = client.list_models()
    reply = client.chat_completion(
        [{"role": "user", "content": "Summarize my overdue tasks"}]
    )
```

Requests are charged to your Arena workspace, shared-key rate limits apply
(a `429` response raises `ArenaError` with `status` and `retry_after`
available), and Arena does not fall back to another model when a request
fails. The default `arena-auto` model is tuned for coding tasks; for
general task text, calling a direct model ID from `GET /v1/models` may
behave more predictably. No HTTP endpoint in TaskFlow forwards chat
requests to Arena, so web traffic cannot silently spend workspace credits.

## Database migrations

Flask-Migrate/Alembic manages schema changes:

```bash
flask --app app db upgrade
flask --app app db migrate -m "Describe the schema change"
```

Review each generated migration before applying it in production. The Docker
entrypoint runs `flask db upgrade` before starting Gunicorn. The initial
migration imports tasks from the previous SQLite `tasks` table; the first
registered account becomes their owner. Back up the database before migration.

## Authentication and sharing

Registration requires a unique username and valid email; passwords must be at
least 12 characters and are stored using Werkzeug's password hashing. Sessions
use HTTP-only, `SameSite=Lax` cookies and CSRF tokens. Mutating API requests
must send the CSRF token from the page's `csrf-token` meta tag in the
`X-CSRFToken` header.

Task owners may share with registered users as viewers or editors. Viewers can
read tasks and download attachments. Editors can also update tasks and upload
or delete attachments. Only owners can delete tasks or manage shares. API
responses conceal tasks from users without access.

## Tasks, recurrence, search, and reports

Tasks have title, description, priority, category, due date, completion state,
and optional daily, weekly, or monthly recurrence. Completing a recurring task
creates the next occurrence; monthly dates are clamped to the last day of the
target month when needed.

The dashboard provides completion rate, overdue totals, priority breakdown,
tag filtering, and keyboard shortcuts (`/` to focus search, `n` to start a
task, and `Escape` to close panels). Task lists are paginated at 50 items by
default and capped at 100 per page. Statistics and per-user filtered task
results use a short-lived database-backed cache that is invalidated after
changes, so it works across application workers.

Search supports free-text plus title, description, category, tag, priority,
status, due-date range, and shared-user filters. Filter query parameters are
documented below. Checklist items, tags, and task activity follow the parent
task's sharing permissions.

Templates are private to their owner and can be applied to create tasks.
JSON and CSV exports include task tags and subtasks; imports accept JSON or CSV
and create tasks owned by the signed-in user. Imports are limited to 500 tasks
per request. CSV export protects spreadsheet formula cells.

## Reminders and notifications

Due-date reminders run as a background CLI job, not in the web request path.
The command creates deduplicated in-app notifications and optionally sends
configured email. Schedule it with your deployment's scheduler:

```bash
flask --app app send-reminders
```

If `SMTP_HOST` and the sender address are configured, the command also emails
each task owner and shared user. SMTP failures are surfaced and unsent reminder
emails remain eligible for retry. No background scheduler is bundled with the web process.

## Attachments

Uploads are limited to 10 MiB and validated against allowed PDF, PNG, JPEG, GIF,
WebP, plain-text, and CSV file signatures. Names are sanitized and storage keys
are generated independently. Configure local storage or S3 with the environment
variables above. Keep the local `instance/` directory or configured object
bucket persistent and backed up.

## API

All endpoints under `/api` require a signed-in session except the authentication
endpoints and `/api/auth/me`. Mutating requests require CSRF protection.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Database health check |
| `GET` | `/api/auth/me` | Current authentication state |
| `POST` | `/api/auth/register` | Register and sign in |
| `POST` | `/api/auth/login` | Sign in with username/email and password |
| `POST` | `/api/auth/logout` | Sign out |
| `GET`, `POST` | `/api/tasks` | List accessible tasks or create one |
| `GET`, `PATCH`, `PUT`, `DELETE` | `/api/tasks/<id>` | Read or manage an accessible task |
| `GET`, `POST` | `/api/tasks/<id>/shares` | List shares or grant viewer/editor access (owner only) |
| `DELETE` | `/api/tasks/<id>/shares/<user_id>` | Revoke access (owner only) |
| `GET`, `POST` | `/api/tasks/<id>/attachments` | List or upload files |
| `GET` | `/api/attachments/<id>/download` | Download an authorized attachment |
| `DELETE` | `/api/attachments/<id>` | Delete an attachment (owner/editor) |
| `GET` | `/api/notifications` | List the signed-in user's notifications |
| `PATCH` | `/api/notifications/<id>` | Mark a notification read/unread |
| `GET` | `/api/stats` | Accessible-task completion, overdue, and priority totals, plus insights (due today/next 7 days, workload, completion streak, focus list) |
| `POST` | `/api/tasks/bulk` | Bulk complete/reopen/delete/set_priority for up to 100 task IDs (per-task permissions apply; blocked tasks are skipped on complete) |
| `POST` | `/api/tasks/<id>/dependencies` | Mark a task as blocked by another task (`{"depends_on_id": ...}`; cycles rejected) |
| `DELETE` | `/api/tasks/<id>/dependencies/<depends_on_id>` | Remove a "blocked by" dependency |
| `POST` | `/api/tasks/quick` | Create a task from shorthand text with `#tag`, `!priority`, `@Category`, and due-date tokens |
| `GET` | `/api/calendar.ics` | Download owned dated tasks as an iCalendar feed |
| `POST` | `/api/seed` | Add sample tasks to the signed-in user's empty task list |
| `GET`, `POST` | `/api/tasks/<id>/subtasks` | List or add checklist items |
| `PATCH`, `DELETE` | `/api/subtasks/<id>` | Update or remove an authorized checklist item |
| `GET` | `/api/tasks/<id>/activity` | Read authorized task activity |
| `GET`, `POST` | `/api/templates` | List or create private task templates |
| `GET`, `DELETE` | `/api/templates/<id>` | Read or delete an owned template |
| `POST` | `/api/templates/<id>/apply` | Create a task from an owned template |
| `GET` | `/api/arena/status` | Arena connection status (configured/base URL/model only; never the key) |
| `GET` | `/api/export?format=json\|csv` | Export the signed-in user's tasks |
| `POST` | `/api/import` | Import owned tasks from JSON or CSV |

`GET /api/tasks` accepts `search`, `title`, `description`, `category`,
`tag`, `priority`, `status` (`all`, `active`, `completed`, `overdue`, `today`, `upcoming`), `due_from`,
`due_to`, `shared_user`, `page`, and `per_page` query parameters. Pagination
defaults to page 1 with 50 results and permits at most 100. Task creation and
update use JSON. Attachment uploads use `multipart/form-data` with a `file`
field. JSON imports use `{"tasks": [...]}`; CSV imports use a `text/csv`
request body or an uploaded `.csv` file.

## Tests and checks

```bash
python -m pip install -r requirements-dev.txt
pytest -q
node --check static/js/app.js
```

Tests use isolated temporary SQLite databases and temporary attachment
directories. GitHub Actions runs tests, JavaScript syntax checks, migrations,
and Docker build/smoke checks on pushes and pull requests to `main`.

## Docker

Build and run with persistent SQLite data and attachments:

```bash
docker build -t karken:1.4 .
docker run --rm -p 5000:5000 \
  -e SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -v karken-data:/app/instance karken:1.4
```

Production containers require `SECRET_KEY`; pass production secrets through
your orchestrator or secret manager. To use PostgreSQL or S3, provide the
corresponding environment variables rather than embedding credentials in the
image.
