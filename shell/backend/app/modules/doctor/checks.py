"""
Graph Doctor check catalogue.

Every check is read-only. A Cypher check has `rows` (what to show, takes $limit)
and usually `count` (how many, returns `n`); a check with `runner` is computed
in service.py instead. Queries get $entity, $structural and $limit.

severity: high   = facts can be wrong or lost (identity, provenance)
          medium = the graph disagrees with what the code assumes
          low    = leftovers
          info   = never fails, just shows a number worth knowing
"""
from __future__ import annotations

from dataclasses import dataclass

# Labels that hold investigated things (not CRM, news, audit or report nodes).
ENTITY_LABELS = [
    "Person", "Company", "Organization", "Location", "Email", "Phone", "Username",
    "Account", "IP", "IPAddress", "Domain", "Subdomain", "Nameserver", "Breach",
    "Leak", "Wallet", "CryptoAddress", "Sanction", "CourtCase", "ThreatPulse",
    "Subreddit", "Attribute",
]

# Edge types between entities that are bookkeeping, not findings.
STRUCTURAL_RELS = ["POSSIBLE_DUPLICATE", "CONFIRMED_DISTINCT", "SAME_AS"]

_ENTITY_EDGE = """
MATCH (a)-[r]->(b)
WHERE any(l IN labels(a) WHERE l IN $entity)
  AND any(l IN labels(b) WHERE l IN $entity)
  AND NOT type(r) IN $structural
"""
_ENTITY_NODE = "MATCH (n) WHERE any(l IN labels(n) WHERE l IN $entity)"
_EXAMPLE = "toString(coalesce(a.name, a.id)) + ' → ' + toString(coalesce(b.name, b.id))"


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    severity: str
    why: str
    fix: str = ""
    rows: str = ""
    count: str = ""
    runner: str = ""

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "severity": self.severity,
                "why": self.why, "fix": self.fix,
                "cypher": self.rows.strip() or None, "computed": bool(self.runner)}


CHECKS: list[Check] = [
    # ── identity ─────────────────────────────────────────────────────────────
    Check(
        id="twins", severity="high", runner="_run_twins",
        title="One thing stored as several nodes",
        why="Writers build ids differently (graph.py folds accents and joins with '_', "
            "graph_intel.py joins with '-', SpiderFoot keeps the raw value, passive DNS "
            "hashes it) and use different labels for the same kind of thing (IP / IPAddress, "
            "Wallet / CryptoAddress, Company / Organization). Each twin holds part of the "
            "findings, so a subgraph or a brief built from one of them is incomplete.",
        fix="Candidates only: an equal name is not an identity match for people. Review, "
            "then merge (dedup now writes an entity.merge audit event) or link with SAME_AS.",
    ),
    Check(
        id="duplicate_ids", severity="high",
        title="Same id twice under one label",
        why="MERGE on a label without a uniqueness constraint can create two nodes with one "
            "id when two writers run at once. Later MATCH-by-id then hits both.",
        fix="Merge the copies, then add the constraint (see 'Labels without a unique id').",
        rows="""
MATCH (n) WHERE n.id IS NOT NULL
UNWIND labels(n) AS label
WITH label, n.id AS id, count(*) AS copies WHERE copies > 1
RETURN label, id, copies ORDER BY copies DESC LIMIT $limit
""",
        count="""
MATCH (n) WHERE n.id IS NOT NULL
UNWIND labels(n) AS label
WITH label, n.id AS id, count(*) AS copies WHERE copies > 1
RETURN count(*) AS n
""",
    ),
    Check(
        id="missing_constraints", severity="medium", runner="_run_missing_constraints",
        title="Labels without a unique id",
        why="neo4j/init.cypher declares uniqueness for the original labels only. Labels "
            "added later (orchestrator, shell modules) are MERGEd by id with no constraint "
            "and no index: slower lookups and room for duplicate ids.",
        fix="Add the suggested CREATE CONSTRAINT lines to neo4j/init.cypher (they fail while "
            "duplicate ids exist, so clear those first).",
    ),
    Check(
        id="investigation_targets", severity="medium",
        title="Investigation runs with no target or several",
        why="An Investigation node should point at exactly one target. Until 2026-11-11 "
            "persist_investigation matched the target by id without a label, so a run "
            "could attach to every node that shares the id (a Person and a Company with "
            "the same name).",
        fix="Fixed for new runs in graph_intel.py; old extra INVESTIGATED edges can be "
            "removed by hand after a look.",
        rows="""
MATCH (i:Investigation)
OPTIONAL MATCH (i)-[:INVESTIGATED]->(t)
WITH i, count(t) AS targets, collect(labels(t)[0] + ':' + toString(t.id))[..4] AS points_at
WHERE targets <> 1
RETURN i.id AS investigation, i.target AS target, targets, points_at
ORDER BY targets DESC LIMIT $limit
""",
        count="""
MATCH (i:Investigation)
OPTIONAL MATCH (i)-[:INVESTIGATED]->(t)
WITH i, count(t) AS targets WHERE targets <> 1
RETURN count(*) AS n
""",
    ),
    # ── provenance ───────────────────────────────────────────────────────────
    Check(
        id="edge_no_provenance", severity="high",
        title="Findings with no source",
        why="The README's promise is that every relationship can be traced to the tool "
            "that produced it. These entity-to-entity edges carry none of source, sources, "
            "via or vias.",
        fix="Find the writer of each relationship type (grep the type in backend/app) and "
            "set r.source there.",
        rows=_ENTITY_EDGE + """
  AND r.source IS NULL AND r.sources IS NULL AND r.via IS NULL AND r.vias IS NULL
RETURN type(r) AS relationship, count(*) AS edges, collect(""" + _EXAMPLE + """)[..3] AS examples
ORDER BY edges DESC LIMIT $limit
""",
        count=_ENTITY_EDGE + """
  AND r.source IS NULL AND r.sources IS NULL AND r.via IS NULL AND r.vias IS NULL
RETURN count(r) AS n
""",
    ),
    Check(
        id="node_no_source", severity="medium",
        title="Entities with no source",
        why="Nodes that say neither `source` nor `sources`: nothing records which tool "
            "first reported them.",
        fix="Usually a writer that MERGEs the node inline instead of going through "
            "graph.py / graph_intel._merge_node.",
        rows=_ENTITY_NODE + """
  AND n.source IS NULL AND n.sources IS NULL
RETURN [l IN labels(n) WHERE l IN $entity][0] AS label, count(*) AS nodes,
       collect(toString(coalesce(n.name, n.id)))[..3] AS examples
ORDER BY nodes DESC LIMIT $limit
""",
        count=_ENTITY_NODE + """
  AND n.source IS NULL AND n.sources IS NULL
RETURN count(n) AS n
""",
    ),
    Check(
        id="confidence_range", severity="medium",
        title="Confidence outside 0..1",
        why="Edge confidence is compared and maxed as a 0..1 float (graph_intel._merge_rel, "
            "dedup). A string, a percentage or a negative value sorts wrongly without an error.",
        rows="""
MATCH (a)-[r]->(b)
WHERE r.confidence IS NOT NULL
  AND (toFloatOrNull(r.confidence) IS NULL
       OR toFloatOrNull(r.confidence) < 0 OR toFloatOrNull(r.confidence) > 1)
RETURN type(r) AS relationship, toString(r.confidence) AS confidence,
       coalesce(r.via, r.source) AS tool, """ + _EXAMPLE + """ AS edge
LIMIT $limit
""",
        count="""
MATCH ()-[r]->()
WHERE r.confidence IS NOT NULL
  AND (toFloatOrNull(r.confidence) IS NULL
       OR toFloatOrNull(r.confidence) < 0 OR toFloatOrNull(r.confidence) > 1)
RETURN count(r) AS n
""",
    ),
    Check(
        id="vias_parallel", severity="medium",
        title="Edge tool list and confidence list out of step",
        why="r.vias and r.via_confs are parallel lists (one confidence per tool). If their "
            "lengths differ, r.via / r.confidence may name the wrong tool.",
        rows="""
MATCH (a)-[r]->(b)
WHERE r.vias IS NOT NULL AND size(r.vias) <> size(coalesce(r.via_confs, []))
RETURN type(r) AS relationship, r.vias AS vias, r.via_confs AS via_confs, """ + _EXAMPLE + """ AS edge
LIMIT $limit
""",
        count="""
MATCH ()-[r]->()
WHERE r.vias IS NOT NULL AND size(r.vias) <> size(coalesce(r.via_confs, []))
RETURN count(r) AS n
""",
    ),
    Check(
        id="edge_no_time", severity="low",
        title="Findings with a source but no date",
        why="Crawler edges stamp first_seen, orchestrator edges stamp found_at. These have "
            "a tool but neither date, so 'when did we learn this' can't be answered.",
        rows=_ENTITY_EDGE + """
  AND (r.source IS NOT NULL OR r.via IS NOT NULL)
  AND r.first_seen IS NULL AND r.found_at IS NULL
RETURN type(r) AS relationship, coalesce(r.via, r.source) AS tool, count(*) AS edges
ORDER BY edges DESC LIMIT $limit
""",
        count=_ENTITY_EDGE + """
  AND (r.source IS NOT NULL OR r.via IS NOT NULL)
  AND r.first_seen IS NULL AND r.found_at IS NULL
RETURN count(r) AS n
""",
    ),
    Check(
        id="report_no_provenance", severity="low",
        title="Saved reports without their input",
        why="ReportDoc nodes saved before 2026-11-08 don't store the prompt the model saw "
            "(input_prompt / input_sha1), so the brief can't be checked against its data.",
        fix="Nothing to repair; regenerate if the report still matters.",
        rows="""
MATCH (d:ReportDoc) WHERE d.input_sha1 IS NULL
RETURN d.id AS report, d.title AS title, toString(d.generated_at) AS generated_at
ORDER BY generated_at DESC LIMIT $limit
""",
        count="MATCH (d:ReportDoc) WHERE d.input_sha1 IS NULL RETURN count(d) AS n",
    ),
    # ── leftovers ────────────────────────────────────────────────────────────
    Check(
        id="orphan_entities", severity="low",
        title="Entities connected to nothing",
        why="An entity with no relationships can't be reached from any investigation or "
            "case. Often the losing half of an id change or a failed write.",
        rows=_ENTITY_NODE + """
  AND NOT (n)--()
RETURN [l IN labels(n) WHERE l IN $entity][0] AS label, count(*) AS nodes,
       collect(toString(coalesce(n.name, n.id)))[..3] AS examples
ORDER BY nodes DESC LIMIT $limit
""",
        count=_ENTITY_NODE + " AND NOT (n)--() RETURN count(n) AS n",
    ),
    Check(
        id="task_done_legacy", severity="low",
        title="Tasks using `done` instead of `completed`",
        why="crm.py writes Task.completed; some readers used Task.done until 2026-11-08. "
            "Tasks that only have `done` came from somewhere else.",
        fix="SET t.completed = t.done REMOVE t.done, once you know who wrote them.",
        rows="""
MATCH (t:Task) WHERE t.done IS NOT NULL AND t.completed IS NULL
RETURN t.id AS task, t.text AS text, t.done AS done, t.case_id AS case_id LIMIT $limit
""",
        count="MATCH (t:Task) WHERE t.done IS NOT NULL AND t.completed IS NULL RETURN count(t) AS n",
    ),
    Check(
        id="person_role_stale", severity="low",
        title="Person nodes with a leftover `role`",
        why="A Companies House role belongs to the OFFICER edge (a person can hold different "
            "roles at different companies). Since 2026-11-08 it's written there; these "
            "nodes still carry whichever role was processed last.",
        fix="MATCH (p:Person) REMOVE p.role, after checking nothing of yours reads it.",
        rows="""
MATCH (p:Person) WHERE p.role IS NOT NULL
RETURN p.id AS person, p.name AS name, toString(p.role) AS role LIMIT $limit
""",
        count="MATCH (p:Person) WHERE p.role IS NOT NULL RETURN count(p) AS n",
    ),
    # ── numbers worth knowing ────────────────────────────────────────────────
    Check(
        id="dedup_backlog", severity="info",
        title="Possible duplicates waiting for a decision",
        why="POSSIBLE_DUPLICATE edges written by the dedup scanner and not yet merged or "
            "marked distinct.",
        rows="""
MATCH (a)-[r:POSSIBLE_DUPLICATE]-(b) WHERE elementId(a) < elementId(b)
RETURN toString(coalesce(a.name, a.id)) AS a, toString(coalesce(b.name, b.id)) AS b,
       r.confidence AS confidence
ORDER BY confidence DESC LIMIT $limit
""",
        count="""
MATCH (a)-[r:POSSIBLE_DUPLICATE]-(b) WHERE elementId(a) < elementId(b)
RETURN count(r) AS n
""",
    ),
    Check(
        id="provenance_vocabulary", severity="info",
        title="Provenance property names in use",
        why="Two vocabularies live side by side: crawlers write source / first_seen, the "
            "orchestrator writes via / confidence / found_at. A reader that knows only one "
            "sees half the graph as unsourced.",
        rows="""
MATCH ()-[r]->()
UNWIND [k IN keys(r) WHERE k IN ['source', 'sources', 'module', 'via', 'vias', 'confidence',
                                 'first_seen', 'found_at', 'last_seen', 'investigations']] AS property
RETURN property, count(*) AS edges ORDER BY edges DESC LIMIT $limit
""",
    ),
    Check(
        id="audit_two_logs", severity="info",
        title="Two audit logs",
        why="The legacy backend writes AuditEvent {ts, target_id}; the shell writes "
            "AuditLog {timestamp, subject}. The legacy timeline only reads the first, so "
            "shell actions (reports, personas) don't appear in it.",
        rows="""
MATCH (n) WHERE n:AuditEvent OR n:AuditLog
RETURN [l IN labels(n) WHERE l IN ['AuditEvent', 'AuditLog']][0] AS label,
       count(*) AS events, toString(max(coalesce(n.ts, n.timestamp))) AS latest
LIMIT $limit
""",
    ),
]

BY_ID = {c.id: c for c in CHECKS}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
