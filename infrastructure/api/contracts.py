"""Validate the v1 hand-off between independently developed modules."""

from __future__ import annotations

import unicodedata
from collections import Counter
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter

from infrastructure.ai_queries.guard import validate_blind_text
from infrastructure.url_intake import normalize_url


def nonblank(value: str) -> str:
    if not value.strip() or "\0" in value:
        raise ValueError("empty text")
    return value


Text = Annotated[str, Field(min_length=1, max_length=4000), AfterValidator(nonblank)]
Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
URL = Annotated[str, AfterValidator(normalize_url)]
References = Annotated[list[Id], Field(min_length=1, max_length=120)]
Count = Annotated[int, Field(ge=0, le=120)]


class Record(BaseModel):
    # Keep additional business fields private by default. Exports use a separate allowlist.
    model_config = ConfigDict(strict=True, extra="allow", allow_inf_nan=False)


class Offer(Record):
    brand: Text
    url: URL
    product: Text
    market: Text
    audience: Text
    features: list[Text]


class Job(Record):
    id: Id
    situation: Text
    goal: Text
    criteria: list[Text]


class Question(Record):
    id: Id
    job_id: Id
    type: Text
    text: Annotated[Text, Field(max_length=2000)]


class Plan(Record):
    offer: Offer
    jobs: Annotated[list[Job], Field(min_length=1, max_length=48)]
    questions: Annotated[list[Question], Field(min_length=1, max_length=24)]


class Competitor(Record):
    id: Id
    name: Text
    url: URL | None
    answer_ids: References


class Coverage(Record):
    planned: Count
    ok: Count
    error: Count
    no_overview: Count


class Metric(Record):
    brand: Text
    mentioned: Count
    recommended: Count
    first: Count
    cited: Count | None


class Comparison(Record):
    competitor_id: Id
    features: list[Text] | None
    price: Text | None
    terms: Text | None


class Action(Record):
    observation: Text
    target_url: URL
    action: Text
    answer_ids: References


class Report(Record):
    coverage: Coverage
    metrics: Annotated[list[Metric], Field(min_length=1, max_length=25)]
    comparison: Annotated[list[Comparison], Field(max_length=24)]
    actions: Annotated[list[Action], Field(max_length=48)]


COMPETITORS = TypeAdapter(Annotated[list[Competitor], Field(max_length=24)])


def require(condition, message: str):
    if not condition:
        raise ValueError(message)


def _unique(values):
    return len(set(values)) == len(values)


def _canonical(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def question_key(text):
    return _canonical("".join(c for c in text if unicodedata.category(c) != "Cf"))


def _merge_legacy_questions(data):
    """Normalize new single-offer handoffs only. Never rewrite historical audits."""
    if not isinstance(data, dict) or "offers" in data or "company" in data:
        return data
    raw = data.get("questions")
    if not isinstance(raw, list):
        return data
    groups = {}
    for item in raw:
        q = Question.model_validate(item).model_dump()
        key = question_key(q["text"])
        if key in groups:
            require("duplicates" not in q, "nested_duplicate")
            duplicates = groups[key].setdefault("duplicates", [])
            require(isinstance(duplicates, list), "invalid_duplicates")
            duplicates.append(q)
        else:
            groups[key] = q
    return {**data, "questions": list(groups.values())}


def validate_plan(data, url, page=None):
    if isinstance(data, dict) and "prompts" in data:
        from .planning import combined_plan

        # A combined business result must never bypass the linked checks by
        # appending a different, legacy offer or questions array.
        data = combined_plan(data, url, page)
    plan = Plan.model_validate(data)
    require(plan.offer.url == url, "offer_url_mismatch")
    jobs = [j.id for j in plan.jobs]
    require(_unique(jobs) and _unique([q.id for q in plan.questions]), "duplicate_id")
    keys = [question_key(q.text) for q in plan.questions]
    require(all(keys), "invalid_text")
    require(_unique(keys), "duplicate_question")
    result = plan.model_dump(mode="json")
    for question in plan.questions:
        require(question.job_id in jobs, "unknown_job")
    if (
        "offers" in result
        or "company" in result
        or any("links" in q for q in result["questions"])
    ):
        from .planning import validate_linked_plan

        validate_linked_plan(result, page)
    else:
        offer = result["offer"]
        seen = {q.id for q in plan.questions}
        for question in result["questions"]:
            validate_blind_text(
                question["text"], url=url, company=offer, offers=[offer]
            )
            duplicates = question.get("duplicates", [])
            require(isinstance(duplicates, list), "invalid_duplicates")
            for value in duplicates:
                other = Question.model_validate(value)
                require(
                    "duplicates" not in value and "links" not in value,
                    "nested_duplicate",
                )
                require(other.id not in seen, "duplicate_id")
                seen.add(other.id)
                require(other.job_id in jobs, "unknown_job")
                require(
                    question_key(other.text) == question_key(question["text"]),
                    "duplicate_mismatch",
                )
    return result


def _refs(rows, answers):
    valid = {a["id"] for a in answers if a["status"] == "ok"}
    for row in rows:
        require(
            _unique(row.answer_ids) and set(row.answer_ids) <= valid, "unknown_answer"
        )


def client_aliases(plan):
    return plan.get("company", plan["offer"]).get("aliases", [])


def validate_competitors(data, answers, brand=None, aliases=()):
    rivals = COMPETITORS.validate_python(data, strict=True)
    require(_unique([c.id for c in rivals]), "duplicate_competitor")
    names = [question_key(c.name) for c in rivals]
    excluded = {question_key(alias) for alias in aliases}
    if brand is not None:
        excluded.add(question_key(brand))
    require(
        all(names) and _unique(names) and excluded.isdisjoint(names), "ambiguous_brand"
    )
    _refs(rivals, answers)
    return [c.model_dump(mode="json") for c in rivals]


def validate_report(data, audit):
    report = Report.model_validate(data)
    answers = audit["answers"]
    counts = Counter(a["status"] for a in answers)
    coverage = report.coverage
    require(
        coverage.planned == len(answers) == len(audit["attempts"]), "coverage_mismatch"
    )
    for status in ("ok", "error", "no_overview"):
        require(getattr(coverage, status) == counts[status], "coverage_mismatch")
    _refs(report.actions, answers)
    names = [_canonical(row.brand) for row in report.metrics]
    brand = audit["plan"]["offer"]["brand"]
    customer = _canonical(brand)
    rivals = {_canonical(c["name"]) for c in audit["competitors"]}
    require(_unique(names) and set(names) == rivals | {customer}, "invalid_metrics")
    known_sites = {_canonical(c["name"]) for c in audit["competitors"] if c["url"]} | {
        customer
    }
    for row, name in zip(report.metrics, names):
        require(
            row.first <= row.recommended <= row.mentioned <= counts["ok"]
            and (row.cited is None or row.cited <= counts["ok"]),
            "invalid_count",
        )
        require(name in known_sites or row.cited is None, "cited_without_site")
        if name == customer:
            # Keep JS consumers independent of Python's Unicode case folding.
            row.brand = brand
    targets = {c["id"]: c["url"] for c in audit["competitors"]}
    listed = [r.competitor_id for r in report.comparison]
    require(_unique(listed) and set(listed) == set(targets), "invalid_comparison")
    # A known domain can be cited even if its own page failed to load.
    available = {
        p["competitor_id"]
        for p in audit.get("pages", ())
        if p["status"] == "ok"
        and (p.get("text") or "").strip()
        and p.get("url")
        and p["url"] == targets.get(p["competitor_id"])
    }
    for row in report.comparison:
        if row.competitor_id not in available:
            require(
                not row.features and row.price is None and row.terms is None,
                "comparison_without_page",
            )
    return report.model_dump(mode="json")


def handoff(name, data, audit):
    if name == "plan":
        return validate_plan(
            _merge_legacy_questions(data), audit["url"], audit.get("page")
        )
    if name == "competitors":
        return validate_competitors(
            data,
            audit["answers"],
            audit["plan"]["offer"]["brand"],
            client_aliases(audit["plan"]),
        )
    if name == "report":
        return validate_report(data, audit)
    raise ValueError("invalid_handoff")
