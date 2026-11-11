"""
One id recipe for value entities (domains, IPs) — pure stdlib.

    entity_id("Domain", "GitHub.com.")  -> domain_<sha1("github.com")[:12]>
    entity_id("IP", "1.2.3.4")          -> ip_<sha1("1.2.3.4")[:12]>

This is the recipe most crawlers already used (passive_dns, crtsh, urlscan,
asn, greynoise, internetdb, abusedb); the orchestrator, SpiderFoot and a few
others each had their own, which is how one domain became three nodes. The
type prefix also keeps ids unique across labels, which bare-{id} matches
(backup restore, merge) rely on.

Subdomain shares the Domain recipe and IPAddress the IP one, so the same value
gets the same id whichever label a writer picks. The canonical labels are
Domain and IP.

A copy of this recipe lives in shell/backend/app/modules/doctor/identity.py
(the shell can't import the legacy backend); tests/test_identity.py checks
that the two agree.
"""
from __future__ import annotations

import hashlib

_PREFIX = {"Domain": "domain", "Subdomain": "domain", "IP": "ip", "IPAddress": "ip"}

# the property existing readers match on (MATCH (n:IP {address: ...}))
VALUE_PROP = {"Domain": "domain", "Subdomain": "domain", "IP": "address", "IPAddress": "address"}


def canonical_label(label: str) -> str:
    # Subdomain -> Domain too: crt.sh stores subdomains as Domain nodes, and a
    # MERGE on (:Subdomain {id}) would not find them (HAS_SUBDOMAIN says the rest)
    return {"IPAddress": "IP", "Subdomain": "Domain"}.get(label, label)


def canonical_value(label: str, value: str) -> str:
    v = (value or "").strip().lower()
    return v.rstrip(".") if _PREFIX.get(label) == "domain" else v


def has_recipe(label: str) -> bool:
    return label in _PREFIX


def entity_id(label: str, value: str) -> str:
    """Canonical node id for a Domain / Subdomain / IP value."""
    v = canonical_value(label, value)
    return f"{_PREFIX[label]}_{hashlib.sha1(v.encode()).hexdigest()[:12]}"
