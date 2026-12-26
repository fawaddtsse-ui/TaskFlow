"""Small stdlib-only client for the Arena API.

Arena exposes OpenAI-compatible endpoints (base URL
``https://api.arena.ai/v1``) authenticated with a bearer API key. This
client intentionally uses only the standard library so TaskFlow does not
need an additional SDK dependency. Leave ``ARENA_API_KEY`` unset to
disable the integration; no network call is made when it is not set.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DEFAULT_ARENA_BASE_URL = "https://api.arena.ai/v1"
DEFAULT_ARENA_MODEL = "arena-auto"
DEFAULT_ARENA_TIMEOUT_SECONDS = 30.0


class ArenaError(RuntimeError):
    """An Arena API request failed."""

    def __init__(self, message, *, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class ArenaNotConfiguredError(ArenaError):
    """Raised when an Arena call is attempted without an API key."""


def normalize_arena_base_url(value=None):
    """Return an OpenAI-compatible Arena base URL ending in ``/v1``."""
    raw = str(value or "").strip() or DEFAULT_ARENA_BASE_URL
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("ARENA_BASE_URL must be an http(s) URL.")
    if parsed.query or parsed.fragment:
        raise ValueError(
            "ARENA_BASE_URL must not contain a query string or fragment."
        )
    base = raw.rstrip("/")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return base


def _redact(text, secret):
    if secret:
        return text.replace(secret, "[redacted]")
    return text


@dataclass(frozen=True)
class ArenaConfig:
    api_key: str | None = None
    base_url: str = DEFAULT_ARENA_BASE_URL
    model: str = DEFAULT_ARENA_MODEL
    timeout_seconds: float = DEFAULT_ARENA_TIMEOUT_SECONDS

    @classmethod
    def from_mapping(cls, config: Mapping[str, Any]) -> "ArenaConfig":
        raw_timeout = config.get(
            "ARENA_TIMEOUT_SECONDS", DEFAULT_ARENA_TIMEOUT_SECONDS
        )
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError):
            raise ValueError("ARENA_TIMEOUT_SECONDS must be a number.") from None
        if timeout <= 0:
            raise ValueError("ARENA_TIMEOUT_SECONDS must be positive.")
        return cls(
            api_key=str(config.get("ARENA_API_KEY") or "").strip() or None,
            base_url=normalize_arena_base_url(config.get("ARENA_BASE_URL")),
            model=str(config.get("ARENA_MODEL") or "").strip()
            or DEFAULT_ARENA_MODEL,
            timeout_seconds=timeout,
        )

    @property
    def configured(self):
        return bool(self.api_key)


class ArenaClient:
    """Minimal Arena API client (OpenAI-compatible chat/models endpoints)."""

    def __init__(
        self,
        config: ArenaConfig | Mapping[str, Any] | None = None,
        *,
        opener: Callable | None = None,
    ):
        if config is None:
            import os

            config = ArenaConfig.from_mapping(os.environ)
        elif isinstance(config, Mapping):
            config = ArenaConfig.from_mapping(config)
        self.config = config
        self._opener = opener or urlopen

    @property
    def configured(self):
        return self.config.configured

    def list_models(self):
        """Return the models available to the configured API key."""
        return self._request("GET", "/models")

    def chat_completion(self, messages, *, model=None, **extra):
        """Send an OpenAI-compatible chat completion request."""
        if not isinstance(messages, list) or not messages:
            raise ValueError("messages must be a non-empty list.")
        for message in messages:
            if (
                not isinstance(message, dict)
                or "role" not in message
                or "content" not in message
            ):
                raise ValueError(
                    "Each message must be an object with role and content."
                )
        payload = {"model": model or self.config.model, "messages": messages}
        payload.update(extra)
        return self._request("POST", "/chat/completions", payload)

    def _request(self, method, path, payload=None):
        if not self.configured:
            raise ArenaNotConfiguredError(
                "Arena API is not configured. Set ARENA_API_KEY in the "
                "environment (see .env.example)."
            )
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
            # An explicit UA avoids bot-filter false positives that the
            # default "Python-urllib" signature can trigger.
            "User-Agent": "Karken-ArenaClient/1.0",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            f"{self.config.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener(
                request, timeout=self.config.timeout_seconds
            ) as response:
                body = response.read()
        except HTTPError as error:
            detail = ""
            try:
                detail = _redact(
                    error.read().decode("utf-8", "replace").strip(),
                    self.config.api_key,
                )
            except Exception:
                detail = ""
            retry_after = None
            if error.headers is not None:
                retry_after = error.headers.get("Retry-After")
            message = f"Arena API request failed with HTTP {error.code}"
            message += f": {detail[:500]}" if detail else "."
            raise ArenaError(
                message, status=error.code, retry_after=retry_after
            ) from None
        except (URLError, TimeoutError) as error:
            reason = _redact(str(getattr(error, "reason", error)), self.config.api_key)
            raise ArenaError(
                f"Could not reach Arena API at {self.config.base_url}: {reason}"
            ) from None

        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ArenaError("Arena API returned a non-JSON response.") from error
        if not isinstance(parsed, dict):
            raise ArenaError("Arena API returned an unexpected non-object response.")
        return parsed


def arena_client_from_config(config: Mapping[str, Any]) -> ArenaClient:
    return ArenaClient(ArenaConfig.from_mapping(config))
