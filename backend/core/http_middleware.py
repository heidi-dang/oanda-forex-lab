"""Request correlation, bounded bodies, and sanitized uncaught-error handling."""

from __future__ import annotations

import json
import logging
from collections import deque
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_REQUEST_BODY_BYTES = 1_048_576
logger = logging.getLogger("backend.request")


def _error_body(status_code: int, request_id: str) -> bytes:
    code, message = {
        413: ("request_too_large", "Request body exceeds the configured limit"),
        500: ("internal_error", "The request could not be completed"),
    }[status_code]
    return json.dumps(
        {"code": code, "message": message, "requestId": request_id},
        separators=(",", ":"),
    ).encode("utf-8")


class RequestContextMiddleware:
    """Apply a request ID and body cap without logging user-supplied content."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid4())
        state = scope.setdefault("state", {})
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["request_id"] = request_id
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        async def send_error(status_code: int) -> None:
            body = _error_body(status_code, request_id)
            await send_with_request_id(
                {
                    "type": "http.response.start",
                    "status": status_code,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send_with_request_id(
                {"type": "http.response.body", "body": body, "more_body": False}
            )

        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    if int(value) > self.max_body_bytes:
                        await send_error(413)
                        return
                except ValueError:
                    break

        buffered_messages: deque[Message] = deque()
        body_bytes = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                buffered_messages.append(message)
                continue
            body_bytes += len(message.get("body", b""))
            if body_bytes > self.max_body_bytes:
                await send_error(413)
                return
            buffered_messages.append(message)
            if not message.get("more_body", False):
                break

        async def replay_receive() -> Message:
            if buffered_messages:
                return buffered_messages.popleft()
            return await receive()

        try:
            await self.app(scope, replay_receive, send_with_request_id)
        except Exception as error:
            logger.error(
                "Unhandled request failure (%s)",
                type(error).__name__,
                extra={
                    "request_id": request_id,
                    "exception_type": type(error).__name__,
                },
            )
            if not response_started:
                await send_error(500)
