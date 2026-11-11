"""Graph Doctor twin detection — pure-local unit tests (no stack, no network).

Guards the grouping that tells the operator "these nodes are probably one thing":
the id recipes it has to see through are the real ones from the legacy backend
(graph.py slugify, graph_intel._slug, SpiderFoot raw values, passive-DNS hashes).
"""
import os
import sys

# twins.py is pure-stdlib; import it directly, without the module package
# (whose __init__ needs the shell's registry on the path).
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "shell", "backend",
                                "app", "modules", "doctor"))

from twins import find_twins, name_key, value_key  # noqa: E402


def _ids(group):
    return [f'{m["label"]}:{m["id"]}' for m in group["members"]]


def test_name_key_folds_accents_case_and_punctuation():
    assert name_key("José García") == name_key("JOSE  GARCIA") == "josegarcia"
    assert name_key("  O’Brien, John ") == "obrienjohn"


def test_name_key_keeps_non_latin_names():
    # The ASCII fold leaves nothing for Cyrillic; the key must not collapse to "".
    assert name_key("Дмитрий Иванов") == "дмитрийиванов"
    assert name_key("Дмитрий Иванов") != name_key("Иван Петров")


def test_value_key_is_exact_apart_from_case_and_trailing_dot():
    assert value_key(" GitHub.com. ") == "github.com"
    assert value_key("api.github.com") != value_key("github.com")


def test_separator_split_between_the_two_slug_functions():
    groups = find_twins([
        {"label": "Person", "id": "john_smith", "text": "John Smith"},   # graph.py
        {"label": "Person", "id": "john-smith", "text": "John Smith"},   # graph_intel.py
    ], "person")
    assert len(groups) == 1
    assert groups[0]["reasons"] == ["separator"]
    assert _ids(groups[0]) == ["Person:john-smith", "Person:john_smith"]


def test_accented_name_gets_three_ids():
    groups = find_twins([
        {"label": "Person", "id": "jose_garcia", "text": "José García"},  # folds accents
        {"label": "Person", "id": "jos-garc-a",  "text": "José García"},  # doesn't
        {"label": "Person", "id": "jose-garcia", "text": "Jose Garcia"},  # typed without
    ], "person")
    assert len(groups) == 1
    assert groups[0]["key"] == "josegarcia"
    assert groups[0]["reasons"] == ["separator", "id-scheme", "spelling"]
    assert len(groups[0]["members"]) == 3


def test_same_node_twice_is_not_a_twin():
    rows = [{"label": "Person", "id": "solo", "text": "Only One"}] * 2
    assert find_twins(rows, "person") == []


def test_domain_under_three_id_schemes_but_not_its_subdomain():
    groups = find_twins([
        {"label": "Domain",    "id": "github.com",     "text": "github.com"},      # SpiderFoot
        {"label": "Domain",    "id": "github-com",     "text": "GitHub.com"},      # orchestrator target
        {"label": "Domain",    "id": "domain_ab12",    "text": "github.com"},      # passive DNS
        {"label": "Subdomain", "id": "api.github.com", "text": "api.github.com"},
    ], "domain")
    assert len(groups) == 1
    assert _ids(groups[0]) == ["Domain:domain_ab12", "Domain:github-com", "Domain:github.com"]
    # case alone is not a spelling difference
    assert groups[0]["reasons"] == ["separator", "id-scheme"]


def test_label_twin_ip_vs_ipaddress():
    groups = find_twins([
        {"label": "IP",        "id": "1.2.3.4", "text": "1.2.3.4", "sources": "spiderfoot"},
        {"label": "IPAddress", "id": "1-2-3-4", "text": "1.2.3.4", "sources": ["orchestrator"]},
    ], "ip")
    assert len(groups) == 1
    assert groups[0]["reasons"] == ["label", "separator"]
    # a bare string source is normalised to a list
    assert groups[0]["members"][0]["sources"] == ["spiderfoot"]


def test_rows_without_text_or_id_are_skipped():
    assert find_twins([
        {"label": "Email", "id": None, "text": "a@example.org"},
        {"label": "Email", "id": "x",  "text": ""},
        {"label": "Email", "id": "y",  "text": None},
    ], "email") == []


def test_bigger_groups_sort_first():
    groups = find_twins([
        {"label": "Company", "id": "b_ltd", "text": "B Ltd"},
        {"label": "Company", "id": "b-ltd", "text": "B Ltd"},
        {"label": "Company",      "id": "a_ltd", "text": "A Ltd"},
        {"label": "Company",      "id": "a-ltd", "text": "A Ltd"},
        {"label": "Organization", "id": "a-ltd", "text": "A LTD."},
    ], "company")
    assert [g["key"] for g in groups] == ["altd", "bltd"]
    assert groups[0]["reasons"] == ["label", "separator", "spelling"]
