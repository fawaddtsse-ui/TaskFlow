import re
from datetime import date, timedelta

import pytest

from app import _parse_quick_add, create_app


@pytest.fixture
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-session-key",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'karken13-test.db'}",
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        }
    )


def csrf_token(client):
    home = client.get("/")
    match = re.search(
        r'<meta name="csrf-token" content="([^"]+)"', home.get_data(as_text=True)
    )
    assert match
    return match.group(1)


def api(client, method, path, *, json=None):
    return getattr(client, method.lower())(
        path, json=json, headers={"X-CSRFToken": csrf_token(client)}
    )


def register(client, username="task-owner"):
    response = api(
        client,
        "post",
        "/api/auth/register",
        json={
            "username": username,
            "email": f"{username}@example.com",
            "password": "correct-horse-battery",
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["user"]


@pytest.fixture
def client(app):
    test_client = app.test_client()
    register(test_client)
    return test_client


def make_user(app, username):
    other = app.test_client()
    register(other, username=username)
    return other


def create_task(client, **overrides):
    payload = {"title": "Write project notes", "priority": "medium"}
    payload.update(overrides)
    response = api(client, "post", "/api/tasks", json=payload)
    assert response.status_code == 201, response.get_json()
    return response.get_json()["task"]


def get_task(client, task_id):
    response = client.get(f"/api/tasks/{task_id}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["task"]


def share_task(owner_client, task_id, username, permission):
    response = api(
        owner_client,
        "post",
        f"/api/tasks/{task_id}/shares",
        json={"user": username, "permission": permission},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["share"]


# --- Quick-add parsing -------------------------------------------------------


def test_quick_parser_tokens():
    today = date(2026, 12, 27)
    parsed = _parse_quick_add(
        "Call Ana tomorrow !high #phone @Family", today=today
    )
    assert parsed["title"] == "Call Ana"
    assert parsed["priority"] == "high"
    assert parsed["category"] == "Family"
    assert parsed["due_date"] == date(2026, 12, 28)
    assert parsed["tags"] == ["phone"]

    parsed = _parse_quick_add("Pay rent in 2w", today=today)
    assert parsed["due_date"] == date(2027, 1, 10)

    parsed = _parse_quick_add("Submit report 2027-01-15 !low", today=today)
    assert parsed["due_date"] == date(2027, 1, 15)
    assert parsed["priority"] == "low"

    parsed = _parse_quick_add("Buy milk #Groceries #groceries", today=today)
    assert parsed["tags"] == ["Groceries"]


@pytest.mark.parametrize(
    "text", ["!high #only-tags", "in 99999d Pay rent", "2026-13-40 Bad date"]
)
def test_quick_parser_rejects_invalid(text):
    with pytest.raises(ValueError):
        _parse_quick_add(text, today=date(2026, 12, 27))


def test_quick_add_endpoint(client):
    today = date.today()
    response = api(
        client,
        "post",
        "/api/tasks/quick",
        json={"text": "Water plants today !low #home"},
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["task"]["title"] == "Water plants"
    assert body["task"]["priority"] == "low"
    assert body["task"]["due_date"] == today.isoformat()
    assert body["task"]["tags"] == ["home"]
    assert body["parsed"]["due_date"] == today.isoformat()

    bad = api(client, "post", "/api/tasks/quick", json={})
    assert bad.status_code == 400


# --- Bulk operations ---------------------------------------------------------


def test_bulk_complete_reopen_priority_and_completed_at(client):
    first = create_task(client, title="First")
    second = create_task(client, title="Second")

    result = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [first["id"], second["id"]], "action": "complete"},
    )
    assert result.status_code == 200, result.get_json()
    assert result.get_json()["updated"] == [first["id"], second["id"]]
    assert result.get_json()["skipped"] == []

    completed = get_task(client, first["id"])
    assert completed["completed"] is True
    assert completed["completed_at"] is not None

    again = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [first["id"]], "action": "complete"},
    )
    assert again.get_json()["updated"] == []
    assert again.get_json()["skipped"] == [first["id"]]

    reopened = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [first["id"]], "action": "reopen"},
    )
    assert reopened.get_json()["updated"] == [first["id"]]
    reopened_task = get_task(client, first["id"])
    assert reopened_task["completed"] is False
    assert reopened_task["completed_at"] is None

    prioritized = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={
            "task_ids": [first["id"], second["id"]],
            "action": "set_priority",
            "priority": "high",
        },
    )
    assert prioritized.get_json()["updated"] == [first["id"], second["id"]]
    assert get_task(client, second["id"])["priority"] == "high"


@pytest.mark.parametrize(
    "payload",
    [
        {"task_ids": [], "action": "complete"},
        {"task_ids": [1], "action": "explode"},
        {"task_ids": [1], "action": "set_priority"},
        {"task_ids": [1], "action": "set_priority", "priority": "urgent"},
        {"task_ids": [1], "action": "complete", "extra": True},
        {"task_ids": ["1"], "action": "complete"},
    ],
)
def test_bulk_validation(client, payload):
    response = api(client, "post", "/api/tasks/bulk", json=payload)
    assert response.status_code == 400, response.get_json()


def test_bulk_complete_spawns_recurring_next(client, app):
    task = create_task(
        client,
        title="Daily standup notes",
        recurrence="daily",
        due_date="2030-01-01",
    )
    result = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [task["id"]], "action": "complete"},
    )
    assert result.get_json()["updated"] == [task["id"]]

    with app.app_context():
        from models import Task

        follow_up = (
            Task.query.filter_by(recurrence_source_id=task["id"]).one()
        )
        assert follow_up.due_date.isoformat() == "2030-01-02"
        assert follow_up.completed is False


def test_bulk_permissions_and_delete(client, app):
    editor_client = make_user(app, "editor-user")
    viewer_client = make_user(app, "viewer-user")
    task = create_task(client, title="Shared task")
    share_task(client, task["id"], "editor-user", "editor")
    share_task(client, task["id"], "viewer-user", "viewer")

    # Editors may complete, viewers may not.
    editor_result = api(
        editor_client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [task["id"]], "action": "complete"},
    )
    assert editor_result.get_json()["updated"] == [task["id"]]

    other = create_task(client, title="Owner only edit")
    share_task(client, other["id"], "viewer-user", "viewer")
    viewer_result = api(
        viewer_client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [other["id"]], "action": "complete"},
    )
    assert viewer_result.get_json()["skipped"] == [other["id"]]

    # Only owners may delete; unknown IDs are skipped, not errors.
    delete_attempt = api(
        editor_client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [other["id"], 999999], "action": "delete"},
    )
    by_editor = delete_attempt.get_json()
    assert by_editor["updated"] == []
    assert by_editor["skipped"] == [other["id"], 999999]

    deleted = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [task["id"]], "action": "delete"},
    )
    assert deleted.get_json()["updated"] == [task["id"]]
    assert client.get(f"/api/tasks/{task['id']}").status_code == 404


def test_completed_at_single_update_transitions(client):
    task = create_task(client, title="Toggle me")
    assert task["completed_at"] is None

    done = api(
        client, "patch", f"/api/tasks/{task['id']}", json={"completed": True}
    )
    assert done.get_json()["task"]["completed_at"] is not None

    reopened = api(
        client, "patch", f"/api/tasks/{task['id']}", json={"completed": False}
    )
    assert reopened.get_json()["task"]["completed_at"] is None


# --- Insights and iCalendar ---------------------------------------------------


def test_stats_insights(client):
    today = date.today()
    create_task(client, title="Due today", due_date=today.isoformat())
    create_task(
        client,
        title="Due tomorrow",
        due_date=(today + timedelta(days=1)).isoformat(),
    )
    create_task(
        client,
        title="Due later",
        due_date=(today + timedelta(days=10)).isoformat(),
    )
    create_task(
        client,
        title="Overdue",
        due_date=(today - timedelta(days=1)).isoformat(),
    )
    finished = create_task(client, title="Finished today")
    api(
        client,
        "patch",
        f"/api/tasks/{finished['id']}",
        json={"completed": True},
    )

    stats = client.get("/api/stats").get_json()
    assert stats["due_today"] == 1
    assert stats["due_next_7_days"] == 2
    assert stats["overdue"] == 1
    assert len(stats["workload_next_7_days"]) == 7
    assert stats["workload_next_7_days"][0] == {
        "date": today.isoformat(),
        "count": 1,
    }
    assert stats["workload_next_7_days"][1]["count"] == 1
    assert stats["completed_last_7_days"] == 1
    assert stats["completion_streak_days"] == 1


def test_calendar_export(client, app):
    today = date.today()
    dated = create_task(
        client,
        title="Dentist, bring card; x-ray",
        due_date=today.isoformat(),
    )
    done = create_task(
        client,
        title="Submit timesheet",
        due_date=(today + timedelta(days=1)).isoformat(),
        completed=True,
    )
    create_task(client, title="No due date task")

    anonymous = app.test_client()
    assert anonymous.get("/api/calendar.ics").status_code == 401

    response = client.get("/api/calendar.ics")
    assert response.status_code == 200
    assert response.content_type.startswith("text/calendar")
    body = response.get_data(as_text=True)
    assert "BEGIN:VCALENDAR" in body
    assert f"UID:{dated['id']}@karken" in body
    assert "Dentist\\, bring card\\; x-ray" in body
    assert "STATUS:COMPLETED" in body
    assert f"UID:{done['id']}@karken" in body
    assert "No due date task" not in body
