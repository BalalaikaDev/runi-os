"""
Lead scoring: plain, explainable rules. Pure functions, no I/O.

Every rule that fires adds a (points, reason) pair, and the UI shows the reasons, so a
score can always be checked by eye.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

Reason = Tuple[int, str]


def _rx(*terms: str) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + "|".join(terms) + r")(?!\w)", re.I)


CORE = _rx(r"power\s?bi", r"power\s?query", r"power\s?pivot", r"dax", r"microsoft fabric")
ADJACENT = _rx(
    r"excel (?:dashboard|automation|report\w*|macros?|vba)", r"(?:automated?|automate) excel",
    r"excel-?(?:automatisierung|bericht\w*|auswertung\w*)", r"vba", r"kpi[- ]dashboard",
    r"business intelligence", r"datenanalyse", r"report(?:ing)? automation", r"berichtswesen",
    r"data visuali[sz]ation", r"raportointi", r"data-analyysi",
)
UPKEEP = _rx(
    r"on-?going", r"long[- ]term", r"monthly (?:basis|support|updates?|reports?|reporting)", r"maintenance", r"retainer",
    r"continu(?:ed|ous) support", r"laufend\w*", r"langfristig\w*", r"wartung", r"monatlich\w*",
    r"regelmäßig\w*", r"jatkuva\w*", r"ylläpito\w*", r"kuukausittain",
)
DOMAIN = _rx(
    r"manufactur\w*", r"production", r"inventory", r"sales", r"controlling", r"forecast\w*",
    r"energy", r"produktion\w*", r"vertrieb\w*", r"lager\w*", r"energie\w*",
)
BLOCKERS = {
    "on-site work": _rx(r"on-?site", r"vor ort", r"in[- ]office"),
    "data entry": _rx(r"data entry", r"copy typing", r"dateneingabe"),
    "sales calls": _rx(r"cold call\w*", r"telecall\w*", r"kaltakquise"),
    "full-time role": _rx(r"full[- ]time", r"vollzeit", r"festanstellung", r"unbefristet\w*"),
}
MEETINGS = _rx(r"(?:daily|weekly) (?:calls?|meetings?|stand-?ups?)", r"zoom calls?")

_DE = _rx("und", "für", "mit", "der", "die", "das", "wir", "eine", "einen", "suchen", "nicht", "ist")
# No "on" or "ja": the first is English, the second German.
_FI = _rx("tarvitsemme", "etsimme", "sekä", "että", "yritys", "meillä", "kanssa", "jossa")


def detect_language(text: str) -> str:
    """Rough en/de/fi guess from common words; good enough to pick a draft language."""
    de, fi = len(_DE.findall(text)), len(_FI.findall(text))
    if de >= 2 and de >= fi:
        return "de"
    if fi >= 2:
        return "fi"
    return "en"


def is_relevant(title: str, description: str) -> bool:
    text = f"{title}\n{description}"
    return bool(CORE.search(text) or ADJACENT.search(text))


def age_days(posted_at: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    if not posted_at:
        return None
    try:
        dt = datetime.fromisoformat(posted_at)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return ((now or datetime.now(timezone.utc)) - dt).total_seconds() / 86400


def score_lead(lead: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[int, List[Reason]]:
    title = lead.get("title") or ""
    text = f"{title}\n{lead.get('description') or ''}"
    out: List[Reason] = []

    if CORE.search(text):
        out.append((40, "Power BI / DAX / Power Query"))
        if CORE.search(title):
            out.append((10, "Named in the title"))
    elif ADJACENT.search(text):
        out.append((20, "Excel or reporting work"))
    else:
        out.append((0, "No matching skill found"))

    if UPKEEP.search(text):
        out.append((15, "Hints at ongoing work"))
    if DOMAIN.search(text):
        out.append((5, "Familiar business area"))
    lang = lead.get("language") or detect_language(text)
    if lang in ("de", "fi"):
        out.append((15, "German-language client" if lang == "de" else "Finnish-language client"))

    budget, kind = lead.get("budget_eur"), lead.get("budget_type")
    if budget:
        low, good = (12, 25) if kind == "hourly" else (40, 100)
        if budget < low:
            out.append((-25, "Budget too low"))
        elif budget >= good:
            out.append((10, "Workable budget"))

    bids = lead.get("bids")
    if bids is not None:
        if bids <= 10:
            out.append((10, f"Few competitors ({bids} bids)"))
        elif bids > 50:
            out.append((-20, f"Crowded ({bids} bids)"))
        elif bids > 25:
            out.append((-10, f"Busy ({bids} bids)"))

    age = age_days(lead.get("posted_at"), now)
    if age is not None and age > 5:
        out.append((-10, f"Posted {int(age)} days ago"))

    for label, rx in BLOCKERS.items():
        if rx.search(text):
            out.append((-30, f"Check: mentions {label}"))
    if MEETINGS.search(text):
        out.append((-5, "Expects regular calls"))

    return max(0, min(100, sum(p for p, _ in out))), out
