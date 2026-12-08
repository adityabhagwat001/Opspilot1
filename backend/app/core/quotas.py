"""
OpsPilot Fair Resource Usage & Per-Organization Concurrency Quotas
Prevents one organization from exhausting shared AI/worker capacity.
"""

import os
from collections import defaultdict
from contextlib import asynccontextmanager
from fastapi import HTTPException, status

MAX_AI_CONCURRENCY_PER_WORKSPACE = int(os.getenv("MAX_AI_CONCURRENCY_PER_WORKSPACE", "5"))


class WorkspaceConcurrencyLimiter:
    def __init__(self, max_per_workspace: int = MAX_AI_CONCURRENCY_PER_WORKSPACE):
        self.max_per_workspace = max_per_workspace
        self._active: dict[str, int] = defaultdict(int)

    @asynccontextmanager
    async def acquire(self, workspace_id: str, limit_override: int | None = None):
        limit = limit_override if limit_override is not None else self.max_per_workspace
        if self._active[workspace_id] >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Organization AI concurrency quota reached. Please retry shortly.",
            )
        self._active[workspace_id] += 1
        try:
            yield
        finally:
            self._active[workspace_id] = max(0, self._active[workspace_id] - 1)


ai_workspace_limiter = WorkspaceConcurrencyLimiter()

