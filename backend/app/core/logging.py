"""Structured JSON logging with correlation IDs (TDD §10 observability).

Every log line is one JSON object with a `request_id` when inside a request.
Structured fields are passed explicitly via `extra={"ctx": {...}}`. Nothing is
captured implicitly, so a secret only reaches the logs if someone passes it in.

Redaction (TDD §9) is defence in depth for when that happens anyway:
- ctx fields whose *names* look secret (api_key, authorization, token, ...)
  are replaced whatever their value;
- values that *look* like credentials (provider key prefixes, bearer tokens,
  JWTs) are masked in the message, every ctx string and tracebacks;
- provider SDK and HTTP-client loggers are held at WARNING, since their debug
  output includes request headers.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.context import current_request_id

REDACTED = "[redacted]"

# "token" only at the end of a name: access_token and x-auth-token are secrets,
# output_tokens and token_count (usage numbers) are not.
_SECRET_FIELD = re.compile(
    r"(api[_-]?key|authorization|secret|password|passwd|credential|cookie|"
    r"master[_-]?key|private[_-]?key|token$)",
    re.IGNORECASE,
)
_SECRET_VALUES = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),  # OpenAI and Anthropic (sk-ant-...)
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),  # Google API keys
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]+=*"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]+"),  # JWT
]
# Loggers that can print request headers (and so API keys) at DEBUG/INFO.
QUIET_LOGGERS = ("openai", "anthropic", "google_genai", "httpx", "httpx2", "httpcore")


def scrub(text: str) -> str:
    for pattern in _SECRET_VALUES:
        text = pattern.sub(REDACTED, text)
    return text


def _redact(value: Any, key: str = "") -> Any:
    if key and _SECRET_FIELD.search(key):
        return REDACTED
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": scrub(record.getMessage()),
        }
        request_id = current_request_id()
        if request_id:
            payload["request_id"] = request_id
        ctx = getattr(record, "ctx", None)
        if isinstance(ctx, dict):
            payload.update(_redact(ctx))
        if record.exc_info:
            payload["exc_info"] = scrub(self.formatException(record.exc_info))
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
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
