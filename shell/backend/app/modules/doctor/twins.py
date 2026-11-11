"""
Twin detection — pure stdlib, no Neo4j, unit-tested in tests/test_doctor_twins.py.

A "twin" is one real-world thing stored as two or more graph nodes because the
writers disagree about its id or its label. The id recipes in the legacy backend
at the time of writing:

  graph.py slugify()            "José García" -> jose_garcia     (ASCII fold, "_")
  graph_intel.py _slug()        "José García" -> jos-garc-a      (no fold, "-")
  crawlers/news.py _slug()      "José García" -> jos_garc_a      (no fold, "_")
  spiderfoot_client.py          "github.com"  -> github.com      (lower-cased value)
  graph_intel.py target id      "github.com"  -> github-com      (_slug of any target)
  crawlers/passive_dns.py       "github.com"  -> domain_<sha1>

and the label pairs IP / IPAddress, Wallet / CryptoAddress, Company / Organization,
Domain / Subdomain.

This module only *finds* candidates. It never decides that two nodes are the same
entity: for people in particular an equal name is not an identity match.
"""
from __future__ import annotations

import re
import unicodedata

# family -> (labels that can hold the same thing, how to compare their text)
FAMILIES: dict[str, tuple[tuple[str, ...], str]] = {
    "person":   (("Person",), "name"),
    "company":  (("Company", "Organization"), "name"),
    "domain":   (("Domain", "Subdomain"), "value"),
    "ip":       (("IP", "IPAddress"), "value"),
    "email":    (("Email",), "value"),
    "username": (("Username",), "value"),
    "wallet":   (("Wallet", "CryptoAddress"), "value"),
}

_NON_ALNUM = re.compile(r"[\W_]+", re.UNICODE)


def _alnum(s: str) -> str:
    return _NON_ALNUM.sub("", (s or "").casefold())


def name_key(text: str) -> str:
    """Comparison key for names: accents folded, case and punctuation ignored.

    Falls back to the unfolded letters when the ASCII fold leaves nothing
    (Cyrillic, CJK...), so non-Latin names still get a usable key.
    """
    text = text or ""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return _alnum(folded) or _alnum(text)


def value_key(text: str) -> str:
    """Comparison key for exact values (domains, IPs, emails, handles, wallets)."""
    return (text or "").strip().lower().rstrip(".")


def find_twins(rows: list[dict], family: str) -> list[dict]:
    """Group rows {label, id, text, sources?} that look like the same thing.

    Returns one dict per group with at least two distinct (label, id) members:
      {"family", "key", "reasons": [...], "members": [{label, id, text, sources}]}

    reasons (any combination):
      label      members sit under different labels
      separator  ids differ only in punctuation (jose_garcia / jose-garcia)
      id-scheme  ids differ in more than punctuation (github.com / domain_ab12...)
      spelling   the stored texts differ (accents, case, punctuation): for names
                 this is a *candidate*, not proof
    """
    keyfn = name_key if FAMILIES[family][1] == "name" else value_key
    groups: dict[str, dict[tuple[str, str], dict]] = {}
    for row in rows:
        text = str(row.get("text") or "")
        key = keyfn(text)
        nid = row.get("id")
        if not key or nid is None:
            continue
        member = {
            "label":   row.get("label") or "?",
            "id":      str(nid),
            "text":    text,
            "sources": _as_list(row.get("sources")),
        }
        groups.setdefault(key, {})[(member["label"], member["id"])] = member

    out = []
    for key, members in groups.items():
        if len(members) < 2:
            continue
        ms = sorted(members.values(), key=lambda m: (m["label"], m["id"]))
        labels = {m["label"] for m in ms}
        ids = {m["id"] for m in ms}
        id_shapes = {_alnum(i) for i in ids}
        reasons = []
        if len(labels) > 1:
            reasons.append("label")
        if len(id_shapes) < len(ids):
            reasons.append("separator")
        if len(id_shapes) > 1:
            reasons.append("id-scheme")
        if len({m["text"].strip().casefold() for m in ms}) > 1:
            reasons.append("spelling")
        out.append({"family": family, "key": key, "reasons": reasons, "members": ms})

    out.sort(key=lambda g: (-len(g["members"]), g["key"]))
    return out


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, (list, tuple, set)) else [v]
