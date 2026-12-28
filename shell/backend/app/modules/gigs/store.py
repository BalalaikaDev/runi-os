"""
SQLite storage for the pipeline (stdlib, one file, gitignored).

Kept out of Neo4j on purpose: these are the operator's own clients, and they should not
show up as entities in the investigation graph. The file sits in the mounted source tree,
so it survives container rebuilds.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .scoring import score_lead

STAGES = ["new", "shortlist", "contacted", "talking", "won", "upkeep", "lost", "skipped"]
EDITABLE = {"title", "description", "url", "contact", "notes", "stage", "follow_up",
            "value_eur", "monthly_eur", "draft", "language"}
FIELDS = ["id", "source", "url", "title", "description", "contact", "language", "budget_text",
          "budget_eur", "budget_type", "bids", "score", "reasons", "stage", "value_eur",
          "monthly_eur", "follow_up", "notes", "draft", "posted_at", "created_at",
          "contacted_at", "replied_at"]
STALE_DAYS = 14


def now() -> datetime:
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, path: Optional[str] = None):
        self.path = str(path or os.getenv("GIGS_DB") or Path(__file__).parent / "pipeline.db")
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS leads (
                id TEXT PRIMARY KEY, source TEXT, url TEXT, title TEXT, description TEXT,
                contact TEXT, language TEXT, budget_text TEXT, budget_eur REAL, budget_type TEXT,
                bids INTEGER, score INTEGER, reasons TEXT, stage TEXT, value_eur REAL,
                monthly_eur REAL, follow_up TEXT, notes TEXT, draft TEXT, posted_at TEXT,
                created_at TEXT, contacted_at TEXT, replied_at TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _out(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["reasons"] = json.loads(d["reasons"] or "[]")
        return d

    @staticmethod
    def lead_id(url: str) -> str:
        return hashlib.sha256(url.encode()).hexdigest()[:12] if url else uuid.uuid4().hex[:12]

    # ── meta ────────────────────────────────────────────────────────────────
    def get_meta(self, key: str) -> str:
        with self._db() as db:
            row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row["v"] if row else ""

    def set_meta(self, key: str, value: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    # ── leads ───────────────────────────────────────────────────────────────
    def get(self, lead_id: str) -> Optional[Dict[str, Any]]:
        with self._db() as db:
            row = db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
        return self._out(row) if row else None

    def list(self, stage: str = "", min_score: int = 0) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM leads WHERE score >= ?", [min_score]
        if stage:
            sql += " AND stage = ?"
            args.append(stage)
        with self._db() as db:
            rows = db.execute(sql + " ORDER BY score DESC, posted_at DESC", args).fetchall()
        return [self._out(r) for r in rows]

    def add(self, lead: Dict[str, Any]) -> bool:
        """Insert, or update bids and score of a known lead. True if it was new."""
        lid = self.lead_id(lead.get("url") or "")
        lead["id"] = lid
        known = self.get(lid)
        score, reasons = score_lead({**(known or {}), **lead})
        with self._db() as db:
            if known:
                db.execute("UPDATE leads SET bids=?, score=?, reasons=? WHERE id=?",
                           (lead.get("bids", known["bids"]), score, json.dumps(reasons), lid))
                return False
            row = {k: lead.get(k) for k in FIELDS}
            row.update(score=score, reasons=json.dumps(reasons), stage=lead.get("stage") or "new",
                       created_at=now().isoformat())
            db.execute(f"INSERT INTO leads ({','.join(FIELDS)}) VALUES ({','.join('?' * len(FIELDS))})",
                       [row[k] for k in FIELDS])
        return True

    def update(self, lead_id: str, changes: Dict[str, Any], follow_up_days: int) -> Optional[Dict[str, Any]]:
        lead = self.get(lead_id)
        if not lead:
            return None
        changes = {k: v for k, v in changes.items() if k in EDITABLE}
        stage = changes.get("stage")
        if stage and stage != lead["stage"]:
            if stage == "contacted":
                changes["contacted_at"] = lead["contacted_at"] or now().isoformat()
                if not changes.get("follow_up"):
                    changes["follow_up"] = (now() + timedelta(days=follow_up_days)).date().isoformat()
            if stage in ("talking", "won", "upkeep"):
                changes["contacted_at"] = lead["contacted_at"] or now().isoformat()
                changes["replied_at"] = lead["replied_at"] or now().isoformat()
            if stage in ("won", "upkeep", "lost", "skipped") and "follow_up" not in changes:
                changes["follow_up"] = None
        if {"title", "description", "language"} & changes.keys():
            score, reasons = score_lead({**lead, **changes})
            changes.update(score=score, reasons=json.dumps(reasons))
        if changes:
            with self._db() as db:
                db.execute(f"UPDATE leads SET {','.join(f'{k}=?' for k in changes)} WHERE id=?",
                           [*changes.values(), lead_id])
        return self.get(lead_id)

    def delete(self, lead_id: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM leads WHERE id=?", (lead_id,)).rowcount > 0

    def purge_stale(self) -> int:
        """Drop fetched leads nobody touched. Pasted leads are never purged."""
        cutoff = (now() - timedelta(days=STALE_DAYS)).isoformat()
        with self._db() as db:
            return db.execute(
                "DELETE FROM leads WHERE stage='new' AND source IN ('freelancer','arbeitnow') "
                "AND notes IS NULL AND draft IS NULL AND created_at < ?", (cutoff,)).rowcount

    def stats(self) -> Dict[str, Any]:
        today = now().date().isoformat()
        with self._db() as db:
            stages = {r["stage"]: r["n"] for r in
                      db.execute("SELECT stage, COUNT(*) n FROM leads GROUP BY stage")}
            mrr = db.execute("SELECT COALESCE(SUM(monthly_eur),0) v FROM leads WHERE stage='upkeep'").fetchone()["v"]
            won = db.execute("SELECT COALESCE(SUM(value_eur),0) v FROM leads WHERE stage IN ('won','upkeep')").fetchone()["v"]
            due = [dict(r) for r in db.execute(
                "SELECT id, title, follow_up FROM leads WHERE follow_up IS NOT NULL AND follow_up <> '' "
                "AND follow_up <= ? ORDER BY follow_up", (today,))]
            by_source = [dict(r) for r in db.execute(
                "SELECT source, COUNT(contacted_at) contacted, COUNT(replied_at) replied "
                "FROM leads WHERE contacted_at IS NOT NULL GROUP BY source ORDER BY contacted DESC")]
        return {"stages": {s: stages.get(s, 0) for s in STAGES}, "monthly_eur": mrr,
                "one_time_eur": won, "due": due, "by_source": by_source}
