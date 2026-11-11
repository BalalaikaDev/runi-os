"""
Brief checker — does the synthesised brief say only what the tools returned?

Pure stdlib (like relevance.py), unit-tested in tests/test_brief_check.py.

The synthesis prompt asks the model to cite the tool behind each fact in
brackets ([OFAC], [HIBP]) and to treat blind/failed tools as gaps. This module
checks the finished brief against the same `results` and `coverage` the model
was given, line by line, and flags:

  gap_as_negative     (high)    a "no …" statement resting on a tool that was
                                blind or failed: a gap reported as a clean result
  cites_empty         (high)    a positive statement citing a tool that returned
                                nothing (no_findings / blind / failed)
  unsupported_value   (high)    an email, IP, domain, wallet or 4+ digit number
                                that appears in no tool's output at all
  misattributed_value (medium)  such a value exists, but not in the cited tool
  severity_uncited    (medium)  a [CRITICAL]/[HIGH]/… line with no tool cited
  uncited             (low)     a statement in a fact section with no tool cited
  unknown_citation    (low)     a bracket that names no tool that was run

Everything here is a heuristic over free text: a flag means "read this line
against the raw output", not "this line is wrong", and no flags doesn't prove
the brief right (names, roles and relationships are not checked at all).
"""
from __future__ import annotations

import json
import re

_SEVERITIES = {"critical", "high", "medium", "low"}
# Bracketed words the prompt invites that are not tool names.
_NOT_TOOLS = _SEVERITIES | {"confirmed", "reported", "unverified", "x", ""}

# Sections of the orchestrator brief where statements must rest on a tool.
# "Recommended Next Steps" and "Confidence & Gaps" talk *about* tools, so
# citing a blind one there is expected.
_FACT_SECTIONS = {"summary", "identity & profile", "digital footprint",
                  "risk & red flags", "connections & pivots"}
_SKIP_SECTIONS = {"recommended next steps", "confidence & gaps"}

_BRACKET   = re.compile(r"\[([^\[\]]{0,80})\](?!\()")       # not a markdown link
_NEGATIVE  = re.compile(r"\b(no|not|none|never|nothing|without|clean|absent)\b", re.I)
_GAP       = re.compile(r"blind|not configured|unavailable|\bgaps?\b|failed|could not|"
                        r"couldn't|unable|not checked|not run|no key|missing|\berrors?\b|"
                        r"timed? ?out|not available", re.I)
_NO_FINDINGS_LINE = re.compile(r"^\W*no (findings|data|results)\b", re.I)

_EMAIL  = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4   = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_WALLET = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
_DOMAIN = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.I)
_NUMBER = re.compile(r"\b\d{4,}\b")
# Endings that make a dotted word a file name rather than a domain. (.zip and
# .py are real TLDs too; a missed check there is cheaper than a false flag.)
_FILE_EXT = {"pdf", "txt", "csv", "json", "xml", "html", "htm", "php", "js", "py",
             "png", "jpg", "jpeg", "gif", "zip", "exe", "doc", "docx", "xls", "xlsx"}

_SEV_RANK = {"high": 0, "medium": 1, "low": 2}
_KIND_SEVERITY = {
    "gap_as_negative": "high", "cites_empty": "high", "unsupported_value": "high",
    "misattributed_value": "medium", "severity_uncited": "medium",
    "uncited": "low", "unknown_citation": "low",
}


def _tokens(s: str) -> frozenset:
    return frozenset(t for t in re.split(r"[^a-z0-9]+", s.lower()) if t)


def match_tools(citation: str, tools: list[str]) -> list[str]:
    """Tools a bracket like "OFAC" or "HIBP, Hunter" refers to ([] if none).

    The model shortens names ("OFAC" for "OFAC/Sanctions", "Aleph" for
    "Aleph (OCCRP)"), so a citation matches a tool when one's words are a
    subset of the other's. An exact name wins over partial matches.
    """
    def one(part: str) -> list[str]:
        want = _tokens(part)
        if not want:
            return []
        exact = [t for t in tools if _tokens(t) == want]
        if exact:
            return exact
        return [t for t in tools if want <= _tokens(t) or _tokens(t) <= want]

    # "[OFAC, Court Records]": resolve each part first, or the whole bracket
    # would match only the tool whose words it happens to contain.
    found: list[str] = []
    for part in re.split(r",|;|\band\b|&|\+", citation):
        for t in one(part):
            if t not in found:
                found.append(t)
    return found or one(citation)


def hard_values(text: str) -> list[str]:
    """Checkable identifiers in a line: emails, IPs, wallets, domains, long numbers."""
    out: list[str] = []
    rest = text
    for rx in (_EMAIL, _WALLET, _IPV4, _DOMAIN, _NUMBER):
        for m in rx.findall(rest):
            v = m.lower().strip(".")
            if rx is _DOMAIN and v.rsplit(".", 1)[-1] in _FILE_EXT:
                continue              # "report.pdf" is a file, not a host
            if v not in out:
                out.append(v)
        rest = rx.sub(" ", rest)      # an email's domain is not a second value
    return out


def _status_by_tool(coverage: dict) -> dict:
    status = {}
    for bucket in ("data", "no_findings", "blind", "failed"):
        for tool in (coverage or {}).get(bucket, []) or []:
            status[tool] = bucket
    return status


def check_brief(brief: str, results: dict, coverage: dict, target: str = "") -> dict:
    """Check a brief against the tool results it was written from.

    Returns {"claims", "cited", "cited_ratio", "flags": [...], "counts",
             "worst"}; each flag is {"line", "section", "kind", "severity",
             "text", "detail"}. Never raises on odd input.
    """
    results = results or {}
    tools = list(results.keys())
    status = _status_by_tool(coverage)
    hay = {t: json.dumps(r, default=str, ensure_ascii=False).lower()
           for t, r in results.items()}
    target_l = (target or "").lower()

    flags: list[dict] = []
    claims = cited = 0
    section = ""
    seen_heading = False

    def flag(kind, line_no, text, detail):
        flags.append({"line": line_no, "section": section, "kind": kind,
                      "severity": _KIND_SEVERITY[kind],
                      "text": text[:240], "detail": detail})

    for line_no, raw in enumerate((brief or "").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            section = line.lstrip("#").strip().lower()
            seen_heading = True
            continue
        if section in _SKIP_SECTIONS:
            continue
        # A brief without the expected headings (Ollama freeform) is checked whole.
        if seen_heading and section not in _FACT_SECTIONS:
            continue
        text = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line)
        if _NO_FINDINGS_LINE.match(text) or text.endswith(":") or len(text) < 12:
            continue

        claims += 1
        cited_tools: list[str] = []
        has_severity = False
        for inner in _BRACKET.findall(text):
            word = inner.strip().lower()
            if word in _SEVERITIES:
                has_severity = True
            if word in _NOT_TOOLS:
                continue
            hit = match_tools(inner, tools)
            if hit:
                cited_tools += [t for t in hit if t not in cited_tools]
            else:
                flag("unknown_citation", line_no, text,
                     f"[{inner.strip()}] is not a tool that was run")

        negative = bool(_NEGATIVE.search(text))
        gap_talk = bool(_GAP.search(text))

        if not cited_tools:
            if has_severity:
                flag("severity_uncited", line_no, text, "severity given, no tool cited")
            elif not negative and not gap_talk:
                flag("uncited", line_no, text, "no tool cited")
        else:
            cited += 1
            dark = [t for t in cited_tools if status.get(t) in ("blind", "failed")]
            empty = [t for t in cited_tools if status.get(t) == "no_findings"]
            if dark and negative and not gap_talk:
                flag("gap_as_negative", line_no, text,
                     f"{', '.join(dark)} did not run ({status[dark[0]]}): "
                     "absence of data, not a negative finding")
            elif not negative and not gap_talk and len(dark) + len(empty) == len(cited_tools):
                flag("cites_empty", line_no, text,
                     "cited tool(s) returned nothing: " +
                     ", ".join(f"{t} ({status[t]})" for t in dark + empty))

        # Values are checked whether or not the line cites anything.
        for value in hard_values(_BRACKET.sub(" ", text)):
            if value in target_l:      # the target itself, or a part of it
                continue
            where = [t for t in tools if value in hay[t]]
            if not where:
                flag("unsupported_value", line_no, text,
                     f"'{value}' appears in no tool output")
            elif cited_tools and not any(t in where for t in cited_tools):
                flag("misattributed_value", line_no, text,
                     f"'{value}' comes from {', '.join(where[:3])}, "
                     f"not {', '.join(cited_tools)}")

    counts: dict[str, int] = {}
    for f in flags:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    worst = min((f["severity"] for f in flags), key=_SEV_RANK.get, default="none")
    return {
        "claims": claims,
        "cited": cited,
        "cited_ratio": round(cited / claims, 2) if claims else 0.0,
        "flags": flags,
        "counts": counts,
        "worst": worst,
    }
