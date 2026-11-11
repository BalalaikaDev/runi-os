"""FastAPI routes for the Graph Doctor module (read-only except POST /identity/apply)."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .checks  import BY_ID
from .service import DoctorService

_service: Optional[DoctorService] = None


class IdentityApply(BaseModel):
    fingerprint: str = Field(..., max_length=40, description="From GET /identity/plan")
    confirm:     str = Field("", description="Must be 'MIGRATE'")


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

    @router.get("/identity/plan")
    async def identity_plan(
        limit: int = Query(50, ge=1, le=5000, description="Actions listed in the response"),
    ):
        """Dry run of the Domain / IP id migration (read-only)."""
        p = await _service.identity_plan(limit=limit)
        p.pop("_all", None)
        return p

    @router.get("/identity/resolve")
    async def identity_resolve(
        id: str = Query(..., min_length=1, max_length=300, description="A current or former node id"),
    ):
        """Where an id lives now: the node that has it, or that absorbed it (read-only)."""
        return await _service.identity_resolve(id)

    @router.post("/identity/apply")
    async def identity_apply(req: IdentityApply):
        """Run the migration. WRITES: merges and re-keys nodes. Back up first."""
        if req.confirm != "MIGRATE":
            raise HTTPException(400, "Set confirm to 'MIGRATE' (and take a backup first)")
        out = await _service.identity_apply(req.fingerprint)
        if not out["applied"]:
            raise HTTPException(409, out)
        return out

    return router
