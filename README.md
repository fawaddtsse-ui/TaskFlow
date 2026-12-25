# TaskFlow

TaskFlow is a lightweight task manager built with Flask, SQLite, and a responsive
vanilla JavaScript interface. Organize work by category and priority, set due
dates, search and filter tasks, track completion statistics, and switch between
light and dark themes.

## Requirements

- Python 3.10 or newer
- pip

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:5000>. SQLite data is stored in `instance/taskflow.db`.
Set `TASKFLOW_DATABASE` to use a different database path and `PORT` to change
the listening port. The server binds to `0.0.0.0` for container use; do not
expose this unauthenticated app directly to an untrusted network.

To add sample tasks to an empty database:

```bash
curl -X POST http://127.0.0.1:5000/api/seed
```

The seed endpoint leaves a non-empty database unchanged.

## API

All API request and response bodies use JSON.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | TaskFlow web interface |
| `GET` | `/health` | Application and database health |
| `GET` | `/api/tasks` | List tasks; supports `search`, `status`, and `category` query parameters |
| `GET` | `/api/tasks/<id>` | Get one task |
| `POST` | `/api/tasks` | Create a task |
| `PUT` / `PATCH` | `/api/tasks/<id>` | Update one or more task fields |
| `DELETE` | `/api/tasks/<id>` | Delete a task |
| `GET` | `/api/stats` | Task totals, overdue count, and category/priority breakdowns |
| `POST` | `/api/seed` | Add sample tasks only when the database is empty |

Task fields are `id`, `title`, `description`, `priority`, `category`, `due_date`,
`completed`, `created_at`, and `updated_at`. Titles are required. Priorities are
`low`, `medium`, or `high`; due dates use `YYYY-MM-DD`. Status filters are
`all`, `active`, and `completed`. Invalid input returns `400`; unknown tasks
return `404`.

Example:

```bash
curl -X POST http://127.0.0.1:5000/api/tasks \
  -H 'Content-Type: application/json' \
  -d '{"title":"Write release notes","priority":"high","category":"Work"}'

curl 'http://127.0.0.1:5000/api/tasks?search=release&status=active'
```

## Tests

Install development dependencies and run the test suite:

```bash
python -m pip install -r requirements-dev.txt
pytest -q
```

Tests use a temporary SQLite database and do not modify the local task database.
GitHub Actions runs the same test suite on pushes and pull requests to `main`.

## Docker

Build and run the container with a persistent database volume:

```bash
docker build -t taskflow .
docker run --rm -p 5000:5000 -v taskflow-data:/app/instance taskflow
```

Then open <http://127.0.0.1:5000>. The database is stored in the mounted
`/app/instance` volume.
