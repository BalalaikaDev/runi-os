"""FastAPI routes for the Reports module."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, HTTPException, Query

from .service import ReportsService

_service: Optional[ReportsService] = None


def build_router(service: ReportsService) -> APIRouter:
    global _service
    _service = service

    router = APIRouter()

    @router.get("/list")
    async def list_reports():
        """Return all saved reports (most recent first)."""
        return {"reports": await _service.list_reports()}

    async def _generate(window: int, save: bool, force: bool) -> dict:
        if force:
            _service._cache.pop(window, None)
        return await _service.generate(window_h=window, save=save)

    @router.post("/generate")
    async def generate_and_save(
        window: int  = Query(24, ge=1, le=168,
                             description="News look-back window in hours"),
        save:   bool = Query(True,
                             description="Persist the generated report to Neo4j"),
        force:  bool = Query(False,
                             description="Bypass the 5-minute generation cache"),
    ):
        """
        Generate an intelligence brief from recent news + active cases and
        (by default) save it. Cached for 5 minutes per window unless force=true.
        """
        return await _generate(window, save, force)

    @router.get("/generate")
    async def generate_preview(
        window: int  = Query(24, ge=1, le=168,
                             description="News look-back window in hours"),
        save:   bool = Query(False,
                             description="Persist the generated report (prefer POST for this)"),
        force:  bool = Query(False,
                             description="Bypass the 5-minute generation cache"),
    ):
        """
        Same as POST, but doesn't save unless save=true is passed, so prefetches,
        refreshes and smoke tests don't pile up ReportDoc nodes.
        """
        return await _generate(window, save, force)

    @router.get("/{report_id}")
    async def get_report(report_id: str):
        """Retrieve a single saved report by id."""
        r = await _service.get_report(report_id)
        if not r:
            raise HTTPException(404, "Report not found")
        return r

    @router.delete("/{report_id}")
    async def delete_report(report_id: str):
        """Delete a saved report."""
        ok = await _service.delete_report(report_id)
        if not ok:
            raise HTTPException(404, "Report not found")
        return {"deleted": report_id}

    return router
