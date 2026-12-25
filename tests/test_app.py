import pytest

from app import create_app


@pytest.fixture
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "taskflow-test.db"),
        }
    )


@pytest.fixture
def client(app):
    return app.test_client()


def create_task(client, **overrides):
    payload = {
        "title": "Write project notes",
        "description": "Summarize the decisions",
        "priority": "medium",
        "category": "Work",
    }
    payload.update(overrides)
    response = client.post("/api/tasks", json=payload)
    assert response.status_code == 201
    return response.get_json()["task"]


def test_home_and_health(client):
    assert client.get("/").status_code == 200
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_create_and_list_tasks(client):
    created = create_task(
        client,
        title="  Finish the report  ",
        description="First draft",
        priority="high",
        due_date="2030-04-15",
    )
    assert created["title"] == "Finish the report"
    assert created["completed"] is False
    assert created["created_at"] == created["updated_at"]

    response = client.get("/api/tasks")
    assert response.status_code == 200
    assert response.get_json()["tasks"] == [created]

    detail = client.get(f"/api/tasks/{created['id']}")
    assert detail.get_json()["task"] == created


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"title": "   "}, "Title is required"),
        ({"title": "Valid", "priority": "urgent"}, "Priority must be"),
        ({"title": "Valid", "due_date": "not-a-date"}, "Due date must be"),
        ({"title": "Valid", "extra": "nope"}, "Unsupported field"),
    ],
)
def test_create_validation(client, payload, message):
    response = client.post("/api/tasks", json=payload)
    assert response.status_code == 400
    assert message in response.get_json()["error"]
    assert client.get("/api/tasks").get_json()["tasks"] == []


def test_request_body_must_be_json(client):
    response = client.post("/api/tasks", data="title=hello")
    assert response.status_code == 400
    assert "application/json" in response.get_json()["error"]


def test_update_and_completion(client):
    task = create_task(client)
    response = client.patch(
        f"/api/tasks/{task['id']}",
        json={"completed": True, "title": "Revised notes"},
    )
    assert response.status_code == 200
    updated = response.get_json()["task"]
    assert updated["completed"] is True
    assert updated["title"] == "Revised notes"
    assert updated["updated_at"] >= task["updated_at"]

    missing = client.patch("/api/tasks/999", json={"completed": True})
    assert missing.status_code == 404


def test_delete_task(client):
    task = create_task(client)
    response = client.delete(f"/api/tasks/{task['id']}")
    assert response.status_code == 200
    assert response.get_json()["message"] == "Task deleted."
    assert client.get(f"/api/tasks/{task['id']}").status_code == 404
    assert client.delete(f"/api/tasks/{task['id']}").status_code == 404


def test_search_and_filters(client):
    task = create_task(
        client,
        title="Prepare presentation",
        description="Quarterly results",
        category="Work",
    )
    create_task(client, title="Buy groceries", category="Personal", priority="low")
    create_task(client, title="Review slides", category="Work", completed=True)

    search = client.get("/api/tasks", query_string={"search": "QUARTERLY"})
    assert [item["id"] for item in search.get_json()["tasks"]] == [task["id"]]

    active_work = client.get(
        "/api/tasks", query_string={"status": "active", "category": "work"}
    )
    assert [item["title"] for item in active_work.get_json()["tasks"]] == [
        "Prepare presentation"
    ]

    completed = client.get("/api/tasks", query_string={"status": "completed"})
    assert [item["title"] for item in completed.get_json()["tasks"]] == [
        "Review slides"
    ]
    assert client.get("/api/tasks", query_string={"status": "done"}).status_code == 400


def test_statistics(client):
    create_task(client, title="Active high", priority="high", category="Work")
    create_task(
        client,
        title="Completed low",
        priority="low",
        category="Personal",
        completed=True,
    )

    response = client.get("/api/stats")
    assert response.status_code == 200
    assert response.get_json() == {
        "total": 2,
        "completed": 1,
        "active": 1,
        "overdue": 0,
        "by_priority": {"high": 1, "low": 1},
        "by_category": [
            {"category": "Personal", "count": 1},
            {"category": "Work", "count": 1},
        ],
    }


def test_seed_only_populates_empty_database(client):
    seeded = client.post("/api/seed")
    assert seeded.status_code == 200
    assert seeded.get_json()["created"] == 3
    assert len(client.get("/api/tasks").get_json()["tasks"]) == 3

    repeated = client.post("/api/seed")
    assert repeated.get_json()["created"] == 0
    assert len(client.get("/api/tasks").get_json()["tasks"]) == 3
