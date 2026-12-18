"""Bridge the team's existing callbacks to a single six-question cloud run."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from infrastructure.url_intake import normalize_url

from .contracts import _canonical, question_key, require
from .planning import checkpoint, planning_input

_SKILLS = Path(__file__).resolve().parents[2] / "business_logic"


def ranked_competitors(callback, offer, answers, generate):
    """Run step 8 once. Revalidate *every* group before taking the v1 top 24."""
    raw = None

    def capture(task, data):
        nonlocal raw
        raw = generate(task, data)
        return deepcopy(raw)

    try:
        rivals = callback(offer, answers, capture)
    except ValueError as exc:
        # The team's extractor checks every row before applying its group cap.
        # Replay only the group finalization with subsets of the same observations.
        if str(exc) != "too_many_competitors" or not isinstance(raw, dict):
            raise
        groups = {}
        for item in raw["items"]:
            groups.setdefault(_canonical(item["name"]), []).append(item)
        rivals = []
        grouped = list(groups.values())
        for start in range(0, len(grouped), 24):
            chunk = [r for g in grouped[start : start + 24] for r in g]
            rivals.extend(
                callback(offer, answers, lambda *_args, rows=chunk: {"items": rows})
            )
    if len(rivals) <= 24:
        return rivals, raw
    ranked = sorted(
        rivals, key=lambda r: (-len(set(r["answer_ids"])), _canonical(r["name"]))
    )
    return [dict(r, id=f"c{i}") for i, r in enumerate(ranked[:24], 1)], raw


def _instruction(folder):
    return (_SKILLS / folder / "SKILL.md").read_text(encoding="utf-8")


# Interim schema instructions for as-yet unshipped callbacks. A team implementation
# always takes precedence. No model result is accepted without the v1 checks.
_QUESTIONS = """Produce JSON {"prompts":[...]} for the one supplied job. Write six distinct
natural buyer questions in the supplied language. Each record contains exactly
prompt_id (p1 through p6), offer_id and job_id copied from the job, type and text.
Use each type once among discover, compare, constraints, cost, recommend, alternatives.
Name the exact supplied city in each question if local. Exclude brands, product names,
URLs and identifying prices, dates or feature combinations. No company-specific clues.
Every question is a standalone request in a new chat. Never refer to 'this product',
'this event', 'the hackathon', 'this company', or any previously supplied context.
Ask for named alternatives available to buyers in the market."""


def report_input(plan, answers, competitors, pages):
    counts = Counter(a["status"] for a in answers)
    return {
        "coverage": {
            "planned": len(answers),
            **{k: counts[k] for k in ("ok", "error", "no_overview")},
        },
        "client": plan["offer"],
        "aliases": plan.get("company", {}).get("aliases", []),
        "questions": {q["id"]: q["text"] for q in plan["questions"]},
        "answers": [
            {
                "id": a["id"],
                "question_id": a["question_id"],
                "text": a["text"],
                "sources": [s["url"] for s in a["sources"]],
            }
            for a in answers
            if a["status"] == "ok"
        ],
        "competitors": competitors,
        "pages": {
            p["competitor_id"]: p["text"][:3000] for p in pages if p["status"] == "ok"
        },
    }


def _cloud_mentions(callback, offer, answers, raw):
    """Keep supported mentions. Never infer a missing label, answer or URL."""
    require(
        isinstance(raw, dict)
        and set(raw) == {"items"}
        and isinstance(raw["items"], list),
        "invalid_extraction",
    )
    by_id = {a["id"]: a for a in answers if a["status"] == "ok"}
    excluded = {question_key(n) for n in [offer["brand"], *offer.get("aliases", [])]}
    site = urlsplit(offer["url"]).hostname.removeprefix("www.").rstrip(".")
    rows, supported = [], set()
    owners, urls, hosts = defaultdict(set), defaultdict(set), defaultdict(set)
    for item in raw["items"]:
        if not isinstance(item, dict):
            continue
        row = {**item, "source_index": None}
        aid = row.get("answer_id")
        if not isinstance(aid, str) or aid not in by_id:
            continue
        # The team's own checker enforces the exact visible label, answer
        # identity and exclusions. A variant may need a different row to
        # establish the canonical brand, which is checked again below.
        try:
            callback(offer, [by_id[aid]], lambda *_args, r=row: {"items": [r]})
        except ValueError as exc:
            if str(exc) != "unsupported_brand":
                continue
        name, label = _canonical(row["name"]), _canonical(row["label"])
        if any(not s or question_key(s) != s or s in excluded for s in (name, label)):
            continue
        if name == label:
            supported.add(name)
        owners[label].add(name)
        rows.append(row)
        index, sources = item.get("source_index"), by_id[aid]["sources"]
        if type(index) is not int or not 0 <= index < len(sources):
            continue
        try:
            url = normalize_url(sources[index]["url"])
        except (ValueError, KeyError, TypeError):
            continue
        host = urlsplit(url).hostname.removeprefix("www.").rstrip(".")
        if ":" in host or host == site or host.endswith("." + site):
            continue
        hosts[host].add(name)
        urls[name].add(url)
        row["source_index"] = index

    kept, linked = [], set()
    for row in rows:
        name, label = _canonical(row["name"]), _canonical(row["label"])
        if name not in supported or (name != label and len(owners[label]) > 1):
            continue
        if row["source_index"] is not None:
            # A directory, reused host or conflicting URL is not evidence
            # of ownership. Keep the mention without a fetchable target.
            url = next(iter(urls[name]))
            host = urlsplit(url).hostname.removeprefix("www.").rstrip(".")
            domain = host.rpartition(".")[0].split(".")[-1].replace("-", "")
            brand = "".join(c for c in name if c.isalnum())
            if (
                len(urls[name]) != 1
                or len(hosts[host]) != 1
                or len(domain) < 3
                or domain != brand
                or name in linked
            ):
                row["source_index"] = None
            else:
                linked.add(name)
        kept.append(row)
    require(not raw["items"] or kept, "no_supported_competitors")
    return {"items": kept}


class Team:
    """Load independently delivered modules without changing the team's tree."""

    def __init__(self, module):
        self.module = module

    def plan(self, page, generate):
        if callable(getattr(self.module, "plan", None)):
            return self.module.plan(page, generate)
        audit = {
            "url": page["url"],
            "page": page,
            "config": {
                "providers": ["chatgpt_search", "google_ai_overviews"],
                "repeats": 1,
            },
        }
        raw = generate(_instruction("offer_identification"), planning_input(audit))
        audit.update(checkpoint(audit, "offers", raw))
        audit["extraction"]["offers"] = audit["extraction"]["offers"][:1]
        jobs = generate(
            _instruction("jtbd_analysis")
            + """
For this one-product pilot, return only the single strongest supported job for the
supplied offer. Copy its exact offer_id. Include no extra fields or notes and
use only populated field names of this offer as source_refs.""",
            planning_input(audit),
        )
        audit.update(checkpoint(audit, "jobs", jobs))
        audit["jtbd"]["jobs"] = audit["jtbd"]["jobs"][:1]
        skill = _SKILLS / "prompt_generation" / "SKILL.md"
        prompts = generate(
            skill.read_text(encoding="utf-8") if skill.is_file() else _QUESTIONS,
            planning_input(audit),
        )
        return checkpoint(audit, "prompts", prompts)["plan"]

    def competitors(self, offer, answers, generate):
        callback = self.module.competitors

        def checked(task, data):
            # The runner captures the unmodified model response privately.
            return _cloud_mentions(callback, offer, answers, generate(task, data))

        # Apply the strict team validator to the complete repaired set before
        # any ranking. Subsets reuse this result and never invoke the model.
        return ranked_competitors(callback, offer, answers, checked)[0]

    def report(self, plan, answers, competitors, pages, generate):
        if callable(getattr(self.module, "report", None)):
            return self.module.report(plan, answers, competitors, pages, generate)
        data = report_input(plan, answers, competitors, pages)
        from .cloud_report import TASK, assemble

        report = generate(TASK, data)
        if isinstance(report, dict) and "classifications" in report:
            return assemble(data, report)
        require(
            isinstance(report, dict) and bool(report.get("actions")), "missing_actions"
        )
        return report
