"""
Graph Doctor service — runs the read-only checks in checks.py against Neo4j.

The one exception to read-only is identity_apply() at the bottom (the id
migration); everything else goes through _read().
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing   import Any

from neo4j import Query, READ_ACCESS

from .checks import BY_ID, CHECKS, ENTITY_LABELS, SEVERITY_ORDER, STRUCTURAL_RELS, Check
from .identity import ID_FAMILIES, fingerprint, plan as plan_identity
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

    # ── Identity migration (the only part of the module that can write) ───────
    async def identity_plan(self, limit: int = 50) -> dict:
        """Read-only: what apply would do. See identity.py for the scheme."""
        actions, unresolved, ok = [], [], 0
        truncated: list[str] = []
        for family, (labels, vprop) in ID_FAMILIES.items():
            rows = await self._read(
                f"""
                MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) AND n.id IS NOT NULL
                RETURN elementId(n) AS eid, labels(n) AS labels, toString(n.id) AS id,
                       [toString(n.{vprop}), toString(n.value), toString(n.name)] AS texts,
                       coalesce(n.sources, n.source) AS sources,
                       COUNT {{ (n)--() }} AS degree
                LIMIT $cap
                """,
                labels=list(labels), cap=TWIN_SCAN_CAP,
            )
            if len(rows) >= TWIN_SCAN_CAP:
                truncated.append(family)
            p = plan_identity(rows, family)
            actions.extend(p["actions"])
            unresolved.extend(p["unresolved"])
            ok += p["ok"]
        kinds = {"merge": 0, "rekey": 0}
        for a in actions:
            kinds[a["kind"]] += 1
        return {
            "fingerprint": fingerprint(actions),
            "summary": {"already_ok": ok, "merge": kinds["merge"], "rekey": kinds["rekey"],
                        "nodes_absorbed": sum(len(a["absorb"]) for a in actions),
                        "unresolved": len(unresolved)},
            "truncated_families": truncated,
            "actions": actions[:limit],
            "unresolved": unresolved[:limit],
            "_all": actions,   # stripped by the route; used by identity_apply
        }

    async def identity_resolve(self, old_id: str) -> dict:
        """Read-only: where did this id go? Answers for current and former ids."""
        rows = await self._read(
            """
            MATCH (n) WHERE n.id = $id OR $id IN coalesce(n.former_ids, [])
            RETURN n.id AS id, labels(n) AS labels, n.id = $id AS current,
                   toString(coalesce(n.domain, n.address, n.value, n.name)) AS value
            ORDER BY current DESC LIMIT 5
            """,
            id=old_id,
        )
        return {"asked": old_id, "found": bool(rows), "nodes": rows}

    async def identity_apply(self, expected_fingerprint: str, max_errors: int = 5) -> dict:
        """Run the plan, one action per transaction. Refuses a plan that changed."""
        p = await self.identity_plan()
        if p["truncated_families"]:
            return {"applied": False, "reason": "scan cap hit; plan is incomplete",
                    "truncated_families": p["truncated_families"]}
        if p["fingerprint"] != expected_fingerprint:
            return {"applied": False, "reason": "plan changed since it was shown",
                    "fingerprint": p["fingerprint"]}
        done = {"merge": 0, "rekey": 0}
        skipped: list[dict] = []
        errors: list[dict] = []
        async with self.driver.session() as s:
            for a in p["_all"]:
                vprop = ID_FAMILIES[a["family"]][1]
                try:
                    r = await s.run(
                        _APPLY_QUERY[(a["family"], bool(a["absorb"]))],
                        keep=a["keep"], keep_id=a["keep_id"], absorb=a["absorb"],
                        target=a["target_id"], former=a["former_ids"], sources=a["sources"],
                        props={vprop: a["value"]},
                    )
                    rec = await r.single()
                    if rec and rec["id"] == a["target_id"]:
                        done[a["kind"]] += 1
                    else:   # the nodes are not as planned any more: nothing was changed
                        skipped.append({"value": a["value"], "target_id": a["target_id"]})
                except Exception as exc:
                    log.warning("identity apply %s failed: %s", a["value"], exc)
                    errors.append({"value": a["value"], "error": str(exc)[:300]})
                    if len(errors) >= max_errors:
                        break
        log.info("identity migration %s: %s, %d skipped, %d errors",
                 expected_fingerprint, done, len(skipped), len(errors))
        return {"applied": True, "fingerprint": expected_fingerprint, "done": done,
                "skipped": skipped, "errors": errors,
                "stopped_early": len(errors) >= max_errors}


# One action = one auto-commit query = one transaction. The first MATCH re-checks
# that the kept node still has the id the plan saw and that every node to absorb
# still exists; if not, no row survives and nothing is written.
# mergeNodes 'discard': the kept node's own values win, the others only fill gaps.
_APPLY = """
MATCH (k) WHERE elementId(k) = $keep AND k.id = $keep_id
OPTIONAL MATCH (d) WHERE elementId(d) IN $absorb
WITH k, [x IN collect(d) WHERE x IS NOT NULL] AS ds
WHERE size(ds) = size($absorb)
CALL {
    WITH k, ds
    UNWIND ds AS d
    MATCH (d)-[r]-(o) WHERE o = k OR o IN ds
    DELETE r
}
CALL apoc.refactor.mergeNodes([k] + ds, {properties: 'discard', mergeRels: true}) YIELD node
__SET__
"""
# A re-key touches one node and needs no APOC.
_REKEY = """
MATCH (node) WHERE elementId(node) = $keep AND node.id = $keep_id AND size($absorb) = 0
__SET__
"""
_SET = """
SET node.id = $target,
    node.former_ids = coalesce(node.former_ids, [])
                      + [x IN $former WHERE NOT x IN coalesce(node.former_ids, [])],
    node.sources = CASE WHEN size($sources) = 0 THEN node.sources ELSE $sources END,
    node.id_migrated_at = datetime()
SET node += $props
__LABELS__
RETURN node.id AS id
"""
_LABELS = {"domain": "SET node:Domain",   # a Subdomain keeps that label too
           "ip":     "SET node:IP REMOVE node:IPAddress"}
# (family, has nodes to absorb) -> query
_APPLY_QUERY = {
    (family, merging): (_APPLY if merging else _REKEY)
                       .replace("__SET__", _SET).replace("__LABELS__", labels)
    for family, labels in _LABELS.items() for merging in (True, False)
}
