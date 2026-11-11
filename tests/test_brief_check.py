"""Brief checker — pure-local unit tests (no stack, no network).

Guards the check that a synthesised brief says only what the tools returned:
gaps not reported as clean results, no values the tools never produced.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend", "app"))

from brief_check import check_brief, hard_values, match_tools  # noqa: E402

RESULTS = {
    "RDAP/WHOIS": {"found": True, "registrar": "Example Registrar Ltd",
                   "created": "2014-03-02", "nameservers": ["ns1.example.net"]},
    "CertTransparency": {"found": True, "subdomains": ["api.example.org", "mail.example.org"]},
    "Hunter": {"found": False, "reason": "no key — set HUNTER_API_KEY"},
    "HIBP (domain)": {"error": "no key configured"},
    "OTX": {"found": False, "pulses": []},
    "PassiveDNS": {"found": True, "ips": ["203.0.113.7"]},
}
COVERAGE = {
    "data": ["RDAP/WHOIS", "CertTransparency", "PassiveDNS"],
    "no_findings": ["OTX"],
    "blind": ["Hunter", "HIBP (domain)"],
    "failed": [],
}
BRIEF = """\
## Summary
example.org is a domain registered in 2014 through Example Registrar Ltd [RDAP].

## Digital Footprint
- Subdomains: api.example.org and vpn.example.org [CertTransparency]
- Resolves to 203.0.113.7 [CertTransparency]
- Hosted on Amazon Web Services.
- Contact address admin@example.org [Hunter]
## Risk & Red Flags
- [LOW] No breaches involving the domain [HIBP]
- [MEDIUM] Appears in threat-intel pulses [OTX]
- [HIGH] Domain is used for phishing.
- No threat pulses were found [OTX]
- Breach data unavailable: HIBP was not configured [HIBP]
- Seen on a blocklist [Spamhaus]
## Recommended Next Steps
- Configure a key and run [Hunter] for mail.example.com
## Confidence & Gaps
- Low.
"""


def _flags(report):
    return [(f["line"], f["kind"]) for f in report["flags"]]


def test_full_brief_flags():
    rep = check_brief(BRIEF, RESULTS, COVERAGE, target="example.org")
    assert _flags(rep) == [
        (5, "unsupported_value"),     # vpn.example.org is in no tool output
        (6, "misattributed_value"),   # the IP came from PassiveDNS
        (7, "uncited"),
        (8, "cites_empty"),           # Hunter was blind
        (8, "unsupported_value"),     # admin@example.org appears nowhere
        (10, "gap_as_negative"),      # "no breaches" resting on a blind HIBP
        (11, "cites_empty"),          # OTX returned nothing
        (12, "severity_uncited"),
        (15, "unknown_citation"),
        (15, "uncited"),
    ]
    assert rep["claims"] == 11 and rep["cited"] == 8
    assert rep["cited_ratio"] == 0.73
    assert rep["worst"] == "high"
    assert rep["counts"]["unsupported_value"] == 2


def test_honest_lines_are_not_flagged():
    # a negative resting on a tool that ran, and a gap stated as a gap
    rep = check_brief(
        "## Risk & Red Flags\n"
        "- No threat pulses were found [OTX]\n"
        "- Breach data unavailable: HIBP was not configured [HIBP]\n",
        RESULTS, COVERAGE, target="example.org")
    assert rep["flags"] == [] and rep["worst"] == "none"
    assert rep["claims"] == 2 and rep["cited"] == 2


def test_gap_sections_and_no_findings_lines_are_skipped():
    rep = check_brief(
        "## Identity & Profile\nNo findings.\n"
        "## Recommended Next Steps\n- Run [Hunter] once a key is set for mail.example.com\n"
        "## Confidence & Gaps\n- Hunter and HIBP were blind.\n",
        RESULTS, COVERAGE, target="example.org")
    assert rep["claims"] == 0 and rep["flags"] == []
    assert rep["cited_ratio"] == 0.0


def test_brief_without_headings_is_checked_whole():
    rep = check_brief("The site also runs vpn.example.org.", RESULTS, COVERAGE, "example.org")
    assert _flags(rep) == [(1, "uncited"), (1, "unsupported_value")]


def test_the_target_itself_is_not_a_value_to_verify():
    rep = check_brief("Registered via Example Registrar Ltd for example.org [RDAP]",
                      RESULTS, COVERAGE, target="example.org")
    assert rep["flags"] == []


def test_match_tools_short_names_and_lists():
    assert match_tools("OFAC", ["OFAC/Sanctions", "Court Records"]) == ["OFAC/Sanctions"]
    assert match_tools("HIBP", ["HIBP", "HIBP (domain)"]) == ["HIBP"]          # exact wins
    assert match_tools("Reddit", ["Reddit (user)", "Reddit (search)"]) == [
        "Reddit (user)", "Reddit (search)"]
    assert match_tools("OFAC, Court Records", ["OFAC/Sanctions", "Court Records"]) == [
        "OFAC/Sanctions", "Court Records"]
    assert match_tools("Aleph", ["Aleph (OCCRP)"]) == ["Aleph (OCCRP)"]
    assert match_tools("source", ["OTX"]) == []


def test_hard_values():
    assert hard_values(
        "Mail a.b@x.io or 10.0.0.1, e.g. U.S. firm, est. 1999, see sub.example.co.uk."
    ) == ["a.b@x.io", "10.0.0.1", "sub.example.co.uk", "1999"]
    # file names are not hosts
    assert hard_values("See annual-report.pdf and login.example.org") == ["login.example.org"]


def test_odd_input_does_not_raise():
    assert check_brief("", {}, {})["claims"] == 0
    assert check_brief(None, None, None)["flags"] == []
    rep = check_brief("- Listed entity [Aleph]", {"Aleph (OCCRP)": [{"name": "x"}]},
                      {"data": ["Aleph (OCCRP)"]})
    assert rep["flags"] == [] and rep["cited"] == 1
