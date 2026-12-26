"""HTTP-level protections for the API: response headers and a request size limit (TDD §9).

Pure ASGI, like RequestContextMiddleware, so streaming responses (SSE) aren't buffered.
"""

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response

# The API serves JSON and event streams, never pages. If a browser is ever
# tricked into rendering a response, nothing in it may load, run or be framed.
API_CSP = "default-src 'none'; frame-ancestors 'none'"

_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}

# Swagger UI (development only) is a page that loads its scripts from a CDN.
_DOCS_PATH = "/docs"


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self._hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers.setdefault(name, value)
                if scope["path"] != _DOCS_PATH:
                    headers.setdefault("Content-Security-Policy", API_CSP)
                # Prompts, outputs and key hints are private: no browser or proxy
                # cache may keep them. Routes that set their own value win.
                headers.setdefault("Cache-Control", "no-store")
                if self._hsts:
                    # Production only: on localhost it would force https there too.
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000")
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RequestBodyLimitMiddleware:
    """Refuses oversized bodies before they are held in memory and parsed."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        message = f"The request body may be at most {self._max_bytes} bytes."
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > self._max_bytes:
            await error_response(413, "payload_too_large", message)(scope, receive, send)
            return

        # Content-Length is optional (chunked uploads), so count what arrives too.
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            part = await receive()
            if part["type"] == "http.request":
                received += len(part.get("body", b""))
                if received > self._max_bytes:
                    # FastAPI lets HTTPException through while it reads a body; any
                    # other exception type would become a misleading 400.
                    raise HTTPException(413, message)
            return part

        await self.app(scope, limited_receive, send)
