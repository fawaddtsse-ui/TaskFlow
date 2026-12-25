# TaskFlow

TaskFlow is a Flask task manager with private accounts, SQLite or PostgreSQL
storage, task sharing, due-date reminders, recurring tasks, protected file
attachments, advanced search, and a responsive dashboard.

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
| `TASKFLOW_STORAGE_BACKEND` | `local` (default) or `s3` |
| `UPLOAD_FOLDER` | Local attachment directory |
| `S3_BUCKET` | Required for S3-compatible storage |
| `S3_ENDPOINT_URL` | Optional S3-compatible endpoint, such as a private object store |
| `S3_REGION` | Optional S3 region |
| `SMTP_HOST`, `SMTP_PORT` | Enable optional reminder email by setting the SMTP host |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Optional SMTP authentication; provide both or neither |
| `SMTP_FROM` | Sender address; required when `SMTP_HOST` is set |
| `SMTP_USE_TLS`, `SMTP_USE_SSL` | Choose STARTTLS (default) or implicit TLS, not both |
| `TASKFLOW_COOKIE_SECURE` | Force secure cookies outside production when set to `true` |
| `PORT` | HTTP port (default `5000`) |

For PostgreSQL, set `DATABASE_URL` to a `postgresql+psycopg://...` URL obtained
from your deployment secret manager. The `psycopg` driver is included. SQLite
remains the default for local development and tests.

S3 authentication uses the standard boto3 credential chain (environment,
instance role, or workload identity); access keys are never embedded in the
application. Uploaded files are private and served only through authenticated,
permission-checked download routes.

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

The dashboard provides completion rate, overdue totals, and priority
breakdown. Search supports free-text plus title, description, category,
priority, status, due-date range, and shared-user filters. Filter query
parameters are documented below.

## Reminders and notifications

TaskFlow creates deduplicated in-app due-date notifications for active tasks
that are due today or overdue. Schedule this command to run daily using your
deployment's scheduler:

```bash
flask --app app send-reminders
```

If `SMTP_HOST` and the sender address are configured, the command also emails
each task owner and shared user. SMTP failures are surfaced and unsent reminder
emails remain eligible for retry. No background scheduler is bundled with the
web process.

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
| `GET` | `/api/stats` | Accessible-task completion, overdue, and priority totals |
| `POST` | `/api/seed` | Add sample tasks to the signed-in user's empty task list |

`GET /api/tasks` accepts `search`, `title`, `description`, `category`,
`priority`, `status` (`all`, `active`, `completed`), `due_from`, `due_to`, and
`shared_user` query parameters. Task creation and update use JSON. Attachment
uploads use `multipart/form-data` with a `file` field.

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
docker build -t taskflow .
docker run --rm -p 5000:5000 \
  -e SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -v taskflow-data:/app/instance taskflow
```

Production containers require `SECRET_KEY`; pass production secrets through
your orchestrator or secret manager. To use PostgreSQL or S3, provide the
corresponding environment variables rather than embedding credentials in the
image.
