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
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'karken14-test.db'}",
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
    payload = {"title": "A task", "priority": "medium"}
    payload.update(overrides)
    response = api(client, "post", "/api/tasks", json=payload)
    assert response.status_code == 201, response.get_json()
    return response.get_json()["task"]


def get_task(client, task_id):
    response = client.get(f"/api/tasks/{task_id}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["task"]


def add_dependency(client, task_id, depends_on_id):
    return api(
        client,
        "post",
        f"/api/tasks/{task_id}/dependencies",
        json={"depends_on_id": depends_on_id},
    )


# --- Dependencies -------------------------------------------------------------


def test_dependency_blocks_completion_until_blocker_done(client):
    blocker = create_task(client, title="Blocker")
    task = create_task(client, title="Blocked task")

    created = add_dependency(client, task["id"], blocker["id"])
    assert created.status_code == 201, created.get_json()
    body_task = created.get_json()["task"]
    assert body_task["blocked_by"] == [blocker["id"]]
    assert body_task["is_blocked"] is True
    assert get_task(client, blocker["id"])["blocking"] == [task["id"]]
    assert get_task(client, blocker["id"])["is_blocked"] is False

    attempt = api(
        client, "patch", f"/api/tasks/{task['id']}", json={"completed": True}
    )
    assert attempt.status_code == 409

    bulk = api(
        client,
        "post",
        "/api/tasks/bulk",
        json={"task_ids": [task["id"]], "action": "complete"},
    )
    assert bulk.get_json()["updated"] == []
    assert bulk.get_json()["skipped"] == [task["id"]]

    api(
        client, "patch", f"/api/tasks/{blocker['id']}", json={"completed": True}
    )
    assert get_task(client, task["id"])["is_blocked"] is False

    done = api(
        client, "patch", f"/api/tasks/{task['id']}", json={"completed": True}
    )
    assert done.status_code == 200, done.get_json()
    assert done.get_json()["task"]["completed"] is True


def test_dependency_validation_and_cycle(client):
    first = create_task(client, title="First")
    second = create_task(client, title="Second")
    third = create_task(client, title="Third")

    assert add_dependency(client, first["id"], first["id"]).status_code == 400
    assert add_dependency(client, first["id"], 999999).status_code == 404
    assert (
        api(
            client,
            "post",
            f"/api/tasks/{first['id']}/dependencies",
            json={"depends_on_id": second["id"], "extra": 1},
        ).status_code
        == 400
    )
    assert (
        api(
            client,
            "post",
            f"/api/tasks/{first['id']}/dependencies",
            json={"depends_on_id": str(second["id"])},
        ).status_code
        == 400
    )

    assert add_dependency(client, first["id"], second["id"]).status_code == 201
    assert add_dependency(client, first["id"], second["id"]).status_code == 400
    assert add_dependency(client, second["id"], third["id"]).status_code == 201
    cycle = add_dependency(client, third["id"], first["id"])
    assert cycle.status_code == 409


def test_dependency_permissions_removal_and_blocker_delete(client, app):
    viewer_client = make_user(app, "viewer-user")
    blocker = create_task(client, title="Blocker")
    task = create_task(client, title="Guarded task")
    share = api(
        client,
        "post",
        f"/api/tasks/{task['id']}/shares",
        json={"user": "viewer-user", "permission": "viewer"},
    )
    assert share.status_code == 201, share.get_json()

    forbidden = api(
        viewer_client,
        "post",
        f"/api/tasks/{task['id']}/dependencies",
        json={"depends_on_id": blocker["id"]},
    )
    assert forbidden.status_code == 403

    assert add_dependency(client, task["id"], blocker["id"]).status_code == 201
    missing = api(
        client, "delete", f"/api/tasks/{task['id']}/dependencies/{blocker['id'] + 500}"
    )
    assert missing.status_code == 404

    # Deleting the blocker cascades the dependency away and unblocks the task.
    deleted = api(client, "delete", f"/api/tasks/{blocker['id']}")
    assert deleted.status_code == 200, deleted.get_json()
    task_now = get_task(client, task["id"])
    assert task_now["blocked_by"] == []
    assert task_now["is_blocked"] is False


def test_dependency_removal_reenables_completion(client):
    blocker = create_task(client, title="Blocker")
    task = create_task(client, title="Blocked task")
    assert add_dependency(client, task["id"], blocker["id"]).status_code == 201

    removed = api(
        client,
        "delete",
        f"/api/tasks/{task['id']}/dependencies/{blocker['id']}",
    )
    assert removed.status_code == 200, removed.get_json()
    assert removed.get_json()["task"]["blocked_by"] == []

    done = api(
        client, "patch", f"/api/tasks/{task['id']}", json={"completed": True}
    )
    assert done.status_code == 200, done.get_json()


# --- Smart status filters ------------------------------------------------------


def test_smart_status_filters(client):
    today = date.today()
    create_task(
        client, title="Overdue one", due_date=(today - timedelta(days=1)).isoformat()
    )
    create_task(client, title="Due today one", due_date=today.isoformat())
    create_task(
        client,
        title="Due soon",
        due_date=(today + timedelta(days=3)).isoformat(),
    )
    create_task(
        client,
        title="Due later",
        due_date=(today + timedelta(days=10)).isoformat(),
    )
    create_task(
        client,
        title="Completed overdue",
        due_date=(today - timedelta(days=2)).isoformat(),
        completed=True,
    )

    def titles(status):
        response = client.get(f"/api/tasks?status={status}")
        assert response.status_code == 200, response.get_json()
        return {task["title"] for task in response.get_json()["tasks"]}

    assert titles("overdue") == {"Overdue one"}
    assert titles("today") == {"Due today one"}
    assert titles("upcoming") == {"Due today one", "Due soon"}
    assert client.get("/api/tasks?status=bogus").status_code == 400


# --- Quick-add 1.4 phrases ------------------------------------------------------


def test_quick_parser_weekdays_and_relative_words():
    monday = date(2026, 12, 21)  # a Monday
    assert monday.weekday() == 0

    parsed = _parse_quick_add("File taxes friday", today=monday)
    assert parsed["due_date"] == date(2026, 12, 25)

    parsed = _parse_quick_add("Standup monday", today=monday)
    assert parsed["due_date"] == monday

    parsed = _parse_quick_add("Pay rent in 3 days", today=monday)
    assert parsed["due_date"] == monday + timedelta(days=3)

    parsed = _parse_quick_add("Renew license in 2 weeks", today=monday)
    assert parsed["due_date"] == monday + timedelta(weeks=2)

    parsed = _parse_quick_add("Submit on 2027-01-15", today=monday)
    assert parsed["title"] == "Submit"
    assert parsed["due_date"] == date(2027, 1, 15)

    parsed = _parse_quick_add("Call on friday please", today=monday)
    assert parsed["title"] == "Call please"
    assert parsed["due_date"] == date(2026, 12, 25)

    parsed = _parse_quick_add("in the park picnic", today=monday)
    assert parsed["title"] == "in the park picnic"
    assert parsed["due_date"] is None


# --- Template tags fix -----------------------------------------------------------


def test_template_tags_roundtrip(client):
    created = api(
        client,
        "post",
        "/api/templates",
        json={
            "name": "Weekly review",
            "title": "Review the week",
            "tags": ["alpha", "beta"],
        },
    )
    assert created.status_code == 201, created.get_json()
    template_id = created.get_json()["template"]["id"]

    detail = client.get(f"/api/templates/{template_id}").get_json()["template"]
    assert detail["tags"] == ["alpha", "beta"]

    listed = client.get("/api/templates").get_json()["templates"]
    assert listed[0]["tags"] == ["alpha", "beta"]

    applied = api(client, "post", f"/api/templates/{template_id}/apply")
    assert applied.status_code == 201, applied.get_json()
    assert applied.get_json()["task"]["tags"] == ["alpha", "beta"]


# --- iCalendar DTEND + stats focus ------------------------------------------------


def test_calendar_export_includes_dtend(client):
    today = date.today()
    create_task(client, title="Timed entry", due_date=today.isoformat())
    body = client.get("/api/calendar.ics").get_data(as_text=True)
    assert f"DTSTART;VALUE=DATE:{today.strftime('%Y%m%d')}" in body
    expected_end = (today + timedelta(days=1)).strftime("%Y%m%d")
    assert f"DTEND;VALUE=DATE:{expected_end}" in body


def test_stats_focus_list(client):
    today = date.today()
    overdue = create_task(
        client,
        title="Old low",
        priority="low",
        due_date=(today - timedelta(days=1)).isoformat(),
    )
    due_today = create_task(
        client, title="Today high", priority="high", due_date=today.isoformat()
    )
    tomorrow = create_task(
        client,
        title="Tomorrow med",
        priority="medium",
        due_date=(today + timedelta(days=1)).isoformat(),
    )
    for offset in (2, 3, 4):
        create_task(
            client,
            title=f"Later {offset}",
            due_date=(today + timedelta(days=offset)).isoformat(),
        )
    finished = create_task(
        client,
        title="Already done",
        due_date=today.isoformat(),
        completed=True,
    )

    stats = client.get("/api/stats").get_json()
    focus_ids = [item["id"] for item in stats["focus"]]
    assert len(focus_ids) == 5
    assert focus_ids[:3] == [overdue["id"], due_today["id"], tomorrow["id"]]
    assert finished["id"] not in focus_ids
    assert stats["focus"][0]["due_date"] == (today - timedelta(days=1)).isoformat()
