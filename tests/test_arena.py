import io
import json
import re
from urllib.error import HTTPError

import pytest

from app import create_app
from arena_client import (
    ArenaConfig,
    ArenaError,
    ArenaNotConfiguredError,
    normalize_arena_base_url,
)


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class FakeOpener:
    def __init__(self, payload=None, error=None):
        self.payload = payload if payload is not None else {"data": []}
        self.error = error
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return FakeResponse(self.payload)


def make_config(**overrides):
    values = {
        "ARENA_API_KEY": "test-arena-key",
        "ARENA_BASE_URL": "https://api.arena.ai/v1",
        "ARENA_MODEL": "arena-auto",
        "ARENA_TIMEOUT_SECONDS": 12,
    }
    values.update(overrides)
    return ArenaConfig.from_mapping(values)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "https://api.arena.ai/v1"),
        ("https://api.arena.ai", "https://api.arena.ai/v1"),
        ("https://api.arena.ai/v1/", "https://api.arena.ai/v1"),
        ("http://localhost:9090/v1", "http://localhost:9090/v1"),
    ],
)
def test_normalize_arena_base_url(value, expected):
    assert normalize_arena_base_url(value) == expected


@pytest.mark.parametrize(
    "value", ["ftp://api.arena.ai/v1", "api.arena.ai/v1", "https://x.test/v1?a=1"]
)
def test_normalize_arena_base_url_rejects_invalid(value):
    with pytest.raises(ValueError):
        normalize_arena_base_url(value)


def test_list_models_sends_bearer_key_and_parses_response():
    opener = FakeOpener({"data": [{"id": "arena-auto"}]})
    client_config = make_config()
    from arena_client import ArenaClient

    client = ArenaClient(client_config, opener=opener)
    payload = client.list_models()

    assert payload == {"data": [{"id": "arena-auto"}]}
    assert len(opener.requests) == 1
    request = opener.requests[0]
    assert request.full_url == "https://api.arena.ai/v1/models"
    assert request.get_method() == "GET"
    assert request.headers["Authorization"] == "Bearer test-arena-key"
    assert opener.timeouts == [12.0]


def test_chat_completion_payload_uses_configured_model():
    opener = FakeOpener({"choices": [{"message": {"content": "hi"}}]})
    from arena_client import ArenaClient

    client = ArenaClient(make_config(ARENA_MODEL="direct-model"), opener=opener)
    result = client.chat_completion([{"role": "user", "content": "Hello"}])

    assert result["choices"][0]["message"]["content"] == "hi"
    sent = json.loads(opener.requests[0].data.decode("utf-8"))
    assert sent["model"] == "direct-model"
    assert sent["messages"] == [{"role": "user", "content": "Hello"}]
    assert opener.requests[0].full_url == "https://api.arena.ai/v1/chat/completions"


def test_unconfigured_client_makes_no_network_call():
    opener = FakeOpener()
    from arena_client import ArenaClient

    client = ArenaClient(make_config(ARENA_API_KEY=""), opener=opener)
    assert client.configured is False
    with pytest.raises(ArenaNotConfiguredError):
        client.list_models()
    assert opener.requests == []


def test_http_error_does_not_leak_api_key():
    body = io.BytesIO(b'{"error": "bad key test-arena-key"}')
    error = HTTPError(
        "https://api.arena.ai/v1/models", 401, "Unauthorized", {}, body
    )
    from arena_client import ArenaClient

    client = ArenaClient(make_config(), opener=FakeOpener(error=error))
    with pytest.raises(ArenaError) as excinfo:
        client.list_models()
    assert excinfo.value.status == 401
    assert "test-arena-key" not in str(excinfo.value)


def _make_app(tmp_path, **arena_overrides):
    config = {
        "TESTING": True,
        "SECRET_KEY": "test-only-session-key",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'arena-test.db'}",
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        "ARENA_BASE_URL": "https://api.arena.ai",
    }
    config.update(arena_overrides)
    return create_app(config)


def _register(client):
    home = client.get("/")
    match = re.search(
        r'<meta name="csrf-token" content="([^"]+)"', home.get_data(as_text=True)
    )
    assert match
    response = client.post(
        "/api/auth/register",
        json={
            "username": "task-owner",
            "email": "task-owner@example.com",
            "password": "correct-horse-battery",
        },
        headers={"X-CSRFToken": match.group(1)},
    )
    assert response.status_code == 201, response.get_json()


def test_arena_status_requires_login_and_never_returns_key(tmp_path):
    app = _make_app(tmp_path, ARENA_API_KEY="test-arena-key")
    anonymous = app.test_client()
    assert anonymous.get("/api/arena/status").status_code == 401

    client = app.test_client()
    _register(client)
    response = client.get("/api/arena/status")
    assert response.status_code == 200
    assert response.get_json() == {
        "configured": True,
        "base_url": "https://api.arena.ai/v1",
        "model": "arena-auto",
    }
    assert "test-arena-key" not in response.get_data(as_text=True)


def test_arena_status_reports_unconfigured(tmp_path):
    app = _make_app(tmp_path)
    client = app.test_client()
    _register(client)
    payload = client.get("/api/arena/status").get_json()
    assert payload["configured"] is False


def test_check_arena_cli_fails_cleanly_without_key(tmp_path):
    app = _make_app(tmp_path)
    result = app.test_cli_runner().invoke(args=["check-arena"])
    assert result.exit_code == 1
    assert "not configured" in result.output
    assert "test-arena-key" not in result.output


def test_check_arena_cli_succeeds_with_key(tmp_path, monkeypatch):
    import arena_client

    app = _make_app(tmp_path, ARENA_API_KEY="test-arena-key")
    opener = FakeOpener({"data": [{"id": "arena-auto"}, {"id": "direct-1"}]})
    monkeypatch.setattr(arena_client, "urlopen", opener)

    result = app.test_cli_runner().invoke(args=["check-arena"])
    assert result.exit_code == 0, result.output
    assert "connection OK" in result.output
    assert "arena-auto" in result.output
    assert "test-arena-key" not in result.output
    assert opener.requests[0].headers["Authorization"] == "Bearer test-arena-key"
