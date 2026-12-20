"""The worker as a real OS process: the shutdown contract Docker relies on.

These tests start `python -m app.worker`, send real signals and check the exit
code and logs. Unit tests of the loop can't catch a missing signal handler or an
entrypoint that hangs on SIGTERM; only a real process can.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import UNREACHABLE_DATABASE_URL

BACKEND_DIR = Path(__file__).resolve().parents[1]


def start_worker(**env_overrides: str) -> subprocess.Popen[str]:
    env = {
        "PATH": os.environ["PATH"],
        "ENV_FILE": "",  # ignore the developer's .env: this test defines everything
        "APP_ENV": "test",
        # Unreachable DB: the worker must still run (backing off) and stop cleanly.
        "DATABASE_URL": UNREACHABLE_DATABASE_URL,
        "WORKER_POLL_INTERVAL_SECONDS": "0.2",
        **env_overrides,
    }
    return subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def wait_for_event(
    process: subprocess.Popen[str], event: str, timeout: float = 10.0
) -> list[dict[str, object]]:
    assert process.stdout is not None
    seen: list[dict[str, object]] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if not line:
            break
        if line.startswith("{"):
            record = json.loads(line)
            seen.append(record)
            if record["event"] == event:
                return seen
    process.kill()
    pytest.fail(f"worker never logged {event!r}; saw {[r['event'] for r in seen]}")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_worker_cleanly(sig: signal.Signals) -> None:
    process = start_worker()
    wait_for_event(process, "worker_started")
    process.send_signal(sig)
    events = wait_for_event(process, "worker_stopped", timeout=5.0)
    assert process.wait(timeout=5.0) == 0
    assert any(
        e["event"] == "worker_shutdown_requested" and e["signal"] == sig.name for e in events
    )


def test_worker_backs_off_while_database_is_unreachable() -> None:
    process = start_worker()
    try:
        events = wait_for_event(process, "worker_poll_failed")
        failure = events[-1]
        assert failure["error_type"] == "ConnectionRefusedError"
        assert "127.0.0.1" not in json.dumps(failure)  # no connection details in logs
    finally:
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=5.0)


def test_worker_refuses_to_start_without_configuration() -> None:
    process = subprocess.run(
        [sys.executable, "-m", "app.worker"],
        cwd=BACKEND_DIR,
        env={"PATH": os.environ["PATH"], "ENV_FILE": ""},  # no APP_ENV, no DATABASE_URL
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode != 0
