"""Request-scoped context shared by logging, errors and middleware.

Kept in its own module with no app imports, so anything can depend on it
without creating import cycles.
"""

from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def current_request_id() -> str | None:
    return request_id_var.get()
