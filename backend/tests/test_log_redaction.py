"""Log redaction (TDD §9): defence in depth for secrets that reach a log call anyway."""

import json
import logging

import pytest

from app.core.logging import QUIET_LOGGERS, REDACTED, JsonFormatter, configure_logging

# Fake, credential-*shaped* values, assembled at runtime so the source never
# contains a literal that secret scanners (gitleaks in CI) would flag.
_FILLER = "Fake0123456789abcdefTEST"
OPENAI_KEY = "sk-" + "proj-" + _FILLER
ANTHROPIC_KEY = "sk-" + "ant-api03-" + _FILLER
GOOGLE_KEY = "AI" + "za" + "Sy" + _FILLER + "XYZ"
JWT = ".".join(["ey" + "JhbGciOiJFUzI1NiJ9", "ey" + "JzdWIiOiJ0ZXN0In0", "ZmFrZS1zaWduYXR1cmU"])


def render(message: str, *, ctx: object = None, exc: BaseException | None = None) -> str:
    record = logging.LogRecord("test", logging.INFO, __file__, 1, message, None, None)
    if ctx is not None:
        record.ctx = ctx
    if exc is not None:
        record.exc_info = (type(exc), exc, exc.__traceback__)
    return JsonFormatter().format(record)


@pytest.mark.parametrize("secret", [OPENAI_KEY, ANTHROPIC_KEY, GOOGLE_KEY, JWT])
def test_credential_shaped_values_are_masked_everywhere(secret: str) -> None:
    try:
        raise RuntimeError(f"provider said: bad key {secret}")
    except RuntimeError as exc:
        line = render(
            f"calling with {secret}",
            ctx={"note": f"value {secret}", "nested": {"items": [secret]}},
            exc=exc,
        )
    assert secret not in line
    assert line.count(REDACTED) == 4  # message, note, nested list item, traceback
    json.loads(line)  # still valid JSON


@pytest.mark.parametrize(
    "field", ["api_key", "apiKey", "Authorization", "x-api-key", "access_token", "client_secret"]
)
def test_fields_with_secret_names_are_dropped_whatever_their_value(field: str) -> None:
    line = render("event", ctx={field: "plain-looking-value", "safe": "kept"})
    payload = json.loads(line)
    assert payload[field] == REDACTED
    assert payload["safe"] == "kept"


def test_bearer_headers_are_masked() -> None:
    line = render("header was Bearer abc.def-ghi_123")
    assert "abc.def-ghi_123" not in line


def test_ordinary_text_is_left_alone() -> None:
    ctx = {"provider": "openai", "key_hint": "…a1b2", "output_tokens": 12, "token_count": 3}
    payload = json.loads(render("saved key", ctx=ctx))
    assert {k: payload[k] for k in ctx} == ctx  # usage numbers are not secrets


def test_provider_sdk_loggers_are_quiet() -> None:
    configure_logging("DEBUG")
    for name in QUIET_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
