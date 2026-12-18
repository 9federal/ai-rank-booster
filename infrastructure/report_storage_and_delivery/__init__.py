"""Public report boundary. No provider, database or worker access on this path.

Aggregates and competitor comparisons describe the entire measurement. Selection
controls the evidence: include only explicitly selected attempts, their questions
and citations. A recommendation is indivisible: omit it if even one supporting
answer is private. An empty selection publishes aggregates without evidence.
"""

import base64
import hashlib
import re
import unicodedata

from flask import Blueprint, render_template
from markupsafe import Markup

from infrastructure.ai_queries import validate_attempt
from infrastructure.answer_storage import attempt_log
from infrastructure.url_intake import normalize_url

blueprint = Blueprint(
    "delivery",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/report-assets",
)

# Also strip URL parameters embedded in text (e.g. Markdown citations). The
# operator still needs to review selected free text for private information.
_INLINE_URL = re.compile(r"""(?i)\b[a-z][a-z0-9+.-]{0,20}://[^\s<>"']+""")
_SECRET = re.compile(
    r"""(?ix)
    (?<!\w)["']?
    (?:api[_-]?key|(?:access|refresh|session)[_-]?token|password|(?:client[_-]?)?secret|token|authorization)
    ["']?\s*[:=]\s*
    (?:
        "(?:[^"\\]|\\.)*(?:"|\Z)
        | '(?:[^'\\]|\\.)*(?:'|\Z)
        | (?:bearer\s+|basic\s+)?[^\s,;}\]]+
    )
    | \b(?:bearer\s+|olostep_|mzd_|xai-|pk-lf-|sk-)[a-z0-9_./+%=-]+
    """
)


def _public_url(value):
    if not value:
        return None
    try:
        cleaned = normalize_url(value).partition("?")[0]
    except ValueError:
        return None
    return None if _SECRET.search(cleaned) else cleaned


def _text(value: str) -> str:
    if type(value) is not str:
        raise ValueError("invalid_public_text")

    def scrub(match):
        full = match.group()
        link = full.rstrip(").,;!")
        return (_public_url(link) or "[link removed]") + full[len(link) :]

    return _SECRET.sub("[redacted]", _INLINE_URL.sub(scrub, value))


def _counts(record, *keys):
    result = {key: record[key] for key in keys}
    if any(type(n) is not int or n < 0 for n in result.values()):
        raise ValueError("invalid_public_counts")
    return result


def _canonical(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _metrics(rows, brand):
    metrics = []
    for row in rows:
        metric = _counts(row, "mentioned", "recommended", "first")
        metric["brand"] = _text(row["brand"])
        metric["cited"] = (
            _counts(row, "cited")["cited"] if row["cited"] is not None else None
        )
        if _canonical(row["brand"]) == _canonical(brand):
            metrics.insert(0, metric)
        else:
            metrics.append(metric)
    if not metrics or _canonical(metrics[0]["brand"]) != _canonical(_text(brand)):
        raise ValueError("missing_client_metrics")
    return metrics


def _answer(row):
    public = validate_attempt(row)
    if row.get("origin") in ("manual", "olostep", "grok_api"):
        public["origin"] = row["origin"]
    status = row["status"]
    if status not in ("ok", "error", "no_overview"):
        raise ValueError("invalid_answer_status")
    public.update(status=status, text=None, sources=[])
    if status == "ok":
        public["text"] = _text(row["text"])
        for source in row["sources"]:
            url = _public_url(source.get("url"))
            if url:
                public["sources"].append(
                    {"url": url, "title": _text(source.get("title", ""))}
                )
    return public


def _project(audit, selected):
    plan = audit["plan"]
    offer = plan["offer"]
    report = audit["report"]
    answers = [_answer(a) for a in audit["answers"] if a["id"] in selected]
    if len(answers) != len(selected) or {a["id"] for a in answers} != selected:
        raise ValueError("unknown_answer")
    # Report examples come from the frozen survey inputs. Never publish the
    # private log itself, or a fresh rendering of a potentially modified plan.
    texts = {}
    if selected:
        for entry in attempt_log(audit):
            if entry["id"] not in selected:
                continue
            qid = entry["question_id"]
            if texts.setdefault(qid, entry["text"]) != entry["text"]:
                raise ValueError("conflicting_question_text")
    questions = [{"id": qid, "text": _text(text)} for qid, text in texts.items()]

    allowed = {a["id"] for a in answers if a["status"] == "ok"}
    actions = []
    for action in report["actions"]:
        refs = action["answer_ids"]
        if refs and set(refs) <= allowed:
            actions.append(
                {
                    "observation": _text(action["observation"]),
                    "target_url": _public_url(action["target_url"]),
                    "action": _text(action["action"]),
                    "answer_ids": list(refs),
                }
            )

    rivals = {c["id"]: c for c in audit["competitors"]}
    comparison = []
    for row in report["comparison"]:
        rival = rivals[row["competitor_id"]]
        comparison.append(
            {
                "name": _text(rival["name"]),
                "url": _public_url(rival["url"]),
                "features": [_text(feature) for feature in row["features"] or []],
                "price": _text(row["price"]) if row["price"] is not None else None,
                "terms": _text(row["terms"]) if row["terms"] is not None else None,
            }
        )
    return {
        "schema_version": 1,
        "synthetic": audit["mode"] == "fixture",
        "imported": "imported_from" in audit,
        "status": audit["status"],
        "brand": _text(offer["brand"]),
        "product": _text(offer["product"]),
        "market": _text(offer["market"]),
        "url": _public_url(offer["url"]),
        "questions": questions,
        "answers": answers,
        "report": {
            "coverage": _counts(
                report["coverage"], "planned", "ok", "error", "no_overview"
            ),
            "metrics": _metrics(report["metrics"], offer["brand"]),
            "comparison": comparison,
            "actions": actions,
        },
    }


def build_snapshot(audit: dict, answer_ids: list[str]) -> dict:
    """Return a detached, allowlisted v1 snapshot for storage and HTML rendering."""
    if not isinstance(audit, dict) or audit.get("status") not in ("done", "partial"):
        raise ValueError("unfinished_audit")
    if (
        not isinstance(answer_ids, list)
        or any(type(a) is not str for a in answer_ids)
        or len(set(answer_ids)) != len(answer_ids)
    ):
        raise ValueError("invalid_selection")
    try:
        return _project(audit, set(answer_ids))
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("invalid_audit") from exc


def embedded_styles():
    """Only the project's bundled CSS can bypass template escaping."""
    with blueprint.open_resource("static/report.css", "r", encoding="utf-8") as file:
        css = file.read()
    digest = base64.b64encode(hashlib.sha256(css.encode("utf-8")).digest()).decode(
        "ascii"
    )
    return {"embedded_css": Markup(css), "css_hash": digest}


def offline_html(snapshot: dict) -> str:
    """Render a public projection as a standalone document in the active Flask app."""
    return render_template("report.html", snapshot=snapshot, **embedded_styles())
