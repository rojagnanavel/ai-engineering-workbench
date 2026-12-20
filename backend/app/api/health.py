"""Health probes.

They live outside /api/v1 because they are infrastructure contracts (load
balancer and orchestrator probes), not part of the versioned product API, and
they need no authentication.

- /health/live   -> the process is up and serving. Must stay cheap: no database
                    or provider calls (TDD §10).
- /health/ready  -> dependencies are reachable (database: step 1.3).
"""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])


class LiveResponse(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/live")
async def live() -> LiveResponse:
    return LiveResponse()
