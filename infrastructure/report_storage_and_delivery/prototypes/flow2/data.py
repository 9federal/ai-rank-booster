"""Local Flow 2 adapter. The published v1 snapshot stays unchanged."""

from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from infrastructure.api.contracts import _canonical
from infrastructure.report_storage_and_delivery import build_snapshot

_TYPES = (
    "open_search",
    "ranking",
    "comparison",
    "constraint",
    "single_choice",
    "purchase",
    "discover",
    "compare",
    "constraints",
    "cost",
    "recommend",
    "alternatives",
    "demo_time",
    "demo_budget",
)
_FIELDS = ("mentioned", "recommended", "first", "cited")


def _date(timestamp):
    if type(timestamp) not in (int, float):
        return None
    try:
        return (
            datetime.fromtimestamp(timestamp, ZoneInfo("Europe/Vienna"))
            .date()
            .isoformat()
        )
    except (ValueError, OverflowError, OSError):
        return None


def _candidate_count(raw):
    """Count the distinct names seen by step 8 before its competitor cap."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return None
    names = set()
    for row in raw["items"]:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        names.add(_canonical(name))
    return len(names)


def _evidence(raw, snapshot):
    """Use saved answer IDs only when they reconcile with the full report."""
    answers = snapshot["answers"]
    report = snapshot["report"]
    counts = Counter(a["status"] for a in answers)
    if not isinstance(raw, dict) or any(
        n != (len(answers) if key == "planned" else counts[key])
        for key, n in report["coverage"].items()
    ):
        return None
    usable = {a["id"] for a in answers if a["status"] == "ok"}
    evidence = {}
    first = set()
    for metric in report["metrics"]:
        brand = metric["brand"]
        row = raw.get(brand)
        if not isinstance(row, dict) or brand in evidence:
            return None
        refs = {}
        for field in _FIELDS:
            ids = row.get(field)
            # Unknown domains have null citation counts and no citation IDs.
            if (
                not isinstance(ids, list)
                or len(ids) != (metric[field] or 0)
                or any(not isinstance(i, str) or i not in usable for i in ids)
                or len(set(ids)) != len(ids)
            ):
                return None
            refs[field] = ids.copy()
        if not set(refs["first"]) <= set(refs["recommended"]) <= set(refs["mentioned"]):
            return None
        if first.intersection(refs["first"]):
            return None
        first.update(refs["first"])
        evidence[brand] = refs
    return evidence if evidence.keys() == raw.keys() else None


def project(audit, selected=None):
    """Include all attempts for local inspection by default, or an explicit selection."""
    if selected is None:
        selected = [a["id"] for a in audit["answers"]]
    snapshot = build_snapshot(audit, selected)
    types = {q["id"]: q.get("type") for q in audit["plan"]["questions"]}
    for question in snapshot["questions"]:
        value = types.get(question["id"])
        question["type"] = value if value in _TYPES else "other"
    snapshot["date"] = _date(audit.get("created_at"))
    snapshot["candidate_count"] = _candidate_count(audit.get("competitor_candidates"))
    snapshot["evidence"] = (
        _evidence(audit.get("report_evidence"), snapshot)
        if len(selected) == len(audit["answers"])
        else None
    )
    return snapshot
