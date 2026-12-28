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


# ── Client Pipeline (module id "gigs") ────────────────────────────────────────

GIGS = SHELL_API + "/api/gigs"


@pytest.fixture
def lead(client):
    """A pasted lead that is removed again, so the operator's pipeline stays clean."""
    r = client.post(GIGS + "/leads", json={
        "title": "Smoke test: Power BI Bericht automatisieren",
        "description": "Wir suchen für unsere Produktion eine laufende Betreuung und Wartung.",
        "url": "https://example.com/pipeline-smoke-test", "source": "upwork",
        "budget_eur": 300, "bids": 4,
    })
    assert r.status_code == 201, r.text[:200]
    data = r.json()["lead"]
    yield data
    client.delete(f"{GIGS}/leads/{data['id']}")


def test_gigs_scores_and_explains(lead):
    assert lead["language"] == "de"
    assert lead["score"] >= 60, lead["reasons"]
    assert lead["score"] == min(100, sum(p for p, _ in lead["reasons"]))


def test_gigs_english_is_not_mistaken_for_finnish(client):
    r = client.post(GIGS + "/leads", json={
        "title": "Smoke test: Power BI dashboard on SharePoint data",
        "description": "Based on a selected date, focused on monthly sales totals.",
        "url": "https://example.com/pipeline-smoke-test-en"})
    data = r.json()["lead"]
    client.delete(f"{GIGS}/leads/{data['id']}")
    assert data["language"] == "en"
    assert not any("ongoing" in why for _, why in data["reasons"]), data["reasons"]


def test_gigs_stage_flow_and_income(client, lead):
    url = f"{GIGS}/leads/{lead['id']}"
    before = get_json(client, SHELL_API, "/api/gigs/stats")["monthly_eur"]

    contacted = client.patch(url, json={"stage": "contacted"}).json()
    assert contacted["follow_up"] and contacted["contacted_at"]

    upkeep = client.patch(url, json={"stage": "upkeep", "monthly_eur": 50}).json()
    assert upkeep["follow_up"] is None and upkeep["replied_at"]
    assert get_json(client, SHELL_API, "/api/gigs/stats")["monthly_eur"] == before + 50


def test_gigs_rejects_bad_input(client, lead):
    url = f"{GIGS}/leads/{lead['id']}"
    assert client.patch(url, json={"stage": "nonsense"}).status_code == 422
    assert client.patch(url, json={"url": "javascript:alert(1)"}).status_code == 422
    assert client.get(GIGS + "/leads/doesnotexist").status_code == 404


def test_gigs_list_shape(client):
    d = get_json(client, SHELL_API, "/api/gigs/leads")
    assert isinstance(d["leads"], list) and "upkeep" in d["stages"]
