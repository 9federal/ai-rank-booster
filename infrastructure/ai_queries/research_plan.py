"""Freeze approved research questions into storage parts and blind GEO batches."""

from collections import Counter
from math import ceil
from random import Random
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from infrastructure.ai_queries.guard import validate_blind_text, validate_market
from infrastructure.api.contracts import (
    Id,
    Job,
    Offer,
    Question,
    Text,
    question_key,
    require,
)
from infrastructure.integrations.research_olostep import ENGINES, MAX_BATCH, PROVIDERS


class Wording(Question):
    model_config = ConfigDict(extra="forbid")
    situation_id: Id
    phase: Literal["pilot", "main"]
    variant: Literal["A", "B"]
    origin: Text


class ResearchInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    approved_blind: bool
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
    language: Text
    snapshot_id: Id
    vocabulary_version: Text
    seed: int
    offer_id: Id
    offer: Offer
    jobs: Annotated[list[Job], Field(min_length=1, max_length=3)]
    questions: Annotated[list[Wording], Field(min_length=1, max_length=12000)]


def targets(mode: int) -> dict:
    require(type(mode) is int and 5 <= mode <= 14, "invalid_research_mode")
    return {"pilot": 24, "primary": (mode - 4) * 96, "alternatives": (mode - 4) * 24}


def freeze(data: dict, mode: int) -> dict:
    """Accept the teammate's preselected A/B groups. Never invent missing texts."""
    target = targets(mode)
    plan = ResearchInput.model_validate(data).model_dump(mode="json")
    require(plan["approved_blind"], "review_required")
    offer = plan["offer"]
    jobs = {j["id"] for j in plan["jobs"]}
    require(len(jobs) == len(plan["jobs"]), "duplicate_job")
    for job in plan["jobs"]:
        require(
            job.get("offer_id", plan["offer_id"]) == plan["offer_id"],
            "offer_job_mismatch",
        )
    require(
        offer.get("offer_id", plan["offer_id"]) == plan["offer_id"], "offer_mismatch"
    )

    unique, ids = {}, set()
    for q in plan["questions"]:
        require(q["job_id"] in jobs, "unknown_job")
        require(q["id"] not in ids, "duplicate_id")
        ids.add(q["id"])
        validate_blind_text(q["text"], url=offer["url"], company=offer, offers=[offer])
        validate_market(offer, offer, q["text"])
        key = question_key(q["text"])
        require(key and question_key(q["type"]), "empty_question_or_type")
        if key in unique:
            first = unique[key]
            require(first["phase"] == q["phase"], "pilot_overlap")
            first.setdefault("duplicates", []).append(q)
        else:
            unique[key] = q

    groups, pilot, main, variants = {}, Counter(), Counter(), Counter()
    for q in unique.values():
        group = groups.setdefault(q["situation_id"], {})
        require(q["variant"] not in group, "duplicate_variant")
        group[q["variant"]] = q
    for group in groups.values():
        require("A" in group, "missing_primary")
        a = group["A"]
        kind = question_key(a["type"])
        if a["phase"] == "pilot":
            require("B" not in group, "invalid_pilot")
            pilot[kind] += 1
        else:
            main[kind] += 1
            if b := group.get("B"):
                require(
                    b["phase"] == "main"
                    and b["job_id"] == a["job_id"]
                    and question_key(b["type"]) == kind,
                    "variant_mismatch",
                )
                variants[kind] += 1

    require(len(pilot) == 6 and set(pilot.values()) == {4}, "invalid_pilot")
    require(main.keys() == pilot.keys(), "missing_question_type")
    require(max(main.values()) <= target["primary"] // 6, "too_many_situations")
    require(all(variants[k] <= main[k] // 4 for k in pilot), "too_many_variants")
    plan["questions"] = list(unique.values())
    plan["mode"] = mode
    plan["counts"] = {
        "pilot": sum(pilot.values()),
        "primary": sum(main.values()),
        "alternatives": sum(variants.values()),
        "duplicates": len(ids) - len(unique),
    }
    return plan


def _chunks(rows, *, review_count=0):
    # Keep 96-item groups for full blocks and balance the remaining B allowance.
    # A full wave contains ten groups of 96 and three of 80 per service.
    if review_count:
        yield rows[:review_count]
        rows = rows[review_count:]
    full = sum(q["variant"] == "A" for _, q in rows) // MAX_BATCH
    for start in range(0, full * MAX_BATCH, MAX_BATCH):
        yield rows[start : start + MAX_BATCH]
    tail = rows[full * MAX_BATCH :]
    if not tail:
        return
    size = ceil(len(tail) / ceil(len(tail) / MAX_BATCH))
    for start in range(0, len(tail), size):
        yield tail[start : start + size]


def batches(plan: dict, tag: str):
    """Emit the same wordings for each service. Only opaque IDs leave this process."""
    rng = Random(plan["seed"])
    ordered = sorted(plan["questions"], key=lambda q: q["phase"] != "pilot")
    for phase in ("pilot", "main"):
        questions = [(i, q) for i, q in enumerate(ordered) if q["phase"] == phase]
        for repeat in (1, 2):
            rng.shuffle(questions)
            review_count = 0
            # Review the first block of primary situations before scaling up.
            # Interleave alternatives thereafter, and shuffle wave two afresh.
            if phase == "main" and repeat == 1:
                first, rest = [], []
                counts = Counter()
                for pair in questions:
                    q = pair[1]
                    kind = question_key(q["type"])
                    if q["variant"] == "A" and counts[kind] < 16:
                        first.append(pair)
                        counts[kind] += 1
                    else:
                        rest.append(pair)
                questions = first + rest
                review_count = len(first)
            for block, chunk in enumerate(
                _chunks(questions, review_count=review_count), 1
            ):
                for engine, provider in enumerate(PROVIDERS):
                    rows = []
                    rng.shuffle(chunk)
                    for i, q in chunk:
                        part = f"{tag}_p{i // 8 + 1}"
                        local = f"a{(i % 8 * len(PROVIDERS) + engine) * 2 + repeat}"
                        rows.append((f"{part}_{local}", part, local, q))
                    parser, _, price = ENGINES[provider]
                    yield (
                        phase,
                        repeat,
                        block,
                        provider,
                        parser,
                        price * len(rows),
                        rows,
                    )


def fixture(mode: int) -> dict:
    """Fictional scale test only. The CLI keeps this survey permanently offline."""
    target = targets(mode)
    questions = []
    for kind in range(6):
        for i in range(-4, target["primary"] // 6):
            sid = f"s{kind}_{i}"
            for variant in "AB" if 0 <= i < target["alternatives"] // 6 else "A":
                questions.append(
                    {
                        "id": sid + variant,
                        "job_id": "j1",
                        "type": f"type_{kind}",
                        "text": f"Offline test only. Which option fits {sid} {variant}?",
                        "situation_id": sid,
                        "phase": "pilot" if i < 0 else "main",
                        "variant": variant,
                        "origin": "fictional",
                    }
                )
    return {
        "approved_blind": True,
        "country": "AT",
        "language": "en",
        "seed": 42,
        "snapshot_id": "fictional",
        "vocabulary_version": "test",
        "offer_id": "o1",
        "offer": {
            "brand": "PaperField",
            "url": "https://paperfield.example/",
            "product": "PaperField Starter",
            "market": "Austria",
            "audience": "Test",
            "features": [],
        },
        "jobs": [
            {
                "id": "j1",
                "situation": "Scale test",
                "goal": "Check receipts",
                "criteria": [],
            }
        ],
        "questions": questions,
    }
