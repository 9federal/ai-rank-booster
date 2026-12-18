"""Additional checks for newly generated judge questions, before dispatch."""

import re

from infrastructure.ai_queries.guard import _words

from .contracts import require

INTENTS = (
    "open_search",
    "ranking",
    "comparison",
    "constraint",
    "single_choice",
    "purchase",
)
_LEGACY = {"discover", "compare", "constraints", "cost", "recommend", "alternatives"}
PROMPT_INSTRUCTION = (
    "\nFor each job in input order, use these exact types in order: "
    + ", ".join(INTENTS)
    + ". Number prompts p1, p2 and so on across jobs. Write the question itself "
    "in company.language. Use generic categories and omit all supplier, product "
    "and venue names, including spelling and spacing variants. For a local service "
    "repeat the exact service city from company.geography in all six questions, "
    "including comparison and purchase. Do not copy exact prices, headcounts or "
    "street names from the offer. Use each type once per job."
)


def _names(audit):
    extraction = audit["extraction"]
    company = extraction["company"]
    for brand in [company["brand"], *company["aliases"]]:
        yield _words(brand), "brand_in_question"

    offers = [*extraction["offers"], *audit.get("sibling_offers", [])]
    generic = {_words(o.get("category")) for o in offers}
    generic.update(_words(city) for city in company["geography"])
    for offer in offers:
        category = _words(offer.get("category"))
        name = _words(offer.get("name"))
        if name and name not in generic:
            yield name, "product_in_question"
            distinct = name.removeprefix(category + " ").removesuffix(" " + category)
            if distinct != name and distinct not in generic:
                yield distinct, "product_in_question"


def validate_live_prompts(audit, result):
    """Run after planning.checkpoint, using the original ungrouped prompt order."""
    prompts = result["prompts"]
    jobs = audit["jtbd"]["jobs"]
    kinds = [p.get("type", p.get("prompt_type")) for p in prompts]
    size = len(INTENTS)
    require(len(kinds) == size * len(jobs), "invalid_prompt_types")
    if set(kinds) != _LEGACY:
        require(tuple(kinds) == INTENTS * len(jobs), "invalid_prompt_types")
        # A selected offer can retain its original offset in the catalog.
        first = prompts[0]["prompt_id"]
        require(re.fullmatch(r"p[1-9][0-9]*", first), "invalid_prompt_id")
        offset = int(first[1:])
        for i, prompt in enumerate(prompts):
            require(prompt["job_id"] == jobs[i // size]["job_id"], "invalid_job_order")
            require(prompt["prompt_id"] == f"p{offset + i}", "invalid_prompt_id")

    # The existing guard handles literal names. Also match splits such as
    # "Kurs Raum" without treating "Kursraum" inside a longer word as a hit.
    # Matching never changes the original text sent to either service.
    questions = [_words(p["text"]) for p in prompts]
    for name, error in dict.fromkeys(_names(audit)):
        compact = name.replace(" ", "")
        if len(compact) < 4:
            continue
        pattern = re.compile(r"\b" + " ?".join(compact) + r"\b")
        require(not any(pattern.search(q) for q in questions), error)
