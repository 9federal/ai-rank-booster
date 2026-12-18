"""Export schemas, run a fictional audit or validate a complete GeoLab v1 JSON offline."""

import argparse
import json
import re
import sys
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from infrastructure.ai_queries import normalize_answer, validate_attempt
from infrastructure.answer_storage import freeze_attempts
from infrastructure.database import Store

from . import contracts, planning, sample
from .runner import DEFAULT_CONFIG, Services, Worker


class Page(contracts.Record):
    url: contracts.URL
    status: Literal["ok", "error"]
    text: str | None
    error_code: str | None = None


class CompetitorPage(Page):
    competitor_id: contracts.Id


class Audit(contracts.Record):
    """The compact v1 example can omit the root URL and explicit schedule."""

    schema_version: int = Field(ge=1, le=1)
    audit_id: contracts.Id
    mode: Literal["fixture", "manual"]
    status: Literal["done", "partial"]
    url: contracts.URL | None = None
    page: Page
    config: dict
    plan: dict
    attempts: list[dict] = Field(default_factory=list)
    answers: list[dict]
    competitors: list[dict]
    pages: list[CompetitorPage]
    report: dict


class InvalidAudit(ValueError):
    """An input-independent field path and diagnostic code suitable for stderr."""


def _check(path, validator, *args):
    try:
        return validator(*args)
    except ValidationError as exc:
        issue = exc.errors(
            include_input=False, include_context=False, include_url=False
        )[0]
        for field in issue["loc"]:
            path += f"[{field}]" if isinstance(field, int) else f".{field}"
        raise InvalidAudit(f"{path} - {issue['type']}") from None
    except ValueError as exc:
        # URL and codec errors can quote parts of the input. Only surface short codes.
        code = str(exc)
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code):
            code = "invalid_value"
        raise InvalidAudit(f"{path} - {code}") from None


def _key(row):
    return row["question_id"], row["provider"], row["repeat"]


def _identities(section, rows, schedule):
    """Validate the matrix independently of ordering and of the worker's ID format."""
    remaining = {_key(row) for row in schedule}
    by_id = {}
    for index, row in enumerate(rows):
        path = f"{section}[{index}]"
        attempt = _check(path, validate_attempt, row)
        if attempt["id"] in by_id:
            raise InvalidAudit(f"{path}.id - duplicate_id")
        if _key(attempt) not in remaining:
            raise InvalidAudit(f"{path} - duplicate_or_unplanned_attempt")
        remaining.remove(_key(attempt))
        by_id[attempt["id"]] = attempt
    if remaining:
        raise InvalidAudit(f"{section} - missing_attempts")
    return by_id


def _check_page(path, page):
    if page.status == "ok":
        if not page.text or not page.text.strip() or page.error_code is not None:
            raise InvalidAudit(f"{path} - invalid_page_content")
    elif page.text is not None or not page.error_code or not page.error_code.strip():
        raise InvalidAudit(f"{path} - invalid_page_error")


def validate_audit(value: object) -> dict:
    """Return a normalized v1 handoff without importing any worker or storage state."""
    audit = _check("audit", Audit.model_validate, value)
    _check_page("page", audit.page)
    if audit.page.status != "ok":
        raise InvalidAudit("page.status - unavailable_client_page")
    if "url" in audit.model_fields_set and audit.url != audit.page.url:
        raise InvalidAudit("url - page_url_mismatch")
    plan = _check(
        "plan",
        contracts.validate_plan,
        audit.plan,
        audit.page.url,
        {"text": audit.page.text},
    )
    if audit.config.keys() - {"depth"} != {"providers", "repeats"}:
        raise InvalidAudit("config - expected_providers_and_repeats")
    if "depth" in audit.config and type(audit.config["depth"]) is not int:
        raise InvalidAudit("config - depth_mismatch")
    schedule = _check(
        "config",
        lambda: planning.validate_scope(plan, audit.config),
    )
    identities = _identities("answers", audit.answers, schedule)
    if (
        "attempts" in audit.model_fields_set
        and _identities("attempts", audit.attempts, schedule) != identities
    ):
        raise InvalidAudit("attempts - answer_id_mismatch")
    # Never restore a submitted journal or provider receipts. Verify the frozen
    # text against the plan, and reconstruct it for identity-only v1 exports.
    source = (
        audit.attempts if "attempts" in audit.model_fields_set else identities.values()
    )
    by_key = {_key(row): row for row in source}
    attempts = _check(
        "attempts",
        freeze_attempts,
        plan["questions"],
        [by_key[_key(row)] for row in schedule],
    )
    answers = []
    for i, row in enumerate(audit.answers):
        answer = _check(f"answers[{i}]", normalize_answer, identities[row["id"]], row)
        if "origin" in row:
            if row["origin"] == "grok_api" and (
                row["provider"] != "grok" or audit.mode != "manual"
            ):
                raise InvalidAudit(f"answers[{i}].origin - invalid_origin")
            if row["origin"] not in ("manual", "olostep", "fixture", "grok_api"):
                raise InvalidAudit(f"answers[{i}].origin - invalid_origin")
            if audit.mode == "manual" and row["origin"] == "fixture":
                raise InvalidAudit(f"answers[{i}].origin - simulated_observation")
            answer["origin"] = row["origin"]
        answers.append(answer)
    if not any(row["status"] == "ok" for row in answers):
        raise InvalidAudit("answers - no_usable_answers")
    rivals = _check(
        "competitors",
        contracts.validate_competitors,
        audit.competitors,
        answers,
        plan["offer"]["brand"],
        contracts.client_aliases(plan),
    )
    targets = {row["id"]: row["url"] for row in rivals if row["url"]}
    for i, page in enumerate(audit.pages):
        if targets.pop(page.competitor_id, None) != page.url:
            raise InvalidAudit(f"pages[{i}] - competitor_page_mismatch")
        _check_page(f"pages[{i}]", page)
    if targets:
        raise InvalidAudit("pages - missing_competitor_pages")
    partial = (
        any(answer["status"] != "ok" for answer in answers)
        or any(page.status != "ok" for page in audit.pages)
        or any(not rival["url"] for rival in rivals)
    )
    if partial != (audit.status == "partial"):
        raise InvalidAudit("status - coverage_mismatch")
    pages = [page.model_dump(mode="json", exclude_unset=True) for page in audit.pages]
    report = _check(
        "report",
        contracts.validate_report,
        audit.report,
        {
            "plan": plan,
            "competitors": rivals,
            "answers": answers,
            "attempts": attempts,
            "pages": pages,
        },
    )
    return {
        "schema_version": audit.schema_version,
        "audit_id": audit.audit_id,
        "url": audit.page.url,
        "mode": audit.mode,
        "status": audit.status,
        "config": dict(audit.config),
        "page": audit.page.model_dump(mode="json", exclude_unset=True),
        "plan": plan,
        "attempts": attempts,
        "answers": answers,
        "competitors": rivals,
        "pages": pages,
        "report": report,
    }


def example(fixture=sample) -> dict:
    with closing(Store(":memory:")) as store:
        row = store.create("contract-example", fixture.URL, DEFAULT_CONFIG, "fixture")
        Worker(store, Services(fixture=fixture)).run_once()
        result = store.get(row["audit_id"])
    validate_audit(result)
    return result


def schemas() -> dict:
    return {
        "plan": contracts.Plan.model_json_schema(),
        "competitors": contracts.COMPETITORS.json_schema(),
        "report": contracts.Report.model_json_schema(),
    }


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidAudit("input - duplicate_json_key")
    return result


def _read(path):
    try:
        text = (
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        value = json.loads(text, object_pairs_hook=_unique_object)
        # Match the HTTP boundary even for extension fields destined for PostgreSQL.
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if b"\\u0000" in encoded:
            raise InvalidAudit("input - invalid_json_value")
        return value
    except InvalidAudit:
        raise
    except OSError:
        raise InvalidAudit("input - cannot_read_file") from None
    except json.JSONDecodeError as exc:
        raise InvalidAudit(
            f"input - invalid_json at line {exc.lineno}, column {exc.colno}"
        ) from None
    except (ValueError, RecursionError):
        raise InvalidAudit("input - invalid_json_value") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--schema", action="store_true", help="print the three JSON Schemas"
    )
    group.add_argument(
        "--planning-schema",
        action="store_true",
        help="print the combined step 3–5 input schema",
    )
    group.add_argument(
        "--example", action="store_true", help="print a fresh, in-memory fixture"
    )
    group.add_argument(
        "--input",
        metavar="PATH",
        help="check a full audit from a file or '-' for stdin",
    )
    args = parser.parse_args(argv)
    try:
        if args.planning_schema:
            from .planning import CombinedPlan

            schema = CombinedPlan.model_json_schema()
            schema["required"].remove("url")
            print(json.dumps(schema, ensure_ascii=False, indent=2))
        elif args.input is not None:
            validate_audit(_read(args.input))
            print("OK (GeoLab v1)")
        else:
            print(
                json.dumps(
                    schemas() if args.schema else example(),
                    ensure_ascii=False,
                    indent=2,
                )
            )
    except InvalidAudit as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
