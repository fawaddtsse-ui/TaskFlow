import io
import re
from datetime import date, timedelta

import pytest

from app import create_app


@pytest.fixture
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-session-key",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'kraken-test.db'}",
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        }
    )


@pytest.fixture
def client(app):
    test_client = app.test_client()
    register_user(test_client)
    return test_client


def csrf_token(client):
    response = client.get("/")
    match = re.search(
        r'<meta name="csrf-token" content="([^"]+)"',
        response.get_data(as_text=True),
    )
    assert match
    return match.group(1)


def api(client, method, path, *, json=None, data=None):
    headers = {"X-CSRFToken": csrf_token(client)}
    request_method = getattr(client, method.lower())
    return request_method(path, json=json, data=data, headers=headers)


def register_user(client, username="task-owner", email=None, password="correct-horse-battery"):
    email = email or f"{username}@example.com"
    return api(
        client,
        "post",
        "/api/auth/register",
        json={"username": username, "email": email, "password": password},
    )


def create_task(client, **overrides):
    payload = {
        "title": "Write project notes",
        "description": "Summarize the decisions",
        "priority": "medium",
        "category": "Work",
    }
    payload.update(overrides)
    response = api(client, "post", "/api/tasks", json=payload)
    assert response.status_code == 201, response.get_json()
    return response.get_json()["task"]


def test_home_health_and_unauthenticated_api(app):
    anonymous = app.test_client()
    assert anonymous.get("/").status_code == 200
    assert anonymous.get("/health").get_json() == {
        "status": "ok",
        "name": "Kraken",
        "version": "1.1",
    }
    assert anonymous.get("/api/tasks").status_code == 401


def test_registration_login_logout_and_csrf(app):
    client = app.test_client()
    response = register_user(client, username="alice")
    assert response.status_code == 201
    assert response.get_json()["user"]["username"] == "alice"
    assert client.get("/api/auth/me").get_json()["authenticated"] is True

    with app.app_context():
        from models import User

        user = User.query.filter_by(username="alice").one()
        assert user.password_hash != "correct-horse-battery"
        assert user.check_password("correct-horse-battery")

    bad_csrf = client.post("/api/auth/logout")
    assert bad_csrf.status_code == 400

    assert api(
        client,
        "post",
        "/api/auth/logout",
    ).status_code == 200
    assert client.get("/api/auth/me").get_json()["authenticated"] is False
    login = api(
        client,
        "post",
        "/api/auth/login",
        json={"identity": "alice", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200
    assert client.get("/api/auth/me").get_json()["authenticated"] is True
    invalid_login = api(
        client,
        "post",
        "/api/auth/login",
        json={"identity": "alice", "password": "incorrect-password"},
    )
    assert invalid_login.status_code == 401


@pytest.mark.parametrize(
    ("username", "email", "password"),
    [
        ("ab", "valid@example.com", "correct-horse-battery"),
        ("validuser", "invalid", "correct-horse-battery"),
        ("validuser", "valid@example.com", "short"),
    ],
)
def test_registration_validation(app, username, email, password):
    client = app.test_client()
    response = register_user(
        client, username=username, email=email, password=password
    )
    assert response.status_code == 400


def test_create_list_validation_and_missing_csrf(client, app):
    created = create_task(
        client,
        title="  Finish the report  ",
        description="First draft",
        priority="high",
        due_date="2030-04-15",
    )
    assert created["title"] == "Finish the report"
    assert created["completed"] is False
    assert created["permission"] == "owner"

    listed = api(client, "get", "/api/tasks").get_json()["tasks"]
    assert listed[0]["id"] == created["id"]
    assert api(client, "get", f"/api/tasks/{created['id']}").get_json()["task"]["title"] == (
        "Finish the report"
    )

    anonymous_csrf_client = app.test_client()
    register_user(anonymous_csrf_client, username="csrf-user")
    missing_csrf = anonymous_csrf_client.post(
        "/api/tasks", json={"title": "CSRF must be checked"}
    )
    assert missing_csrf.status_code == 400


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"title": "   "}, "Title is required"),
        ({"title": "Valid", "priority": "urgent"}, "Priority must be"),
        ({"title": "Valid", "due_date": "not-a-date"}, "Due date must"),
        ({"title": "Valid", "recurrence": "hourly"}, "Recurrence must"),
        ({"title": "Valid", "recurrence": ["daily"]}, "Recurrence must"),
        ({"title": "Valid", "extra": "nope"}, "Unsupported field"),
    ],
)
def test_task_validation(client, payload, message):
    response = api(client, "post", "/api/tasks", json=payload)
    assert response.status_code == 400
    assert message in response.get_json()["error"]
    assert api(client, "get", "/api/tasks").get_json()["tasks"] == []


def test_update_completion_and_delete(client):
    task = create_task(client)
    response = api(
        client,
        "patch",
        f"/api/tasks/{task['id']}",
        json={"completed": True, "title": "Revised notes"},
    )
    assert response.status_code == 200
    assert response.get_json()["task"]["completed"] is True
    assert response.get_json()["task"]["title"] == "Revised notes"

    missing = api(client, "patch", "/api/tasks/999", json={"completed": True})
    assert missing.status_code == 404
    deleted = api(client, "delete", f"/api/tasks/{task['id']}")
    assert deleted.status_code == 200
    assert api(client, "get", f"/api/tasks/{task['id']}").status_code == 404


@pytest.mark.parametrize(
    ("recurrence", "due_date", "next_due_date"),
    [
        ("daily", "2025-04-30", "2025-05-01"),
        ("weekly", "2025-04-30", "2025-05-07"),
        ("monthly", "2025-01-31", "2025-02-28"),
    ],
)
def test_recurring_task_creates_next_occurrence(
    client, recurrence, due_date, next_due_date
):
    task = create_task(
        client,
        title="Recurring task",
        due_date=due_date,
        recurrence=recurrence,
    )
    response = api(
        client,
        "patch",
        f"/api/tasks/{task['id']}",
        json={"completed": True},
    )
    assert response.status_code == 200
    tasks = api(client, "get", "/api/tasks").get_json()["tasks"]
    next_task = next(item for item in tasks if item["id"] != task["id"])
    assert next_task["completed"] is False
    assert next_task["due_date"] == next_due_date
    assert next_task["recurrence"] == recurrence
    api(client, "patch", f"/api/tasks/{task['id']}", json={"completed": True})
    assert len(api(client, "get", "/api/tasks").get_json()["tasks"]) == 2


def test_search_filter_and_reporting(client):
    first = create_task(
        client,
        title="Prepare presentation",
        description="Quarterly results",
        category="Work",
        priority="high",
        due_date=(date.today() + timedelta(days=2)).isoformat(),
    )
    create_task(
        client,
        title="Buy groceries",
        category="Personal",
        priority="low",
        due_date=(date.today() - timedelta(days=1)).isoformat(),
    )
    create_task(
        client,
        title="Review slides",
        category="Work",
        completed=True,
    )

    search = api(client, "get", "/api/tasks?search=QUARTERLY").get_json()["tasks"]
    assert [item["id"] for item in search] == [first["id"]]
    filtered = api(
        client,
        "get",
        "/api/tasks?title=presentation&category=work&priority=high&status=active",
    ).get_json()["tasks"]
    assert [item["id"] for item in filtered] == [first["id"]]
    due = api(
        client,
        "get",
        f"/api/tasks?due_from={date.today().isoformat()}",
    ).get_json()["tasks"]
    assert all(item["title"] != "Buy groceries" for item in due)

    stats = api(client, "get", "/api/stats").get_json()
    assert stats["total"] == 3
    assert stats["completed"] == 1
    assert stats["active"] == 2
    assert stats["overdue"] == 1
    assert stats["completion_rate"] == pytest.approx(33.3, abs=0.1)
    assert stats["by_priority"] == {"high": 1, "medium": 1, "low": 1}


def test_task_sharing_permissions(app, client):
    task = create_task(client)
    viewer = app.test_client()
    assert register_user(viewer, username="task-viewer").status_code == 201

    owner_shares = api(
        client,
        "post",
        f"/api/tasks/{task['id']}/shares",
        json={"user": "task-viewer", "permission": "viewer"},
    )
    assert owner_shares.status_code == 201
    shared_filter = api(
        client,
        "get",
        "/api/tasks?shared_user=task-viewer",
    ).get_json()["tasks"]
    assert [item["id"] for item in shared_filter] == [task["id"]]
    visible = api(viewer, "get", "/api/tasks").get_json()["tasks"]
    assert visible[0]["permission"] == "viewer"
    assert visible[0]["can_edit"] is False

    denied_update = api(
        viewer,
        "patch",
        f"/api/tasks/{task['id']}",
        json={"title": "Should not update"},
    )
    assert denied_update.status_code == 403
    assert api(viewer, "delete", f"/api/tasks/{task['id']}").status_code == 403
    assert api(viewer, "get", f"/api/tasks/{task['id']}/shares").status_code == 403

    changed_role = api(
        client,
        "post",
        f"/api/tasks/{task['id']}/shares",
        json={"user": "task-viewer", "permission": "editor"},
    )
    assert changed_role.status_code == 201
    edited = api(
        viewer,
        "patch",
        f"/api/tasks/{task['id']}",
        json={"title": "Editor update"},
    )
    assert edited.status_code == 200

def test_owner_can_revoke_share(app, client):
    task = create_task(client)
    viewer = app.test_client()
    register_user(viewer, username="shared-user")
    user_id = api(viewer, "get", "/api/auth/me").get_json()["user"]["id"]
    assert api(
        client,
        "post",
        f"/api/tasks/{task['id']}/shares",
        json={"user": "shared-user", "permission": "viewer"},
    ).status_code == 201
    response = api(
        client,
        "delete",
        f"/api/tasks/{task['id']}/shares/{user_id}",
    )
    assert response.status_code == 200
    assert api(viewer, "get", f"/api/tasks/{task['id']}").status_code == 404


def test_attachment_upload_download_access_and_delete(app, client):
    task = create_task(client)
    viewer = app.test_client()
    editor = app.test_client()
    register_user(viewer, username="file-viewer")
    register_user(editor, username="file-editor")
    for user, permission in ((viewer, "viewer"), (editor, "editor")):
        response = api(
            client,
            "post",
            f"/api/tasks/{task['id']}/shares",
            json={"user": api(user, "get", "/api/auth/me").get_json()["user"]["username"],
                  "permission": permission},
        )
        assert response.status_code == 201

    viewer_upload = api(
        viewer,
        "post",
        f"/api/tasks/{task['id']}/attachments",
        data={"file": (io.BytesIO(b"%PDF-1.7"), "viewer.pdf")},
    )
    assert viewer_upload.status_code == 403

    upload = api(
        client,
        "post",
        f"/api/tasks/{task['id']}/attachments",
        data={"file": (io.BytesIO(b"\x89PNG\r\n\x1a\nimage"), "../../proof.png")},
    )
    assert upload.status_code == 201
    attachment_id = upload.get_json()["attachment"]["id"]

    download = api(
        viewer,
        "get",
        f"/api/attachments/{attachment_id}/download",
    )
    assert download.status_code == 200
    assert download.data.startswith(b"\x89PNG\r\n\x1a\n")
    assert api(
        viewer,
        "delete",
        f"/api/attachments/{attachment_id}",
    ).status_code == 403
    assert api(
        editor,
        "delete",
        f"/api/attachments/{attachment_id}",
    ).status_code == 200


def test_attachment_type_validation_and_isolation(app, client):
    task = create_task(client)
    invalid_type = api(
        client,
        "post",
        f"/api/tasks/{task['id']}/attachments",
        data={"file": (io.BytesIO(b"<svg/>"), "unsafe.svg")},
    )
    assert invalid_type.status_code == 400

    other = app.test_client()
    register_user(other, username="attachment-outsider")
    assert api(
        other,
        "get",
        f"/api/tasks/{task['id']}/attachments",
    ).status_code == 404


def test_due_reminders_create_notifications_and_are_idempotent(client, app):
    task = create_task(
        client,
        title="Past due task",
        due_date=(date.today() - timedelta(days=1)).isoformat(),
    )
    runner = app.test_cli_runner()
    first = runner.invoke(args=["send-reminders"])
    assert first.exit_code == 0
    notices = api(client, "get", "/api/notifications?unread=true").get_json()
    assert notices["unread_count"] == 1
    assert notices["notifications"][0]["task_id"] == task["id"]

    second = runner.invoke(args=["send-reminders"])
    assert second.exit_code == 0
    assert "Created 0" in second.output
    notice_id = notices["notifications"][0]["id"]
    marked = api(
        client,
        "patch",
        f"/api/notifications/{notice_id}",
        json={"read": True},
    )
    assert marked.status_code == 200
    assert marked.get_json()["notification"]["read"] is True


def test_seed_is_authenticated_and_idempotent(client):
    first = api(client, "post", "/api/seed")
    assert first.status_code == 200
    assert first.get_json()["created"] == 3
    second = api(client, "post", "/api/seed")
    assert second.get_json()["created"] == 0
    assert len(api(client, "get", "/api/tasks").get_json()["tasks"]) == 3


def test_s3_configuration_requires_bucket():
    with pytest.raises(RuntimeError, match="S3_BUCKET is required"):
        create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "KRAKEN_STORAGE_BACKEND": "s3",
                "S3_BUCKET": None,
            }
        )
