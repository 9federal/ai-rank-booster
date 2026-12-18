"""Step 13a. The model suggests edits, Python binds each one to its sources."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

_TASK = (
    Path(__file__)
    .with_name("SKILL.md")
    .read_text(encoding="utf-8")
    .split("---", 2)[2]
    .strip()
)


def _text(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 4000
        and value.strip() == value
        and "\0" not in value
    )


def _named(quote: str, names: list[str]) -> bool:
    visible = re.sub(r"https?://\S+", "", quote, flags=re.IGNORECASE)
    return any(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", visible, re.IGNORECASE)
        for name in names
        if name
    )


def _facts(comparison: list[dict], rivals: dict[str, dict]) -> list[dict]:
    """Only use stage 9 evidence, never its unreferenced display strings."""
    facts = []
    for row in comparison:
        cid = row["competitor_id"]
        if cid not in rivals:
            raise ValueError("unknown_competitor")
        for fact in row.get("evidence", []):
            field, value, quote, url = (
                fact.get(k) for k in ("field", "value", "quote", "url")
            )
            if not all(_text(v) for v in (value, quote, url)) or value not in quote:
                raise ValueError("invalid_fact")
            source = urlsplit(url)
            if (
                source.scheme != "https"
                or not source.hostname
                or source.username is not None
                or source.port not in (None, 443)
                or source.hostname != urlsplit(rivals[cid]["url"] or "").hostname
            ):
                raise ValueError("invalid_fact_source")
            if not (
                (field == "features" and value in (row["features"] or []))
                or (field == "price" and value == row["price"])
                or (field == "terms" and value in (row["terms"] or ""))
            ):
                raise ValueError("fact_mismatch")
            public_url = source._replace(query="", fragment="").geturl()
            facts.append(
                {
                    "competitor_id": cid,
                    "field": field,
                    "value": value,
                    "quote": quote,
                    "url": public_url,
                }
            )
    return facts


def actions(
    plan: dict,
    answers: list[dict],
    competitors: list[dict],
    comparison: list[dict],
    metrics: list[dict],
    generate: Callable,
) -> list[dict]:
    """Produce GeoLab Action records from one analysis of the successful answers."""
    usable, questions, rivals, facts = _inputs(plan, answers, competitors, comparison)
    if not usable:
        return []
    offer = plan["offer"]
    jobs = {job["id"]: job for job in plan["jobs"]}
    payload = {
        "offer": {
            k: offer[k]
            for k in (
                "brand",
                "aliases",
                "product",
                "language",
                "market",
                "audience",
                "features",
                "prices",
                "terms",
                "limitations",
            )
            if k in offer
        },
        "questions": [
            {k: q[k] for k in ("id", "job_id", "text")} for q in questions.values()
        ],
        "jobs": [
            {k: j[k] for k in ("id", "situation", "goal", "criteria")}
            for j in jobs.values()
        ],
        "answers": list(usable.values()),
        "competitors": [
            {k: c[k] for k in ("id", "name", "answer_ids")} for c in competitors
        ],
        "facts": [
            {k: f[k] for k in ("competitor_id", "field", "value", "quote")}
            for f in facts
        ],
        "metrics": [
            {k: m[k] for k in ("brand", "mentioned", "recommended", "first", "cited")}
            for m in metrics
        ],
    }
    # Reserve space for GeoLab's wrapper before spending an analysis call.
    if (
        len((_TASK + json.dumps(payload, ensure_ascii=False, allow_nan=False)).encode())
        + 512
        > 160_000
    ):
        raise ValueError("analysis_input_limit")
    response = generate(_TASK, payload)
    return _validate(offer, usable, questions, rivals, facts, response)


def _inputs(plan, answers, competitors, comparison):
    jobs = {job["id"]: job for job in plan["jobs"]}
    questions = {q["id"]: q for q in plan["questions"]}
    usable = {}
    for answer in answers:
        if answer["status"] != "ok":
            continue
        aid, qid = answer["id"], answer["question_id"]
        if aid in usable:
            raise ValueError("duplicate_answer_id")
        if qid not in questions or questions[qid]["job_id"] not in jobs:
            raise ValueError("unknown_question_or_job")
        usable[aid] = {"id": aid, "question_id": qid, "text": answer["text"]}

    rivals = {c["id"]: c for c in competitors}
    facts = _facts(comparison, rivals)
    return usable, questions, rivals, facts


def verified_actions(
    plan: dict,
    answers: list[dict],
    competitors: list[dict],
    comparison: list[dict],
    items: list[dict],
) -> list[dict]:
    """Validate the edits from a joint classification and recommendation response."""
    inputs = _inputs(plan, answers, competitors, comparison)
    return _validate(plan["offer"], *inputs, {"items": items})


def _validate(offer, usable, questions, rivals, facts, response):
    names = [offer["brand"], *offer.get("aliases", [])]
    if not isinstance(response, dict) or set(response) != {"items"}:
        raise ValueError("invalid_actions")
    items = response["items"]
    if not isinstance(items, list) or len(items) > 48:
        raise ValueError("invalid_actions")

    result = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"action", "evidence"}:
            raise ValueError("invalid_action")
        action, evidence = item["action"], item["evidence"]
        if (
            not _text(action)
            or "://" in action
            or not isinstance(evidence, list)
            or not evidence
        ):
            raise ValueError("invalid_action")
        refs, observations, job_ids = [], [], set()
        for ref in evidence:
            if not isinstance(ref, dict) or set(ref) != {
                "answer_id",
                "quote",
                "fact_index",
            }:
                raise ValueError("invalid_evidence")
            aid, quote, index = ref["answer_id"], ref["quote"], ref["fact_index"]
            if not _text(aid) or aid not in usable or aid in refs:
                raise ValueError("invalid_answer_reference")
            answer = usable[aid]
            if not _text(quote) or quote not in answer["text"]:
                raise ValueError("unsupported_quote")
            refs.append(aid)
            job_ids.add(questions[answer["question_id"]]["job_id"])
            observations.append(f"«{quote}» ({aid})")
            if index is None:
                if not _named(quote, names):
                    raise ValueError("missing_client")
                continue
            if type(index) is not int or not 0 <= index < len(facts):
                raise ValueError("unknown_fact")
            fact = facts[index]
            rival = rivals[fact["competitor_id"]]
            if aid not in rival["answer_ids"] or not _named(quote, [rival["name"]]):
                raise ValueError("unrelated_fact")
            source = f"{rival['name']} · «{fact['quote']}» ({fact['url']})"
            if source not in observations:
                observations.append(source)
        observation = " · ".join(observations)
        if len(job_ids) != 1 or len(refs) > 120 or len(observation) > 4000:
            raise ValueError("invalid_action_scope")
        result.append(
            {
                "observation": observation,
                "target_url": offer["url"],
                "action": action,
                "answer_ids": refs,
            }
        )
    return result
