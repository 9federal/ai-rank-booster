"""Step 9. Assemble one comparison per competitor from verified page excerpts."""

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


def _sources(competitor: dict, page: dict | None) -> list[dict]:
    if not competitor["url"] or not page or page["status"] != "ok":
        return []
    if page["url"] != competitor["url"]:
        raise ValueError("competitor_url_mismatch")
    if not (page["text"] or "").strip():
        return []

    host = urlsplit(page["url"]).hostname
    sources = []
    for source in [page, *page.get("related_pages", [])]:
        if source["status"] != "ok" or not (source["text"] or "").strip():
            continue
        address = source.get("final_url", source["url"])
        url = urlsplit(address)
        if (
            url.scheme != "https"
            or not host
            or url.hostname != host
            or url.username is not None
            or url.port not in (None, 443)
        ):
            raise ValueError("invalid_comparison_source")
        sources.append({"url": address, "text": source["text"]})
    return sources


def _contains(text: str, excerpt: str) -> bool:
    # "8 Personen" inside "18 Personen" is not evidence for eight seats.
    return re.search(rf"(?<!\w){re.escape(excerpt)}(?!\w)", text) is not None


def _facts(result: object, sources: list[dict]) -> list[dict]:
    if (
        not isinstance(result, dict)
        or set(result) != {"items"}
        or not isinstance(result["items"], list)
    ):
        raise ValueError("invalid_comparison_result")
    evidence = []
    seen = set()
    for item in result["items"]:
        if not isinstance(item, dict) or set(item) != {
            "field",
            "page_index",
            "value",
            "quote",
        }:
            raise ValueError("invalid_comparison_fact")
        field, index = item["field"], item["page_index"]
        value, quote = item["value"], item["quote"]
        if field not in ("features", "price", "terms") or not all(
            isinstance(s, str)
            and 0 < len(s) <= 4000
            and s.strip() == s
            and "\0" not in s
            for s in (value, quote)
        ):
            raise ValueError("invalid_comparison_fact")
        if type(index) is not int or not 0 <= index < len(sources):
            raise ValueError("invalid_comparison_index")
        source = sources[index]
        if not _contains(source["text"], quote) or not _contains(quote, value):
            raise ValueError("unsupported_comparison_fact")
        if (field, value) not in seen:
            seen.add((field, value))
            evidence.append(
                {"field": field, "value": value, "url": source["url"], "quote": quote}
            )
    return evidence


def comparison(
    plan: dict, competitors: list[dict], pages: list[dict], generate: Callable
) -> list[dict]:
    """Keep unknowns explicit. Only the retrieved pages can supply comparison facts."""
    by_id = {page["competitor_id"]: page for page in pages}
    if len(by_id) != len(pages):
        raise ValueError("duplicate_competitor_page")
    criteria = list(dict.fromkeys(c for job in plan["jobs"] for c in job["criteria"]))
    rows = []
    for competitor in competitors:
        cid = competitor["id"]
        sources = _sources(competitor, by_id.get(cid))
        evidence = []
        if sources:
            payload = {
                "product": plan["offer"]["product"],
                "market": plan["offer"]["market"],
                "criteria": criteria,
                "competitor": competitor["name"],
                "pages": sources,
            }
            # Leave room for the integration's wrapper. Never cut a page mid-offer.
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            if len((_TASK + data).encode()) + 512 > 160_000:
                raise ValueError("analysis_input_limit")
            evidence = _facts(generate(_TASK, payload), sources)

        rows.append(_summary(cid, evidence))
    return rows


def _summary(cid: str, evidence: list[dict]) -> dict:
    values = {"features": [], "price": [], "terms": []}
    for fact in evidence:
        values[fact["field"]].append(fact["value"])
    terms = "\n".join(values["terms"])
    if len(values["price"]) > 1 or len(terms) > 4000:
        raise ValueError("invalid_comparison_summary")
    return {
        "competitor_id": cid,
        "features": values["features"] or None,
        "price": values["price"][0] if values["price"] else None,
        "terms": terms or None,
        "evidence": evidence,
    }


def page_comparison(competitor: dict, text: str, items: list) -> dict:
    """The joint cloud analysis receives one page per competitor."""
    if not isinstance(items, list) or any(
        not isinstance(item, dict) or set(item) != {"field", "value", "quote"}
        for item in items
    ):
        raise ValueError("invalid_comparison_fact")
    sources = [{"url": competitor["url"], "text": text}] if text else []
    raw = {"items": [dict(item, page_index=0) for item in items]}
    evidence = _facts(raw, sources)
    if len(evidence) != len(items):
        raise ValueError("duplicate_comparison_fact")
    return _summary(competitor["id"], evidence)
