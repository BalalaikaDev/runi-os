"""Shell module endpoints return the expected shapes (data-agnostic)."""
import pytest

from conftest import SHELL_API, get_json


# ── News ──────────────────────────────────────────────────────────────────────

def test_news_llm_status(client):
    d = get_json(client, SHELL_API, "/api/news/llm-status")
    assert d["engine"] in {"claude", "claude-code", "ollama"}, d
    assert isinstance(d.get("ollama_ok"), bool)


def test_news_sources(client):
    d = get_json(client, SHELL_API, "/api/news/sources")
    # Response is a list of feeds or an object wrapping one — accept either.
    sources = d if isinstance(d, list) else d.get("sources", [])
    assert len(sources) > 0, "expected at least one RSS source configured"


def test_news_heatmap_shape(client):
    d = get_json(client, SHELL_API, "/api/news/heatmap", params={"window": 12})
    points = d.get("points", [])
    assert isinstance(points, list)
    if points:  # only assert shape when there's data (fresh stack may be empty)
        p = points[0]
        assert {"iso", "article_count"} <= p.keys(), p


def test_news_articles_shape(client):
    d = get_json(client, SHELL_API, "/api/news/articles", params={"window": 12})
    arts = d.get("articles", [])
    assert isinstance(arts, list)
    if arts:
        a = arts[0]
        assert {"id", "title", "url"} <= a.keys(), a.keys()


def test_news_articles_multi_country(client):
    # Map multi-select filters by several ISOs at once (any-of).
    d = get_json(client, SHELL_API, "/api/news/articles",
                 params={"window": 168, "country": "GB,US"})
    for a in d.get("articles", []):
        assert {"GB", "US"} & set(a["countries"]), a["countries"]


# ── Identity Forge ────────────────────────────────────────────────────────────

@pytest.mark.network  # /generate writes a backstory via the LLM (or template fallback)
def test_identity_generate_honors_pinned_details(client):
    r = client.post(SHELL_API + "/api/identity/generate", json={
        "seed": "smoke-1",
        "details": [
            {"field": "name", "value": "Alex Rivera"},
            {"field": "age", "value": "41"},
            {"field": "city", "value": "Lisbon"},
            {"field": "trait", "value": "vegan ex-paramedic"},
        ],
    }, timeout=120.0)
    # No 5xx skip: _backstory swallows LLM failures, so a 500 here is a real crash.
    assert r.status_code == 200, r.text[:200]
    p = r.json()
    # Structured overrides win over the random generator (deterministic — no LLM).
    assert p["full_name"] == "Alex Rivera", p.get("full_name")
    assert p["age"] == 41, p.get("age")
    assert p["city"] == "Lisbon", p.get("city")
    # Realistic handles: 5 distinct, non-empty (they intentionally need NOT contain
    # the clean name). Free-form trait persists as a constraint.
    users = p.get("usernames", [])
    assert len(users) == 5 and len(set(users)) == 5 and all(users), users
    assert "vegan ex-paramedic" in p.get("constraints", []), p.get("constraints")


@pytest.mark.network
def test_identity_generate_non_latin_name(client):
    # A Cyrillic name cleans to "" — emails/handles must not degrade to "@gmail.com" / "80".
    r = client.post(SHELL_API + "/api/identity/generate", json={
        "seed": "smoke-2", "details": [{"field": "name", "value": "Дмитрий Иванов"}],
    }, timeout=120.0)
    assert r.status_code == 200, r.text[:200]
    p = r.json()
    assert p["full_name"] == "Дмитрий Иванов"
    assert all(not u.isdigit() for u in p["usernames"]), p["usernames"]
    assert all(e.split("@")[0] for e in p["email_suggestions"]), p["email_suggestions"]


# ── Graph Doctor (read-only checks) ───────────────────────────────────────────

def test_doctor_catalogue(client):
    d = get_json(client, SHELL_API, "/api/doctor/checks")
    ids = {c["id"] for c in d["checks"]}
    assert {"twins", "edge_no_provenance", "missing_constraints"} <= ids, ids
    assert all(c["severity"] in {"high", "medium", "low", "info"} for c in d["checks"])


def test_doctor_runs_cheap_checks(client):
    # Two small checks: one plain Cypher, one computed. "error" would mean the
    # query itself is broken (a fresh, empty graph must still pass).
    d = get_json(client, SHELL_API, "/api/doctor/run",
                 params={"only": "task_done_legacy,missing_constraints", "limit": 5})
    assert len(d["checks"]) == 2
    for c in d["checks"]:
        assert c["status"] in {"pass", "found"}, c
        assert isinstance(c["n"], int) and len(c["rows"]) <= 5


def test_doctor_identity_plan_is_a_dry_run(client):
    # Read-only: the plan query must run on a real graph, and asking twice
    # must give the same plan (nothing was changed by asking).
    a = get_json(client, SHELL_API, "/api/doctor/identity/plan", params={"limit": 3})
    b = get_json(client, SHELL_API, "/api/doctor/identity/plan", params={"limit": 3})
    assert a["fingerprint"] == b["fingerprint"]
    assert set(a["summary"]) >= {"already_ok", "merge", "rekey", "unresolved"}
    assert len(a["actions"]) <= 3 and "_all" not in a


def test_doctor_identity_apply_needs_confirmation(client):
    # Without the confirm word the endpoint must refuse before touching anything.
    r = client.post(SHELL_API + "/api/doctor/identity/apply",
                    json={"fingerprint": "not-a-plan", "confirm": ""})
    assert r.status_code == 400, r.text[:200]


# ── Markets (hits Yahoo server-side → network-dependent) ──────────────────────

@pytest.mark.network
def test_markets_indicators(client):
    r = client.get(SHELL_API + "/api/markets/indicators", params={"symbol": "AAPL"})
    if r.status_code >= 500:
        pytest.skip(f"markets upstream unavailable ({r.status_code})")
    assert r.status_code == 200, r.text[:200]
    d = r.json()
    assert "ratios" in d, d.keys()
    score = d.get("tech_score")
    assert score is None or 0 <= score <= 100
    if d.get("verdict"):
        assert d["verdict"] in {"BUY", "HOLD", "SELL"}
