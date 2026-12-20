"""Health probes.

They live outside /api/v1 because they are infrastructure contracts (load
balancer and orchestrator probes), not part of the versioned product API, and
they need no authentication.

- /health/live   -> the process is up and serving. Must stay cheap: no database
                    or provider calls (TDD §10). If it fails, the orchestrator
                    restarts the process.
- /health/ready  -> dependencies are reachable. If it fails, traffic is routed
                    away, but the process is NOT restarted. A database outage
                    shouldn't cause restart loops.

Readiness returns a probe body, not the error envelope: "not ready" describes
the service's state, not a failed client request. Failure details are logged
server-side and never returned, because driver errors can contain hostnames
and usernames.
"""

import logging
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from app.infrastructure.persistence.database import ping

router = APIRouter(prefix="/health", tags=["health"])
logger = logging.getLogger(__name__)

READINESS_DB_TIMEOUT_SECONDS = 2.0

CheckStatus = Literal["ok", "unavailable"]


class LiveResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, CheckStatus]


@router.get("/live")
async def live() -> LiveResponse:
    return LiveResponse()


@router.get(
    "/ready",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadyResponse}},
)
async def ready(request: Request, response: Response) -> ReadyResponse:
    database: CheckStatus = "ok"
    try:
        await ping(request.app.state.db_engine, READINESS_DB_TIMEOUT_SECONDS)
    except Exception as exc:
        # The exception type is enough to diagnose; the message may hold connection details.
        logger.warning(
            "readiness_check_failed",
            extra={"ctx": {"check": "database", "error_type": type(exc).__name__}},
        )
        database = "unavailable"

    if database != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadyResponse(status="not_ready", checks={"database": database})
    return ReadyResponse(status="ready", checks={"database": database})
