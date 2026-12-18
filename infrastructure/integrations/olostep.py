"""Operator-initiated GEO batches. No SDK, automatic polling, retries or redirects.

The worker owns authorization, credit reservations and the (provider, repeat)
dispatch lock. Save each returned batch ID before trying another submission.
Sources: https://docs.olostep.com/examples/geo and /features/batches.
"""

import http.client
import json
import re
import ssl
import time
from collections.abc import Callable
from contextlib import contextmanager
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import certifi

from infrastructure.ai_queries import (
    MAX_QUESTIONS,
    ProviderPaused,
    normalize_answer,
    validate_attempt,
    validate_question,
)

_ENGINES = {
    "chatgpt_search": ("@olostep/chatgpt-results", "https://chatgpt.com/", 5),
    "google_ai_overviews": (
        "@olostep/google-ai-overview-results",
        "https://www.google.com/search",
        3,
    ),
}
_REMOTE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MAX_BYTES = 2 * 1024 * 1024
# A GEO retrieval can include an entire search trace in addition to the
# answer. Allow the provider's 6 MB inline result plus the JSON envelope.
_MAX_RETRIEVE_BYTES = 8 * 1024 * 1024
_BATCHES = "/v1/batches"
_BALANCE = "/user/credits/info"
Items = list[tuple[dict, str]]
Guard = Callable[[], None] | None


class SubmissionBlocked(ProviderPaused):
    """The batch POST was never attempted. Manual capture is still safe."""


def credits(provider: str, count: int) -> int:
    """Estimate the GEO item cost before reservation, including all repeats."""
    if not isinstance(provider, str) or provider not in _ENGINES:
        raise ValueError("unsupported_provider")
    if type(count) is not int or count < 0:
        raise ValueError("invalid_count")
    return count * _ENGINES[provider][2]


def _request(
    api_key: str,
    path: str,
    payload: dict | None = None,
    *,
    before_request: Guard = None,
) -> dict:
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,512}", api_key):
        raise ProviderPaused("unauthorized")
    if payload is not None and path != _BATCHES:
        raise ValueError("invalid_destination")
    if (
        payload is None
        and path != _BALANCE
        and not path.startswith(_BATCHES + "/")
        and not path.startswith("/v1/retrieve?")
    ):
        raise ValueError("invalid_destination")
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    # Keep the bearer token on this exact origin. http.client ignores proxy
    # environment variables and does not follow a Location response header.
    connection = None
    try:
        # A GEO payload includes the original provider trace. Fetching it can
        # take longer than a status lookup, particularly on the first read.
        retrieving = path.startswith("/v1/retrieve?")
        limit = _MAX_RETRIEVE_BYTES if retrieving else _MAX_BYTES
        connection = http.client.HTTPSConnection(
            "api.olostep.com",
            timeout=30 if retrieving else 10,
            context=ssl.create_default_context(cafile=certifi.where()),
        )
        if before_request is not None:
            before_request()
        deadline = time.monotonic() + (45 if retrieving else 15)
        connection.request("POST" if body else "GET", path, body=body, headers=headers)
        with connection.getresponse() as response:
            if response.status != 200:
                errors = {
                    401: "unauthorized",
                    403: "unauthorized",
                    429: "rate_limited",
                    402: "unauthorized" if path == _BALANCE else "quota_exceeded",
                }
                raise ProviderPaused(errors.get(response.status, "provider_error"))
            raw = bytearray()
            while chunk := response.read1(65536):
                raw.extend(chunk)
                if len(raw) > limit:
                    raise ProviderPaused("invalid_response")
                if time.monotonic() > deadline:
                    raise ProviderPaused("timeout")
            return _json_object(raw)
    except TimeoutError:
        raise ProviderPaused("timeout") from None
    except (OSError, http.client.HTTPException):
        raise ProviderPaused("network_error") from None
    finally:
        if connection is not None:
            connection.close()


def _json_object(raw: bytes | bytearray | str) -> dict:
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise ProviderPaused("invalid_response") from None
    if not isinstance(obj, dict):
        raise ProviderPaused("invalid_response")
    return obj


def _remote_id(value: object) -> str:
    if not isinstance(value, str) or not _REMOTE_ID.fullmatch(value):
        raise ProviderPaused("invalid_response")
    return value


def _prepare(provider: str, items: Items) -> dict[str, tuple[dict, str]]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_QUESTIONS:
        raise ValueError("invalid_batch_size")
    credits(provider, len(items))
    expected = {}
    seen_ids, seen_texts, repeats = set(), set(), set()
    for attempt, text in items:
        identity = validate_attempt(attempt)
        validate_question(text)
        repeats.add(identity["repeat"])
        if (
            identity["provider"] != provider
            or len(repeats) != 1
            or identity["id"] in expected
            or identity["question_id"] in seen_ids
            or text in seen_texts
        ):
            raise ValueError("invalid_batch_items")
        seen_ids.add(identity["question_id"])
        seen_texts.add(text)
        expected[identity["id"]] = (identity, text)
    return expected


def submit(
    api_key: str,
    provider: str,
    items: Items,
    *,
    country: str | None = None,
    minimum_credits: int = 0,
    before_request: Guard = None,
) -> str:
    """Submit one pre-reserved provider/repeat group once. Never send the offer."""
    expected = _prepare(provider, items)
    if type(minimum_credits) is not int or minimum_credits < 0:
        raise ValueError("invalid_minimum_credits")
    required = max(minimum_credits, credits(provider, len(expected)))
    parser, endpoint, _ = _ENGINES[provider]
    payload = {
        "parser": {"id": parser},
        "webhook": False,
        "items": [
            {"custom_id": key, "url": f"{endpoint}?q={quote(question, safe='')}"}
            for key, (_, question) in expected.items()
        ],
    }
    if country is not None:
        if not isinstance(country, str) or not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("invalid_country")
        payload["country"] = country

    # This endpoint reports plan and credit balance. The operator must also
    # verify no payment method or auto-refill before enabling live dispatch.
    dispatched = False

    def before_post():
        nonlocal dispatched
        if before_request is not None:
            before_request()
        # From here onward even a timeout might mean the batch was created.
        dispatched = True

    try:
        info = _request(api_key, _BALANCE, before_request=before_request)
        plan = info.get("active_subscription")
        if not isinstance(plan, dict) or plan.get("id") != "SUB_BASE":
            raise ProviderPaused("billing_unverified")
        balance = info.get("credits")
        if (
            info.get("allow_usage") is not True
            or type(balance) is not int
            or balance < required
        ):
            raise ProviderPaused("quota_exceeded")
        reply = _request(api_key, _BATCHES, payload, before_request=before_post)
        return _remote_id(reply.get("id"))
    except ProviderPaused as exc:
        if dispatched:
            raise
        raise SubmissionBlocked(exc.code) from None


def _check_url(value: str, provider: str, question: str, *, endpoint=None) -> None:
    """Check that the batch row belongs to this provider and exact question."""
    endpoint = urlsplit(endpoint or _ENGINES[provider][1])
    try:
        actual = urlsplit(value) if isinstance(value, str) else None
        if (
            not actual
            or actual.scheme != "https"
            or actual.netloc != endpoint.netloc
            or actual.path != endpoint.path
            or parse_qs(actual.query, keep_blank_values=True, max_num_fields=64).get(
                "q"
            )
            != [question]
        ):
            raise ProviderPaused("batch_mismatch")
    except ValueError:
        raise ProviderPaused("batch_mismatch") from None


def _load_items(
    api_key,
    provider,
    batch_id,
    expected,
    before_request,
    *,
    endpoint=None,
    completed_only=False,
):
    """Bind by custom_id, never by row position, URL alone, or answer order."""
    by_id, retrieved = {}, set()
    for status in ("completed", "failed"):
        cursor = None
        while True:
            params = {"status": status}
            if cursor is not None:
                params["cursor"] = cursor
            path = f"{_BATCHES}/{batch_id}/items?{urlencode(params)}"
            page = _request(api_key, path, before_request=before_request)
            rows = page.get("items")
            # Live GEO lists identify the batch by id. Older lists use
            # batch_id. Never let a matching field override a conflicting ID.
            identifiers = [page[k] for k in ("batch_id", "id") if k in page]
            if any(value != batch_id for value in identifiers):
                raise ProviderPaused("batch_mismatch")
            # Only terminal listings are guaranteed. An optional early probe
            # can precede publication of the list. Never consume provisional rows.
            if completed_only and (page.get("status") == "in_progress" or not rows):
                return {}
            if (
                not identifiers
                or page.get("status") != status
                or not isinstance(rows, list)
                or len(rows) > len(expected)
            ):
                raise ProviderPaused("batch_mismatch")
            for row in rows:
                key = row.get("custom_id") if isinstance(row, dict) else None
                if not isinstance(key, str) or key not in expected or key in by_id:
                    raise ProviderPaused("batch_mismatch")
                _check_url(
                    row.get("url"), provider, expected[key][1], endpoint=endpoint
                )
                rid = None
                if status == "completed":
                    rid = _remote_id(row.get("retrieve_id"))
                    if rid in retrieved:
                        raise ProviderPaused("batch_mismatch")
                    retrieved.add(rid)
                by_id[key] = rid
            cursor = page.get("cursor")
            if cursor is None:
                break
            if not rows or type(cursor) is not int or cursor < 0:
                raise ProviderPaused("invalid_response")
        if completed_only or len(by_id) == len(expected):
            return by_id
    raise ProviderPaused("batch_mismatch")


def _citations(payload: dict, provider: str) -> list[dict]:
    sources = payload.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(s, dict) for s in sources):
        raise ValueError("invalid_sources")
    if provider == "chatgpt_search":
        # The sources drawer also includes pages the model considered but did
        # not cite. Never include these, search traces, product cards, or ads.
        inline = payload.get("inline_references", [])
        if not isinstance(inline, list) or not all(isinstance(s, dict) for s in inline):
            raise ValueError("invalid_sources")
        sources = inline + [s for s in sources if s.get("cited") is True]
    citations = {}
    for source in sources:
        if source.get("cited", True) is not True:
            continue
        url = source.get("url")
        if not isinstance(url, str):
            raise ValueError("invalid_sources")  # noqa: TRY004 - isolate malformed citations to their item
        title = source.get("title") or source.get("text") or ""
        citations.setdefault(url, {"url": url, "title": title})
    return list(citations.values())


def _parse(attempt: dict, question: str, data: dict) -> dict:
    provider = attempt["provider"]
    if "url" in data:
        _check_url(data["url"], provider, question)
    if "prompt" in data and data["prompt"] != question:
        raise ProviderPaused("batch_mismatch")
    text = data.get("answer_markdown")
    if data.get("error"):
        return {"status": "error", "error_code": "parser_failed"}
    if not isinstance(text, str) or not text.strip():
        # Require evidence that a Google results page loaded. Empty parser
        # output, transport failure, or an incomplete payload cannot prove this.
        organic = data.get("organic_results")
        if (
            provider == "google_ai_overviews"
            and text == ""
            and data.get("text_blocks") == []
            and data.get("sources") == []
            and isinstance(organic, list)
            and any(isinstance(row, dict) and row.get("link") for row in organic)
        ):
            return {"status": "no_overview"}
        return {"status": "error", "error_code": "empty_answer"}
    result = {"status": "ok", "text": text, "sources": _citations(data, provider)}
    if provider == "chatgpt_search":
        trace = data.get("network_search_calls")
        triggered = isinstance(trace, dict) and trace.get("search_triggered") is True
        if data.get("web_searched", triggered) is not True:
            result.update(status="error", error_code="search_unconfirmed")
    return result


def _failure(attempt, status):
    code = "batch_failed" if status == "failed" else "item_failed"
    return normalize_answer(attempt, {"status": "error", "error_code": code})


def _retrieve_answer(api_key, rid, attempt, question, before_request):
    """Isolate bad content after validating the receipt and item mapping."""
    try:
        item = _request(
            api_key,
            f"/v1/retrieve?retrieve_id={rid}&formats=json",
            before_request=before_request,
        )
        if item.get("size_exceeded") or item.get("success", True) is not True:
            raise ProviderPaused("invalid_response")
        data = _json_object(item.get("json_content"))
    except ProviderPaused as exc:
        # Network, authorization and worker stop conditions still suspend
        # collection. Never follow a hosted URL from the response.
        if exc.code != "invalid_response":
            raise
        return normalize_answer(
            attempt, {"status": "error", "error_code": "invalid_response"}
        )
    try:
        return normalize_answer(attempt, _parse(attempt, question, data))
    except ValueError:
        return normalize_answer(
            attempt, {"status": "error", "error_code": "invalid_answer"}
        )


def _saved_results(saved_answers, expected, retrieved, status):
    """Reconcile the worker's immutable answers with this receipt before any writes."""
    saved = {}
    for row in saved_answers:
        try:
            key = validate_attempt(row)["id"]
            if key not in expected or key in saved or row.get("origin") != "olostep":
                raise ProviderPaused("batch_mismatch")
            attempt = expected[key][0]
            answer = normalize_answer(attempt, row)
        except ValueError:
            raise ProviderPaused("batch_mismatch") from None
        # A failed item has no retrieve_id. A changed provider disposition
        # cannot safely be combined with the previously committed observation.
        # An in-progress listing may omit a previously committed result.
        # Missing rows have no final disposition until the batch terminates.
        if status != "in_progress" and retrieved.get(key) is None:
            if answer != _failure(attempt, status):
                raise ProviderPaused("batch_mismatch")
        elif answer.get("error_code") in ("batch_failed", "item_failed"):
            raise ProviderPaused("batch_mismatch")
        saved[key] = answer
    return saved


@contextmanager
def _optional_probe(pending):
    """Reject inconsistent early items and defer to a terminal listing.

    Only the item GETs after an authenticated, verified in-progress receipt
    are optional. Never downgrade a receipt conflict or a storage failure.
    """
    try:
        yield
    except ProviderPaused as exc:
        if pending and exc.code in {"batch_mismatch", "invalid_response"}:
            raise ProviderPaused("partial_unavailable") from None
        raise


def collect(
    api_key: str,
    provider: str,
    batch_id: str,
    items: Items,
    *,
    on_answer: Callable[[dict], None] | None = None,
    before_request: Guard = None,
    saved_answers: tuple[dict, ...] = (),
    allow_partial: bool = False,
) -> list[dict] | None:
    """One read-only check. The callback receives only newly collected results.

    Pass all original items and only answers stored for this receipt. Return
    the complete ordered result, including saved answers, or None if pending.
    Explicitly enable allow_partial to checkpoint completed results while
    waiting. Pending lists never establish a failure or complete the batch.
    """
    expected = _prepare(provider, items)
    info = _request(
        api_key, f"{_BATCHES}/{_remote_id(batch_id)}", before_request=before_request
    )
    parsers = [info[k] for k in ("parser", "batch_parser") if k in info]
    if (
        info.get("id") != batch_id
        or not parsers
        or any(parser != _ENGINES[provider][0] for parser in parsers)
        or type(info.get("total_urls")) is not int
        or info.get("total_urls") != len(expected)
    ):
        raise ProviderPaused("batch_mismatch")
    status = info.get("status")
    pending = status == "in_progress"
    if pending and (allow_partial is not True or info.get("completed_urls") == 0):
        return None
    if status not in ("completed", "failed", "in_progress"):
        raise ProviderPaused("invalid_response")
    retrieved = {}
    if status == "completed" or pending:
        with _optional_probe(pending):
            retrieved = _load_items(
                api_key,
                provider,
                batch_id,
                expected,
                before_request,
                completed_only=pending,
            )
    saved = _saved_results(saved_answers, expected, retrieved, status)
    answers = []
    for key, (attempt, question) in expected.items():
        if key in saved:
            answers.append(saved[key])
            continue
        rid = retrieved.get(key)
        if rid is None:
            if pending:
                continue
            answer = _failure(attempt, status)
        else:
            with _optional_probe(pending):
                answer = _retrieve_answer(
                    api_key, rid, attempt, question, before_request
                )
            if pending and answer["status"] == "error":
                continue
        if on_answer is not None:
            on_answer(answer)
        answers.append(answer)
    return None if pending else answers
