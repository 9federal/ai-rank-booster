"""Bridge the team's existing callbacks to a bounded cloud audit."""

from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from infrastructure.url_intake import normalize_url

from .contracts import _canonical, question_key, require
from .evidence_guard import _LINK, REPORT_RULES, check_report_candidates
from .prompt_guard import PROMPT_INSTRUCTION

_SKILLS = Path(__file__).resolve().parents[2] / "business_logic"


def generate_in_batches(task, payload, generate, size):
    """Keep all classifications, with one consistent set of page facts and edits."""
    answers = payload["answers"]
    chunks = [answers[i : i + size] for i in range(0, len(answers), size)]
    if "coverage" not in payload:
        items = []
        for chunk in chunks:
            result = generate(task, {**payload, "answers": chunk})
            require(
                isinstance(result, dict)
                and set(result) == {"items"}
                and isinstance(result["items"], list),
                "invalid_extraction",
            )
            ids = {a["id"] for a in chunk}
            items.extend(
                item
                for item in result["items"]
                if isinstance(item, dict) and item.get("answer_id") in ids
            )
        return {"items": items}

    # Page fact indexes are local to a single response. Other groups can
    # still support edits independently using direct quotes about the client.
    cited = {aid for rival in payload["competitors"] for aid in rival["answer_ids"]}
    focus = max(chunks, key=lambda group: sum(a["id"] in cited for a in group))
    classifications = {}
    edits = []
    for chunk in chunks:
        part = {
            **payload,
            "answers": chunk,
            "coverage": {
                "ok": len(chunk),
                "planned": len(chunk),
                "no_overview": 0,
                "error": 0,
            },
        }
        instruction = task
        if chunk is not focus:
            part["pages"] = {}
            instruction += (
                "\nReturn an empty comparison. Only suggest edits supported by "
                "direct client quotes in this group. Use null for fact_index."
            )
        result = generate(instruction, part)
        require(
            isinstance(result, dict)
            and set(result) == {"classifications", "comparison", "actions"}
            and isinstance(result["classifications"], dict)
            and set(result["classifications"]) == {a["id"] for a in chunk},
            "invalid_report_answers",
        )
        classifications.update(result["classifications"])
        if chunk is focus:
            evidence = result
        else:
            ids = {a["id"] for a in chunk}
            require(isinstance(result["actions"], list), "invalid_actions")
            for edit in result["actions"]:
                refs = edit.get("evidence") if isinstance(edit, dict) else None
                if (
                    isinstance(refs, list)
                    and refs
                    and all(
                        isinstance(ref, dict)
                        and ref.get("fact_index") is None
                        and ref.get("answer_id") in ids
                        for ref in refs
                    )
                ):
                    edits.append(edit)
    require(isinstance(evidence["actions"], list), "invalid_actions")
    return {
        **evidence,
        "classifications": classifications,
        "actions": (evidence["actions"] + edits)[:3],
    }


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


def _review_report(data, raw):
    """Recheck optional evidence locally after the joint response failed validation."""
    from business_logic.features_and_pricing import page_comparison
    from business_logic.report_content import assemble

    require(
        isinstance(raw, dict)
        and set(raw) == {"classifications", "comparison", "actions"}
        and isinstance(raw["comparison"], dict)
        and isinstance(raw["actions"], list)
        and len(raw["actions"]) <= 3,
        "invalid_report",
    )
    reviewed = {**raw, "comparison": dict(raw["comparison"]), "actions": []}
    # Fact indexes span competitors in input order. Removing a bad quote must
    # never silently attach its edit to the next offer or the next fact.
    indexes, offset = {}, 0
    for rival in data["competitors"]:
        cid = rival["id"]
        if cid not in raw["comparison"]:
            continue
        items = raw["comparison"][cid]
        require(isinstance(items, list), "invalid_comparison")
        text = data["pages"].get(cid, "")
        supported = {}
        for index, item in enumerate(items, offset):
            try:
                page_comparison(rival, text, [item])
            except ValueError:
                continue
            supported[index] = item
        offset += len(items)
        # Remove conflicting prices without erasing independently proven facts.
        if sum(item["field"] == "price" for item in supported.values()) > 1:
            supported = {k: v for k, v in supported.items() if v["field"] != "price"}
        try:
            page_comparison(rival, text, list(supported.values()))
        except ValueError:
            # Duplicate facts are ambiguous as a set.
            supported.clear()
        reviewed["comparison"][cid] = list(supported.values())
        for index in supported:
            indexes[index] = len(indexes)

    # The original classifications and complete page key set must still pass.
    result = assemble(data, reviewed)
    for edit in deepcopy(raw["actions"]):
        if not isinstance(edit, dict) or not isinstance(edit.get("evidence"), list):
            continue
        for ref in edit["evidence"]:
            if isinstance(ref, dict) and type(ref.get("fact_index")) is int:
                # The team validator rejects a negative index and the entire edit.
                ref["fact_index"] = indexes.get(ref["fact_index"], -1)
        candidate = {**reviewed, "actions": [*reviewed["actions"], edit]}
        try:
            result = assemble(data, candidate)
        except ValueError:
            continue
        reviewed = candidate
    return result


def _cloud_mentions(callback, offer, answers, raw):
    """Keep supported mentions. Never infer a missing label, answer or URL."""
    require(
        isinstance(raw, dict)
        and set(raw) == {"items"}
        and isinstance(raw["items"], list),
        "invalid_extraction",
    )
    by_id = {a["id"]: a for a in answers if a["status"] == "ok"}
    visible = {aid: _LINK.sub(" ", a["text"]) for aid, a in by_id.items()}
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
        if not re.search(
            r"(?<!\w)" + re.escape(row["label"]) + r"(?!\w)", visible[aid]
        ):
            continue
        # A model may use a longer product label in every row. The brand
        # itself must still appear verbatim as whole words in this label.
        if (
            name != label
            and len(name) >= 3
            and row["label"].startswith(row["name"] + " ")
        ):
            row["label"] = row["name"]
            label = name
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

    def __init__(self, module, *, comparison=None, planning_skills=None):
        self.module = module
        self.comparison = comparison
        self.planning_skills = (
            planning_skills
            if planning_skills is not None
            else {
                "offers": _instruction("offer_identification"),
                "jobs": _instruction("jtbd_analysis")
                + (
                    "\nRank distinct supported jobs for the selected offer, strongest first. "
                    "Copy its exact offer_id. Only use populated field names as source_refs."
                ),
                "prompts": _instruction("prompt_generation")
                + PROMPT_INSTRUCTION
                + (
                    "\nEach question starts a new chat. Avoid references such as 'this "
                    "product' or 'this company'. Ask for named alternatives in the market."
                ),
            }
        )

    def competitors(self, offer, answers, generate):
        callback = self.module.competitors

        def checked(task, data):
            # The runner captures the unmodified model response privately.
            task += (
                "\nInclude each named alternative even without an official site. "
                "For a product name that includes a visible supplier, copy the exact "
                "supplier name as the label. Never use a domain alone as a mention."
            )
            return _cloud_mentions(callback, offer, answers, generate(task, data))

        # Apply the strict team validator to the complete repaired set before
        # any ranking. Subsets reuse this result and never invoke the model.
        return ranked_competitors(callback, offer, answers, checked)[0]

    def report(self, plan, answers, competitors, pages, generate):
        # Stage 13a needs the selected product's published conditions. Keep the
        # fuller context private and leave the validated v1 summary unchanged.
        if len(plan.get("offers", ())) == 1:
            offer = dict(plan["offer"], language=plan["company"]["language"])
            for key in ("prices", "terms", "limitations", "quotes"):
                offer[key] = plan["offers"][0][key]
            plan = {**plan, "offer": offer}
        if self.comparison is not None:
            return self.module.report(plan, answers, competitors, pages, generate)

        payload = raw = checked = None

        def capture(task, data):
            nonlocal payload, raw, checked
            payload = data
            # Keep all job links on a deduplicated question for the model.
            linked = {
                q["id"]: [link["job_id"] for link in q["links"]]
                for q in plan["questions"]
                if len(q.get("links", [])) > 1
            }
            if linked:
                data = {**data, "question_jobs": linked}
            raw = generate(task + REPORT_RULES, data)
            checked = check_report_candidates(payload, raw)
            return checked

        try:
            return self.module.report(plan, answers, competitors, pages, capture)
        except ValueError:
            if checked is None:
                raise
            return {**_review_report(payload, checked), "report_candidates": raw}
