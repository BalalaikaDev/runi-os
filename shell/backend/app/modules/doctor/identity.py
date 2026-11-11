"""
Identity migration planner — pure stdlib, no Neo4j, unit-tested in
tests/test_identity.py.

The id scheme (decided 2026-11-11, see docs/fable-roam-2-report.md):

    Domain / Subdomain   domain_<sha1(value)[:12]>     value: trimmed, lower, no trailing dot
    IP (was IPAddress)   ip_<sha1(value)[:12]>         value: trimmed, lower

entity_id() here is a copy of backend/app/ids.py (the shell can't import the
legacy backend); the test checks that the two agree.

plan() takes every Domain / Subdomain / IP / IPAddress node and returns what
has to happen so that each value is exactly one node under its canonical id:

    rekey    one node, wrong id (or the IPAddress label): gets the canonical id
    merge    several nodes for one value: the others are folded into one

It never guesses a value: a node whose properties and id hold nothing that
looks like a domain / IP is listed under "unresolved" and left alone. People
and companies are not touched at all; a name is not an identity.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re

_PREFIX = {"Domain": "domain", "Subdomain": "domain", "IP": "ip", "IPAddress": "ip"}

# family -> (labels, property that existing readers match the value on)
ID_FAMILIES: dict[str, tuple[tuple[str, ...], str]] = {
    "domain": (("Domain", "Subdomain"), "domain"),
    "ip":     (("IP", "IPAddress"), "address"),
}

_DOMAIN = re.compile(r"^(?=.{4,253}$)[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)+$")


def canonical_value(label: str, value: str) -> str:
    v = (value or "").strip().lower()
    return v.rstrip(".") if _PREFIX.get(label) == "domain" else v


def entity_id(label: str, value: str) -> str:
    v = canonical_value(label, value)
    return f"{_PREFIX[label]}_{hashlib.sha1(v.encode()).hexdigest()[:12]}"


def _is_ip(v: str) -> bool:
    try:
        ipaddress.ip_address(v)
        return True
    except ValueError:
        return False


def resolve_value(family: str, texts: list) -> str | None:
    """The domain / IP the node's texts agree on (canonical form), else None.

    None when no text is a domain / an IP, and also when two texts are
    *different* valid values (a Subdomain whose `domain` property holds its
    parent, say): then nothing here can tell which one the node is.
    """
    label = "Domain" if family == "domain" else "IP"
    found: set[str] = set()
    for t in texts or []:
        if not isinstance(t, str):
            continue
        v = canonical_value(label, t)
        # an IP is not a domain name, and a slug ("github-com") has no dot
        if _is_ip(v) if family == "ip" else (bool(_DOMAIN.match(v)) and not _is_ip(v)):
            found.add(v)
    return found.pop() if len(found) == 1 else None


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, (list, tuple, set)) else [v]


def plan(rows: list[dict], family: str) -> dict:
    """rows: {eid, labels, id, texts, sources?, degree?} for one family.

    Returns {"actions": [...], "unresolved": [...], "ok": n}. An action:
      {family, kind: rekey|merge, value, target_id, keep (eid), keep_id,
       absorb: [eid], absorb_ids: [id], former_ids: [id], sources: [str],
       relabel: bool}
    """
    label = "Domain" if family == "domain" else "IP"
    groups: dict[str, list[dict]] = {}
    loose: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        eid = row.get("eid")
        if not eid or eid in seen or row.get("id") is None:
            continue
        seen.add(eid)
        node = {"eid": eid, "id": str(row["id"]), "labels": list(row.get("labels") or []),
                "sources": [s for s in _as_list(row.get("sources")) if isinstance(s, str)],
                "degree": int(row.get("degree") or 0)}
        value = resolve_value(family, list(row.get("texts") or []) + [node["id"]])
        if value is None:
            loose.append(node)
        else:
            groups.setdefault(value, []).append(node)

    # A node with no readable value whose id *is* the canonical id of a known
    # value belongs to that value (a hash id is strong evidence).
    by_target = {entity_id(label, v): v for v in groups}
    unresolved = []
    for node in loose:
        v = by_target.get(node["id"])
        if v is not None:
            groups[v].append(node)
        else:
            unresolved.append({"eid": node["eid"], "id": node["id"], "labels": node["labels"]})

    actions, ok = [], 0
    for value, members in groups.items():
        target = entity_id(label, value)
        # keep: the node already under the canonical id, else the best connected
        members.sort(key=lambda m: (m["id"] != target, -m["degree"], m["id"], m["eid"]))
        keep, rest = members[0], members[1:]
        # writers MERGE on (:Domain {id}) / (:IP {id}): the node must carry that label
        merged_labels = {lb for m in members for lb in m["labels"]}
        relabel = label not in merged_labels or "IPAddress" in merged_labels
        if not rest and keep["id"] == target and not relabel:
            ok += 1
            continue
        sources: list[str] = []
        for m in members:
            for s in m["sources"]:
                if s not in sources:
                    sources.append(s)
        former = []
        for m in members:
            if m["id"] != target and m["id"] not in former:
                former.append(m["id"])
        actions.append({
            "family": family, "kind": "merge" if rest else "rekey", "value": value,
            "target_id": target, "keep": keep["eid"], "keep_id": keep["id"],
            "absorb": [m["eid"] for m in rest], "absorb_ids": [m["id"] for m in rest],
            "former_ids": former, "sources": sources, "relabel": relabel,
        })
    actions.sort(key=lambda a: (a["kind"] != "merge", -len(a["absorb"]), a["value"]))
    unresolved.sort(key=lambda u: u["id"])
    return {"actions": actions, "unresolved": unresolved, "ok": ok}


def fingerprint(actions: list[dict]) -> str:
    """Stable hash of a plan: apply only runs the plan that was looked at."""
    canon = sorted(json.dumps(a, sort_keys=True, ensure_ascii=True) for a in actions)
    return hashlib.sha1("\n".join(canon).encode()).hexdigest()[:16]
