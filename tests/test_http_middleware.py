from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest
from starlette.types import Message

from backend.core.http_middleware import RequestContextMiddleware


def test_unhandled_error_logs_only_exception_type_and_returns_sanitized_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        raise RuntimeError("sensitive request detail")

    received: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        received.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": [],
        "state": {},
    }

    with caplog.at_level(logging.ERROR, logger="backend.request"):
        asyncio.run(RequestContextMiddleware(failing_app)(scope, receive, send))

    assert "Unhandled request failure (RuntimeError)" in caplog.text
    assert "sensitive request detail" not in caplog.text
    response_start = next(
        message for message in received if message["type"] == "http.response.start"
    )
    assert response_start["status"] == 500
    response_body = next(message for message in received if message["type"] == "http.response.body")
    assert json.loads(response_body["body"])["message"] == "The request could not be completed"
