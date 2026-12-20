"""Per-request correlation ID and the outermost safety net for the API.

Implemented as a *pure ASGI* middleware rather than Starlette's
`BaseHTTPMiddleware`. That class buffers the response through a separate task,
which interferes with streaming responses (our SSE endpoint, step 3.6) and with
context variables.

This middleware also catches unhandled exceptions. Starlette's own last-resort
handler runs *outside* user middleware, where the request ID has already been
reset and the response would carry no `X-Request-ID`. Handling it here means
every response, including a 500, is correlated.
"""

import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.context import request_id_var
from app.core.errors import internal_error_response

REQUEST_ID_HEADER = "X-Request-ID"

# A client-supplied ID is reused only if it is short and plain. Anything else is
# replaced, so attacker-controlled text cannot be injected into our logs.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

logger = logging.getLogger("app.request")


def _incoming_request_id(scope: Scope) -> str | None:
    wanted = REQUEST_ID_HEADER.lower().encode("latin-1")
    for name, value in scope.get("headers", []):
        if name == wanted:
            candidate: str = value.decode("latin-1")
            return candidate if _SAFE_REQUEST_ID.fullmatch(candidate) else None
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()  # monotonic: safe for durations
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            # Log the traceback server-side; the client gets a generic body only.
            logger.exception("unhandled_exception")
            if response_started:
                raise  # too late to send a clean 500; let the server close the connection
            status_code = 500
            await internal_error_response(request_id)(scope, receive, send_with_request_id)
        finally:
            # Access log: method, path and status only. Never headers (Authorization)
            # or bodies (prompts, API keys).
            logger.info(
                "request_completed",
                extra={
                    "ctx": {
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    }
                },
            )
            request_id_var.reset(token)
