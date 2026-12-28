"""
Client Pipeline: find leads, rank them, draft messages, track follow-ups and upkeep income.

Nothing here contacts a client. Drafts are copied and sent by hand, which the freelance
platforms require and which keeps the operator in charge of every message.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .drafts import write_draft
from .scoring import detect_language
from .sources import fetch_all
from .store import STAGES, Store, now

log = logging.getLogger("gigs")

REFRESH_EVERY = timedelta(hours=3)
Stage = Literal["new", "shortlist", "contacted", "talking", "won", "upkeep", "lost", "skipped"]
Language = Literal["en", "de", "fi"]


def load_profile() -> dict:
    return json.loads((Path(__file__).parent / "profile.json").read_text(encoding="utf-8"))


def _check_url(v: Optional[str]) -> Optional[str]:
    if v and not v.startswith(("https://", "http://")):
        raise ValueError("url must start with http:// or https://")
    return v


class LeadIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field("", max_length=20000)
    url: str = Field("", max_length=1000)
    source: str = Field("manual", max_length=40)
    contact: str = Field("", max_length=200)
    language: Optional[Language] = None
    budget_eur: Optional[float] = Field(None, ge=0)
    budget_type: Literal["fixed", "hourly"] = "fixed"
    bids: Optional[int] = Field(None, ge=0)

    _url = field_validator("url")(_check_url)


class LeadPatch(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=300)
    description: Optional[str] = Field(None, max_length=20000)
    url: Optional[str] = Field(None, max_length=1000)
    contact: Optional[str] = Field(None, max_length=200)
    notes: Optional[str] = Field(None, max_length=10000)
    draft: Optional[str] = Field(None, max_length=10000)
    stage: Optional[Stage] = None
    language: Optional[Language] = None
    follow_up: Optional[date] = None
    value_eur: Optional[float] = Field(None, ge=0)
    monthly_eur: Optional[float] = Field(None, ge=0)

    _url = field_validator("url")(_check_url)


class DraftIn(BaseModel):
    kind: Literal["proposal", "reply", "followup", "upkeep"] = "proposal"
    language: Optional[Language] = None


def build_router(deps: dict) -> APIRouter:
    http, settings = deps["http"], deps["settings"]
    store = Store()
    router = APIRouter()
    lock = asyncio.Lock()
    background: set = set()

    async def do_refresh() -> dict:
        async with lock:
            leads, errors = await fetch_all(http)
            added = sum(store.add(lead) for lead in leads)
            purged = store.purge_stale()
            store.set_meta("last_refresh", now().isoformat())
        return {"added": added, "seen": len(leads), "purged": purged, "errors": errors}

    def refresh_if_stale() -> None:
        last = store.get_meta("last_refresh")
        if lock.locked() or (last and now() - datetime.fromisoformat(last) < REFRESH_EVERY):
            return
        task = asyncio.create_task(do_refresh())
        background.add(task)                       # keep a reference until it finishes
        task.add_done_callback(background.discard)

    def must_get(lead_id: str) -> dict:
        lead = store.get(lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        return lead

    @router.get("/leads")
    async def list_leads(stage: Optional[Stage] = None, min_score: int = 0):
        refresh_if_stale()
        return {"leads": store.list(stage or "", min_score), "stages": STAGES,
                "refreshing": lock.locked(), "last_refresh": store.get_meta("last_refresh")}

    @router.post("/leads", status_code=201)
    async def add_lead(body: LeadIn):
        lead = body.model_dump()
        lead["language"] = body.language or detect_language(f"{body.title}\n{body.description}")
        lead["budget_text"] = (f"{body.budget_eur:,.0f} EUR{'/h' if body.budget_type == 'hourly' else ''}"
                               if body.budget_eur else "")
        lead["stage"] = "shortlist"                # pasting it means it was already picked by hand
        created = store.add(lead)
        return {"created": created, "lead": store.get(lead["id"])}

    @router.get("/leads/{lead_id}")
    async def get_lead(lead_id: str):
        return must_get(lead_id)

    @router.patch("/leads/{lead_id}")
    async def patch_lead(lead_id: str, body: LeadPatch):
        must_get(lead_id)
        changes = body.model_dump(exclude_unset=True)
        for required in ("title", "stage"):
            if required in changes and changes[required] is None:
                raise HTTPException(422, f"{required} cannot be empty")
        if changes.get("follow_up"):
            changes["follow_up"] = changes["follow_up"].isoformat()
        return store.update(lead_id, changes, load_profile().get("follow_up_days", 5))

    @router.delete("/leads/{lead_id}")
    async def delete_lead(lead_id: str):
        if not store.delete(lead_id):
            raise HTTPException(404, "Lead not found")
        return {"deleted": lead_id}

    @router.post("/leads/{lead_id}/draft")
    async def draft(lead_id: str, body: DraftIn):
        lead = must_get(lead_id)
        language = body.language or lead["language"] or "en"
        try:
            text, engine = await write_draft(http, settings, lead, load_profile(), body.kind, language)
        except Exception as exc:
            log.warning("gigs: draft failed: %s", exc)
            raise HTTPException(502, "No drafting engine answered. Check Agent settings or Ollama.") from exc
        store.update(lead_id, {"draft": text}, 0)
        return {"draft": text, "engine": engine}

    @router.post("/refresh")
    async def refresh():
        return await do_refresh()

    @router.get("/stats")
    async def stats():
        return {**store.stats(), "goal_eur": load_profile().get("monthly_goal_eur", 0)}

    return router
