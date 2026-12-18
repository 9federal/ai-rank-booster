"""Private step 3–5 handoffs. Each checkpoint belongs to a single audit."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from typing import Annotated

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from infrastructure.ai_queries import MAX_QUESTIONS, build_attempts
from infrastructure.ai_queries.guard import validate_blind_text, validate_market
from infrastructure.integrations import olostep

from .contracts import URL, Id, Text, question_key, require, validate_plan

STAGES = ("offers", "jobs", "prompts")
WAITING = {"offers": "plan", "jobs": "jobs", "prompts": "prompts"}


def competitor_offer(plan):
    """Include the team's aliases at step 8 without rewriting the v1 plan."""
    offer = dict(plan["offer"])
    if "company" in plan:
        offer["aliases"] = list(plan["company"]["aliases"])
    return offer


def validate_scope(plan, config):
    attempts = build_attempts(plan["questions"], **config)
    if depth := config.get("depth"):
        require(len(plan["jobs"]) <= max(1, depth - 1), "depth_exceeded")
    return attempts


def estimate(questions, config):
    """Grok Build's unique-question estimate, using the scheduler and live rate table."""
    seen_questions = {}
    for item in questions:
        key = question_key(item["text"])
        require(bool(key), "invalid_text")
        seen_questions.setdefault(key, item)
    unique = list(seen_questions.values())
    attempts = build_attempts(unique, **config)
    credits_per_repeat = sum(
        olostep.credits(provider, 1)
        for provider in config["providers"]
        if provider != "grok"
    )
    return {
        "questions": len(unique),
        "attempts": len(attempts),
        "credits": len(unique) * config["repeats"] * credits_per_repeat,
    }


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Company(Input):
    brand: Text | None
    language: Text | None
    geography: list[Text]
    aliases: list[Text]
    positioning: Text | None


class Product(Input):
    offer_id: Id
    name: Text | None
    category: Text | None
    description: Text | None
    audience: list[Text]
    features: list[Text]
    benefits: list[Text]
    prices: list[Text]
    terms: list[Text]
    limitations: list[Text]
    quotes: list[Annotated[str, Field(min_length=1, max_length=16000)]]


class Extraction(Input):
    url: URL
    company: Company
    offers: list[Product]


class Scenario(Input):
    job_id: Id
    offer_id: Id
    segment: Text | None
    context: Text | None
    trigger: Text | None
    core_job: Text
    higher_job: Text | None
    desired_outcome: Text | None
    success_criteria: list[Text]
    source_refs: list[Text]
    assumptions: list[Text]


class Tasks(Input):
    jobs: list[Scenario]


class Link(Input):
    offer_id: Id
    job_id: Id
    prompt_id: Id
    type: Text = Field(validation_alias=AliasChoices("type", "prompt_type"))


class Prompt(Link):
    language: Text | None = None
    text: Annotated[Text, Field(max_length=2000)]


class Prompts(Input):
    prompts: list[Prompt]


class CombinedPlan(Extraction):
    """The stage 3 result plus the jobs and prompts returned by stages 4 and 5."""

    jobs: list[Scenario]
    prompts: list[Prompt]


def combined_plan(value, url, page=None):
    """Use the original page when the step 5 envelope omits the URL."""
    data = CombinedPlan.model_validate({"url": url, **value})
    require(
        data.url == url and (page is None or page.get("url", url) == url),
        "offer_url_mismatch",
    )
    extraction = data.model_dump(include={"url", "company", "offers"})
    jobs = [job.model_dump() for job in data.jobs]
    _offers(extraction, page)
    _jobs(extraction, jobs)
    return _assemble(extraction, jobs, data.prompts)


def select_offer(audit: dict, offer_id: str) -> dict:
    extraction = audit["extraction"]
    chosen = [o for o in extraction["offers"] if o["offer_id"] == offer_id]
    require(len(chosen) == 1, "unknown_offer")
    return {"selected_offer": offer_id, "extraction": {**extraction, "offers": chosen}}


def next_step(audit):
    if "extraction" not in audit:
        return "offers"
    return "prompts" if "jtbd" in audit and not audit.get("review_jobs") else "jobs"


def planning_input(audit):
    """The model sees only the current step input, never a run ID or other runs."""
    step = next_step(audit)
    if step == "offers":
        page = audit["page"]
        return {"url": page["url"], "page_text": page["text"]}
    data = audit["extraction"]
    if step == "jobs":
        return deepcopy(data)
    return deepcopy(
        {
            "company": data["company"],
            "offers": data["offers"],
            "jobs": audit["jtbd"]["jobs"],
        }
    )


def _offers(data, page=None):
    company, offers = data["company"], data["offers"]
    require(company["language"] is not None, "missing_language")
    require(bool(offers), "no_offers")
    require(company["brand"] is not None, "missing_brand")
    require(len({o["offer_id"] for o in offers}) == len(offers), "duplicate_id")
    for offer in offers:
        require(
            bool(offer["quotes"]) and all(q.strip() for q in offer["quotes"]),
            "missing_quotes",
        )
        if page is not None:
            require(all(q in page["text"] for q in offer["quotes"]), "quote_mismatch")
        validate_market(company, offer)


# The page scraper collapses spaces inside each line and keeps a single
# newline between blocks. Map one character to one character so the offsets
# always point back into the original evidence.
_QUOTE_LAYOUT = str.maketrans(
    {"\n": " ", "’": "'", "‘": "'", "“": '"', "”": '"', "‑": "-"}
)


def _verified_catalog(data, page):
    """Keep independently verified offers when one model excerpt is unreliable."""
    source = page["text"]
    flat = source.translate(_QUOTE_LAYOUT)
    verified = []
    for product in data["offers"]:
        quotes = []
        for quote in product["quotes"]:
            if quote in source:
                quotes.append(quote)
                continue
            key = " ".join(quote.split()).translate(_QUOTE_LAYOUT)
            start = flat.find(key)
            if not key or start < 0 or flat.find(key, start + 1) >= 0:
                break
            quotes.append(source[start : start + len(key)])
        else:
            # Never keep partial evidence or move facts across products.
            item = {**product, "quotes": quotes}
            try:
                _offers({**data, "offers": [item]}, page)
            except ValueError:
                continue
            verified.append(item)
    return {**data, "offers": verified}


def _jobs(data, jobs):
    require(bool(jobs), "no_jobs")
    require(len(jobs) <= 48, "too_many_jobs")
    offers = {o["offer_id"]: o for o in data["offers"]}
    counts = Counter()
    require(len({j["job_id"] for j in jobs}) == len(jobs), "duplicate_id")
    for job in jobs:
        oid = job["offer_id"]
        require(oid in offers, "unknown_offer")
        counts[oid] += 1
        require(counts[oid] <= 3, "too_many_scenarios")
        refs = job["source_refs"]
        require(
            bool(refs)
            and len(set(refs)) == len(refs)
            and all(key != "offer_id" and offers[oid].get(key) for key in refs),
            "invalid_source_refs",
        )


def _question_groups(prompts):
    require(bool(prompts), "no_prompts")
    groups = {}
    for p in prompts:
        # Keep the first verbatim spelling. Comparison keys never go to providers.
        key = question_key(p.text)
        question = groups.setdefault(
            key,
            {
                "id": p.prompt_id,
                "job_id": p.job_id,
                "type": p.type,
                "text": p.text,
                "links": [],
            },
        )
        link = p.model_dump(exclude={"text", "language"})
        if p.text != question["text"]:
            link["original_text"] = p.text
        question["links"].append(link)
    require(len(groups) <= MAX_QUESTIONS, "too_many_questions")
    return list(groups.values())


def _summary(company, offers, jobs):
    # v1 keeps the page-level client identity. Product facts stay per offer.
    active = {j["offer_id"] for j in jobs}
    offers = [o for o in offers if o["offer_id"] in active]
    places = [validate_market(company, o) for o in offers]
    markets = list(dict.fromkeys(places)) if all(places) else company["geography"]
    return {
        "brand": company["brand"],
        "product": " · ".join(
            o["name"] or o["category"] or o["offer_id"] for o in offers
        ),
        "market": ", ".join(markets) or "—",
        "audience": ", ".join(dict.fromkeys(a for o in offers for a in o["audience"]))
        or "—",
        "features": offers[0]["features"] if len(offers) == 1 else [],
    }


def _job(job):
    return {
        **job,
        "id": job["job_id"],
        "situation": job["context"] or "—",
        "goal": job["core_job"],
        "criteria": job["success_criteria"],
    }


def _assemble(extraction, jobs, prompts):
    """Map both callback and checkpoint inputs to the same private v1 plan."""
    company, offers = extraction["company"], extraction["offers"]
    for p in prompts:
        if "language" in p.model_fields_set:
            require(p.language == company["language"], "language_mismatch")
    return {
        "offer": {"url": extraction["url"], **_summary(company, offers, jobs)},
        "company": company,
        "offers": offers,
        "jobs": [_job(job) for job in jobs],
        "questions": _question_groups(prompts),
    }


def validate_linked_plan(plan, page=None):
    """Repeat all relational checks on finalized plans, including v1 imports."""
    url = plan["offer"]["url"]
    company = Company.model_validate(plan.get("company")).model_dump()
    data = Extraction.model_validate(
        {
            "url": url,
            "company": company,
            "offers": plan.get("offers"),
        }
    ).model_dump()
    offers = data["offers"]
    _offers(data, page)
    by_offer = {o["offer_id"]: o for o in offers}
    jobs = []
    for row in plan["jobs"]:
        fields = {
            k: v
            for k, v in row.items()
            if k not in {"id", "situation", "goal", "criteria"}
        }
        job = Scenario.model_validate(fields).model_dump()
        require(row == _job(job), "job_mismatch")
        jobs.append(job)
    _jobs(data, jobs)
    summary = {"url": url, **_summary(company, offers, jobs)}
    require(
        plan["offer"] in (summary, {**summary, "aliases": company["aliases"]}),
        "offer_summary_mismatch",
    )
    by_job = {j["job_id"]: j["offer_id"] for j in jobs}
    seen = set()
    kinds = defaultdict(set)
    for question in plan["questions"]:
        require("duplicates" not in question, "mixed_question_sources")
        links = question.get("links")
        require(isinstance(links, list) and bool(links), "missing_links")
        linked_jobs = set()
        validate_blind_text(question["text"], url=url, company=company, offers=offers)
        for index, value in enumerate(links):
            original = None
            if isinstance(value, dict) and "original_text" in value:
                original = value["original_text"]
                require(
                    index > 0
                    and isinstance(original, str)
                    and len(original) <= 2000
                    and question_key(original) == question_key(question["text"]),
                    "duplicate_mismatch",
                )
                value = {k: v for k, v in value.items() if k != "original_text"}
            link = Link.model_validate(value)
            links[index] = link.model_dump()
            if original is not None:
                links[index]["original_text"] = original
            if index == 0:
                require(
                    (question["id"], question["job_id"], question["type"])
                    == (link.prompt_id, link.job_id, link.type),
                    "prompt_mismatch",
                )
            require(link.prompt_id not in seen, "duplicate_id")
            seen.add(link.prompt_id)
            require(link.job_id in by_job, "unknown_job")
            require(by_job[link.job_id] == link.offer_id, "offer_job_mismatch")
            require(link.job_id not in linked_jobs, "duplicate_job_question")
            linked_jobs.add(link.job_id)
            kind = question_key(link.type)
            require(bool(kind), "invalid_prompt_type")
            require(kind not in kinds[link.job_id], "duplicate_prompt_type")
            kinds[link.job_id].add(kind)
            validate_market(company, by_offer[link.offer_id], question["text"])
    # The stage owner supplies the type names. All jobs must cover the same six.
    expected = kinds[jobs[0]["job_id"]]
    require(
        len(expected) == 6 and all(kinds[key] == expected for key in by_job),
        "invalid_prompt_types",
    )


def checkpoint(audit, step, result):
    """Return fields for a single atomic write, never mix caller-supplied stages."""
    require(step == next_step(audit) and "plan" not in audit, "wrong_step")
    if step == "offers":
        data = Extraction.model_validate(result).model_dump()
        require(
            data["url"] == audit["url"] == audit["page"]["url"], "offer_url_mismatch"
        )
        try:
            _offers(data, audit["page"])
        except ValueError as exc:
            if "cloud_fence" not in audit or str(exc) not in {
                "quote_mismatch",
                "missing_quotes",
                "missing_geography",
                "ambiguous_geography",
            }:
                raise
            data = _verified_catalog(data, audit["page"])
            if not data["offers"]:
                raise
            _offers(data, audit["page"])
        return {"extraction": data}
    data = audit["extraction"]
    if step == "jobs":
        tasks = Tasks.model_validate(result).model_dump()
        _jobs(data, tasks["jobs"])
        previous = {j["job_id"]: j for j in audit.get("jtbd", {}).get("jobs", [])}
        for job in tasks["jobs"]:
            require(previous.get(job["job_id"], job) == job, "job_id_reused")
        return {"jtbd": tasks, "review_jobs": False}
    prompts = Prompts.model_validate(result).prompts
    plan = validate_plan(
        _assemble(data, audit["jtbd"]["jobs"], prompts),
        audit["url"],
        audit["page"],
    )
    validate_scope(plan, audit["config"])
    return {"plan": plan}
