"""
Graph Doctor service — runs the read-only checks in checks.py against Neo4j.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing   import Any

from neo4j import Query, READ_ACCESS

from .checks import BY_ID, CHECKS, ENTITY_LABELS, SEVERITY_ORDER, STRUCTURAL_RELS, Check
from .twins  import FAMILIES, find_twins

log = logging.getLogger("doctor.service")

QUERY_TIMEOUT_S = 30      # per query; a check that needs longer is reported as an error
TWIN_SCAN_CAP   = 50_000  # nodes read per family for the twins check


def _plain(v: Any) -> Any:
    """Neo4j values → JSON-safe (temporal types become ISO strings)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v.iso_format() if hasattr(v, "iso_format") else str(v)


class DoctorService:
    def __init__(self, deps: dict[str, Any]):
        self.driver = deps["graph_db"]

    async def _read(self, cypher: str, **params) -> list[dict]:
        # READ_ACCESS: the server rejects any write, whatever the query says.
        async with self.driver.session(default_access_mode=READ_ACCESS) as s:
            r = await s.run(Query(cypher, timeout=QUERY_TIMEOUT_S), **params)
            return [_plain(rec.data()) async for rec in r]

    # ── Running checks ────────────────────────────────────────────────────────
    def catalogue(self) -> list[dict]:
        return [c.public() for c in CHECKS]

    async def run_check(self, check: Check, limit: int = 25) -> dict:
        out = check.public()
        t0 = time.monotonic()
        try:
            if check.runner:
                found = await getattr(self, check.runner)(limit)
            else:
                params = {"entity": ENTITY_LABELS, "structural": STRUCTURAL_RELS, "limit": limit}
                rows = await self._read(check.rows, **params)
                if check.count:
                    n = (await self._read(check.count, **params))[0]["n"]
                else:
                    n = len(rows)
                found = {"n": n, "rows": rows}
            out.update(found)
            if check.severity == "info":
                out["status"] = "info"
            else:
                out["status"] = "pass" if not out["n"] else "found"
        except Exception as exc:
            log.warning("check %s failed: %s", check.id, exc)
            out.update({"status": "error", "n": None, "rows": [], "error": str(exc)[:400]})
        out["ms"] = round((time.monotonic() - t0) * 1000)
        return out

    async def run(self, only: list[str] | None = None, limit: int = 25) -> dict:
        checks = [BY_ID[i] for i in only if i in BY_ID] if only else CHECKS
        # One at a time on purpose: these are full scans on a database that is
        # also serving the app.
        results = [await self.run_check(c, limit) for c in checks]
        results.sort(key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9),
                                    r["status"] == "pass"))
        summary = {"pass": 0, "found": 0, "error": 0, "info": 0,
                   "found_by_severity": {"high": 0, "medium": 0, "low": 0}}
        for r in results:
            summary[r["status"]] += 1
            if r["status"] == "found":
                summary["found_by_severity"][r["severity"]] += 1
        return {
            "ran_at":  datetime.now(timezone.utc).isoformat(),
            "summary": summary,
            "checks":  results,
            # so the UI can paste a check's Cypher into Neo4j Browser with values filled in
            "params":  {"entity": ENTITY_LABELS, "structural": STRUCTURAL_RELS, "limit": limit},
        }

    # ── Computed checks ───────────────────────────────────────────────────────
    async def _run_twins(self, limit: int) -> dict:
        groups: list[dict] = []
        truncated: list[str] = []
        for family, (labels, kind) in FAMILIES.items():
            # names: what a human called it; values: the exact string investigated
            text = ("coalesce(n.name, n.value, n.id)" if kind == "name" else
                    "coalesce(n.value, n.address, n.handle, n.domain, n.name, n.id)")
            rows = await self._read(
                f"""
                MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) AND n.id IS NOT NULL
                RETURN [l IN labels(n) WHERE l IN $labels][0] AS label, n.id AS id,
                       toString({text}) AS text,
                       coalesce(n.sources, n.source) AS sources
                LIMIT $cap
                """,
                labels=list(labels), cap=TWIN_SCAN_CAP,
            )
            if len(rows) >= TWIN_SCAN_CAP:
                truncated.append(family)
            groups.extend(find_twins(rows, family))
        groups.sort(key=lambda g: (-len(g["members"]), g["family"], g["key"]))
        by_family: dict[str, int] = {}
        by_reason: dict[str, int] = {}
        for g in groups:
            by_family[g["family"]] = by_family.get(g["family"], 0) + 1
            for reason in g["reasons"]:
                by_reason[reason] = by_reason.get(reason, 0) + 1
        return {"n": len(groups), "rows": groups[:limit], "kind": "twins",
                "by_family": by_family, "by_reason": by_reason,
                "truncated_families": truncated}

    async def _run_missing_constraints(self, limit: int) -> dict:
        cons = await self._read(
            "SHOW CONSTRAINTS YIELD labelsOrTypes, properties, type, entityType "
            "RETURN labelsOrTypes, properties, type, entityType")
        unique: set[str] = set()
        for c in cons:
            ctype = str(c.get("type") or "").upper()
            if (str(c.get("entityType") or "").upper() == "NODE"
                    and ("UNIQUE" in ctype or "KEY" in ctype)
                    and (c.get("properties") or []) == ["id"]):
                unique.update(c.get("labelsOrTypes") or [])
        counts = await self._read(
            """
            MATCH (n) WHERE n.id IS NOT NULL
            UNWIND labels(n) AS label
            RETURN label, count(*) AS nodes ORDER BY nodes DESC
            """)
        rows = []
        for c in counts:
            label = c["label"]
            if label in unique:
                continue
            row = {"label": label, "nodes": c["nodes"]}
            # Only offer a statement for labels that are plain identifiers.
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
                row["suggested"] = (f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS "
                                    f"FOR (n:{label}) REQUIRE n.id IS UNIQUE;")
            rows.append(row)
        return {"n": len(rows), "rows": rows[:limit]}
