"""FastAPI routes for the Graph Doctor module (all read-only)."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, HTTPException, Query

from .checks  import BY_ID
from .service import DoctorService

_service: Optional[DoctorService] = None


def build_router(service: DoctorService) -> APIRouter:
    global _service
    _service = service

    router = APIRouter()

    @router.get("/checks")
    async def list_checks():
        """The check catalogue (no database access)."""
        return {"checks": _service.catalogue()}

    @router.get("/run")
    async def run_checks(
        only:  str = Query("", description="Comma-separated check ids; empty = all"),
        limit: int = Query(25, ge=1, le=200, description="Sample rows per check"),
    ):
        """Run the checks one after another and return counts + sample rows."""
        ids = [i.strip() for i in only.split(",") if i.strip()]
        unknown = [i for i in ids if i not in BY_ID]
        if unknown:
            raise HTTPException(404, f"Unknown check: {', '.join(unknown)}")
        return await _service.run(only=ids or None, limit=limit)

    return router
