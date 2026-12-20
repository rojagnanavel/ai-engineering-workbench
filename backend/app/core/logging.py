"""Structured JSON logging with correlation IDs (TDD §10 observability).

Every log line is one JSON object with a `request_id` when inside a request.
Structured fields are passed explicitly via `extra={"ctx": {...}}`. Nothing is
captured implicitly, so a secret only reaches the logs if someone passes it in
on purpose. Key-based redaction for credential flows arrives with Milestone 4.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.context import current_request_id


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        request_id = current_request_id()
        if request_id:
            payload["request_id"] = request_id
        ctx = getattr(record, "ctx", None)
        if isinstance(ctx, dict):
            payload.update(ctx)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str) -> None:
    """Route app and server logs through one JSON handler on stdout. Idempotent."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # Uvicorn's own access log would duplicate our request_completed line,
    # without the request_id.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
