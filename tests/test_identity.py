"""Identity migration planner — pure-local unit tests (no stack, no network).

Guards the plan that merges / re-keys Domain and IP nodes: what it may touch,
what it must leave alone, and that the shell's copy of the id recipe agrees
with the legacy backend's (backend/app/ids.py).
"""
import hashlib
import importlib.util
import os
import sys

_ROOT = os.path.join(os.path.dirname(__file__), "..")
# identity.py is pure-stdlib; import it directly, without the module package.
sys.path.insert(0, os.path.join(_ROOT, "shell", "backend", "app", "modules", "doctor"))

from identity import entity_id, fingerprint, plan, resolve_value  # noqa: E402


def _legacy_ids():
    spec = importlib.util.spec_from_file_location(
        "legacy_ids", os.path.join(_ROOT, "backend", "app", "ids.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GH = "domain_" + hashlib.sha1(b"github.com").hexdigest()[:12]


def _row(eid, label, nid, texts=(), degree=0, sources=None):
    return {"eid": eid, "labels": [label], "id": nid, "texts": list(texts),
            "degree": degree, "sources": sources}


def test_recipe_is_the_crawlers_hash_and_both_copies_agree():
    legacy = _legacy_ids()
    assert entity_id("Domain", " GitHub.com. ") == GH
    assert entity_id("Subdomain", "github.com") == GH
    assert entity_id("IPAddress", "1.2.3.4") == entity_id("IP", "1.2.3.4")
    assert entity_id("IP", "1.2.3.4") == "ip_" + hashlib.sha1(b"1.2.3.4").hexdigest()[:12]
    for label, value in [("Domain", "GitHub.com."), ("Subdomain", "a.b.example.org"),
                         ("IP", "1.2.3.4"), ("IPAddress", "2001:DB8::1")]:
        assert legacy.entity_id(label, value) == entity_id(label, value)


def test_the_three_github_nodes_become_one():
    # the user's real case: urlscan hash id, orchestrator slug, raw value
    rows = [
        _row("e1", "Domain", GH, ["github.com", None, None], degree=3, sources="urlscan"),
        _row("e2", "Domain", "github-com", [None, "github.com", "github.com"], degree=9,
             sources=["orchestrator"]),
        _row("e3", "Domain", "github.com", [None, None, "github.com"], degree=1),
    ]
    p = plan(rows, "domain")
    assert p["ok"] == 0 and p["unresolved"] == []
    (a,) = p["actions"]
    assert a["kind"] == "merge" and a["target_id"] == GH
    # the node already under the canonical id is kept, even with fewer edges
    assert a["keep"] == "e1" and sorted(a["absorb"]) == ["e2", "e3"]
    assert a["former_ids"] == ["github-com", "github.com"]
    assert a["sources"] == ["urlscan", "orchestrator"]


def test_no_canonical_node_keeps_the_best_connected_one():
    rows = [_row("e1", "Domain", "example.org", [None, None, "example.org"], degree=1),
            _row("e2", "Domain", "example-org", [None, "example.org", None], degree=5)]
    (a,) = plan(rows, "domain")["actions"]
    assert a["keep"] == "e2" and a["keep_id"] == "example-org" and a["absorb"] == ["e1"]


def test_single_node_with_wrong_id_is_rekeyed_and_canonical_one_is_left_alone():
    rows = [_row("e1", "Domain", "example.org", [None, None, "Example.org"]),
            _row("e2", "Domain", GH, ["github.com", None, None])]
    p = plan(rows, "domain")
    assert p["ok"] == 1
    (a,) = p["actions"]
    assert a["kind"] == "rekey" and a["absorb"] == [] and a["value"] == "example.org"
    assert a["target_id"] == entity_id("Domain", "example.org")


def test_ip_and_ipaddress_merge_and_relabel():
    canon = entity_id("IP", "1.2.3.4")
    rows = [_row("e1", "IP", "1.2.3.4", ["1.2.3.4", None, None]),
            _row("e2", "IPAddress", "1-2-3-4", [None, "1.2.3.4", "1.2.3.4"]),
            _row("e3", "IPAddress", canon, ["1.2.3.4", None, None])]
    (a,) = plan(rows, "ip")["actions"]
    assert a["keep"] == "e3" and a["relabel"] is True and a["target_id"] == canon
    # a lone IPAddress node under the right id still needs its label changed
    (b,) = plan([rows[2]], "ip")["actions"]
    assert b["kind"] == "rekey" and b["relabel"] is True


def test_duplicate_nodes_with_one_id_are_merged():
    # "same id twice under one label" from Graph Doctor: only elementId tells them apart
    rows = [_row("e1", "Domain", GH, ["github.com"]), _row("e2", "Domain", GH, ["github.com"])]
    (a,) = plan(rows, "domain")["actions"]
    assert a["kind"] == "merge" and len(a["absorb"]) == 1 and a["former_ids"] == []


def test_nothing_is_guessed():
    rows = [
        # a slug with no value anywhere: could be github.com or github-com.io
        _row("e1", "Domain", "github-com", [None, None, "GitHub"]),
        # a subdomain whose `domain` property holds its parent: two valid values
        _row("e2", "Subdomain", "api.github.com", ["github.com", None, "api.github.com"]),
        # an IP is not a domain
        _row("e3", "Domain", "1.2.3.4", [None, None, "1.2.3.4"]),
    ]
    p = plan(rows, "domain")
    assert p["actions"] == [] and [u["eid"] for u in p["unresolved"]] == ["e3", "e2", "e1"]
    assert resolve_value("ip", ["not an ip", "999.1.1.1"]) is None
    assert resolve_value("domain", ["GitHub.COM.", None, 7]) == "github.com"


def test_valueless_node_under_a_canonical_id_joins_its_value():
    rows = [_row("e1", "Domain", GH, [None, None, "GitHub"]),
            _row("e2", "Domain", "github.com", [None, None, "github.com"], degree=4)]
    (a,) = plan(rows, "domain")["actions"]
    assert a["keep"] == "e1" and a["absorb"] == ["e2"]


def test_plan_is_idempotent_and_fingerprint_is_stable():
    rows = [_row("e1", "Domain", "example.org", [None, None, "example.org"]),
            _row("e2", "Domain", "example-org", [None, "example.org", None])]
    a1 = plan(rows, "domain")["actions"]
    a2 = plan(list(reversed(rows)), "domain")["actions"]
    assert fingerprint(a1) == fingerprint(a2)
    # after applying: one node, canonical id -> nothing left to do
    done = [_row("e2", "Domain", a1[0]["target_id"], ["example.org", "example.org", None])]
    assert plan(done, "domain") == {"actions": [], "unresolved": [], "ok": 1}
    assert fingerprint([]) != fingerprint(a1)
