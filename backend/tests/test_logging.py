import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.core.context import request_id_var
from app.core.logging import JsonFormatter


def _record(msg: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_log_line_is_json_with_request_id_and_ctx() -> None:
    token = request_id_var.set("req-1")
    try:
        line = JsonFormatter().format(_record("hello", ctx={"execution_id": "e-1"}))
    finally:
        request_id_var.reset(token)
    payload = json.loads(line)
    assert payload["event"] == "hello"
    assert payload["request_id"] == "req-1"
    assert payload["execution_id"] == "e-1"


def test_access_log_never_contains_authorization_header(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.request")
    client.get("/health/live", headers={"Authorization": "Bearer super-secret-token"})
    formatter = JsonFormatter()
    lines = [json.loads(formatter.format(r)) for r in caplog.records if r.name == "app.request"]
    assert lines and lines[-1]["event"] == "request_completed"
    assert lines[-1]["status"] == 200
    assert "super-secret-token" not in json.dumps(lines)
