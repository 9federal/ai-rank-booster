"""Research GEO batches. See https://docs.olostep.com/examples/geo.

Only the research coordinator can authorize a batch. All HTTP requests use
the existing fixed-origin, bounded Olostep transport with no automatic retries.
"""

from urllib.parse import quote

from infrastructure.ai_queries import (
    ProviderPaused,
    normalize_answer,
    validate_attempt,
    validate_question,
)
from infrastructure.integrations import olostep

ENGINES = {
    **olostep._ENGINES,
    "perplexity": ("@olostep/perplexity-results", "https://www.perplexity.ai/", 3),
    "gemini": ("@olostep/gemini-results", "https://gemini.google.com/", 3),
    "google_ai_mode": (
        "@olostep/google-aimode-results",
        "https://www.google.com/aimode",
        3,
    ),
    "microsoft_copilot": (
        "@olostep/microsoft-copilot-results",
        "https://copilot.microsoft.com/chats",
        3,
    ),
}
PROVIDERS = tuple(ENGINES)
MAX_BATCH = 96


def promotional_balance(key: str, expiry: int) -> int:
    """Use only the verified promotional lot. Exclude non-expiring credits."""
    info = olostep._request(key, olostep._BALANCE)
    plan = info.get("active_subscription")
    lots = info.get("breakdown")
    if (
        not isinstance(plan, dict)
        or plan.get("id") != "SUB_BASE"
        or info.get("allow_usage") is not True
        or type(info.get("credits")) is not int
        or not isinstance(lots, list)
    ):
        raise ProviderPaused("billing_unverified")
    amounts = [
        lot.get("remaining_units")
        for lot in lots
        if isinstance(lot, dict)
        and lot.get("expiry_date") == expiry
        and lot.get("allocated_units") == 1_000_000
    ]
    if (
        len(amounts) != 1
        or type(amounts[0]) is not int
        or not 0 <= amounts[0] <= min(1_000_000, info["credits"])
    ):
        raise ProviderPaused("promotion_unverified")
    return amounts[0]


def prepare(provider: str, country: str, items: olostep.Items) -> dict:
    if provider not in ENGINES or not 1 <= len(items) <= MAX_BATCH:
        raise ValueError("invalid_batch")
    if not (
        len(country) == 2
        and country.isascii()
        and country.isalpha()
        and country.isupper()
    ):
        raise ValueError("invalid_country")
    parser, endpoint, _ = ENGINES[provider]
    ids, questions, texts = set(), set(), set()
    rows = []
    for attempt, text in items:
        identity = validate_attempt(attempt, providers=PROVIDERS)
        validate_question(text)
        if (
            identity["provider"] != provider
            or identity["repeat"] != items[0][0]["repeat"]
            or identity["repeat"] > 2
            or identity["question_id"] in questions
            or identity["id"] in ids
            or text in texts
        ):
            raise ValueError("invalid_batch_items")
        ids.add(identity["id"])
        questions.add(identity["question_id"])
        texts.add(text)
        rows.append(
            {"custom_id": identity["id"], "url": f"{endpoint}?q={quote(text, safe='')}"}
        )
    return {
        "parser": {"id": parser},
        "country": country,
        "items": rows,
        "webhook": False,
    }


def dispatch(key: str, payload: dict) -> str:
    """Single POST. Caller has already committed the intent to disk."""
    return olostep._remote_id(
        olostep._request(key, olostep._BATCHES, payload).get("id")
    )


def _parse(attempt: dict, question: str, data: dict) -> dict:
    provider = attempt["provider"]
    if provider in olostep._ENGINES:
        return olostep._parse(attempt, question, data)
    if "prompt" in data and data["prompt"] != question:
        raise ProviderPaused("batch_mismatch")
    endpoint = ENGINES[provider][1]
    if "url" in data:
        # Gemini and Perplexity return a conversation URL instead of the
        # submitted URL. Require an exact prompt and a matching engine host.
        path = {"perplexity": "search/", "gemini": "app/"}.get(provider)
        url = data["url"]
        if path and isinstance(url, str) and url.startswith(endpoint + path):
            if data.get("prompt") != question:
                raise ProviderPaused("batch_mismatch")
        else:
            olostep._check_url(url, provider, question, endpoint=endpoint)
    if data.get("error"):
        return {"status": "error", "error_code": "parser_failed"}
    text = data.get("answer_markdown")
    if not isinstance(text, str) or not text.strip():
        return {"status": "error", "error_code": "empty_answer"}
    sources = data.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(s, dict) for s in sources):
        raise ValueError("invalid_sources")
    if provider in ("google_ai_mode", "microsoft_copilot"):
        sources = [s for s in sources if s.get("cited") is True]
    if provider == "gemini" and data.get("links_attached") is False:
        sources = []
    refs = [{**s, "title": s.get("title") or s.get("label")} for s in sources]
    return {
        "status": "ok",
        "text": text,
        "sources": olostep._citations({"sources": refs}, provider),
    }


def lookup(key: str, batch_id: str, provider: str, country: str, items: olostep.Items):
    """Return a verified item mapping, {} for a failed batch or None if pending."""
    parser, endpoint, _ = ENGINES[provider]
    info = olostep._request(key, f"{olostep._BATCHES}/{olostep._remote_id(batch_id)}")
    parsers = [info[k] for k in ("parser", "batch_parser") if k in info]
    if (
        info.get("id") != batch_id
        or not parsers
        or any(p != parser for p in parsers)
        or any(info.get(k, country) != country for k in ("country", "batch_country"))
        or info.get("total_urls") != len(items)
    ):
        raise ProviderPaused("batch_mismatch")
    if info.get("status") == "in_progress":
        return None
    if info.get("status") == "failed":
        return {}
    if info.get("status") != "completed":
        raise ProviderPaused("invalid_response")
    expected = {attempt["id"]: (attempt, text) for attempt, text in items}
    return olostep._load_items(
        key, provider, batch_id, expected, None, endpoint=endpoint
    )


def retrieve(
    key: str, attempt: dict, question: str, mapping: dict
) -> tuple[dict, str | None]:
    """Retain the original parser JSON privately even for malformed observations."""
    rid = mapping.get(attempt["id"])
    raw = None
    if rid is None:
        result = {
            "status": "error",
            "error_code": "item_failed" if mapping else "batch_failed",
        }
    else:
        response = olostep._request(
            key, f"/v1/retrieve?retrieve_id={olostep._remote_id(rid)}&formats=json"
        )
        raw = response.get("json_content")
        if response.get("size_exceeded") or not isinstance(raw, str):
            raise ProviderPaused("invalid_response")
        data = olostep._json_object(raw)
        try:
            result = _parse(attempt, question, data)
        except ValueError:
            result = {"status": "error", "error_code": "invalid_sources"}
    try:
        answer = normalize_answer(attempt, result, providers=PROVIDERS)
    except ValueError:
        answer = normalize_answer(
            attempt,
            {"status": "error", "error_code": "invalid_answer"},
            providers=PROVIDERS,
        )
    return answer, raw
