"""One independent Grok API web search per reserved buyer question.

The operator verifies the API credit grant and disabled paid billing separately
from Grok Build. The worker owns the reservation and the dispatch checkpoint.
See https://docs.grok.com/developers/tools/web-search and /tools/citations.
"""

import http.client
import json
import re
import ssl
import time
from collections.abc import Callable

import certifi

from infrastructure.ai_queries import (
    MAX_TITLE_LENGTH,
    ProviderPaused,
    validate_question,
)
from infrastructure.url_intake import MAX_URL, normalize_url

MODEL = "grok-4.7"
_MAX_BYTES = 2 * 1024 * 1024
_TIMEOUT = 45


class SubmissionBlocked(ProviderPaused):
    """The POST never started. An operator can still capture this answer."""


def _objects(value):
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ProviderPaused("invalid_response")
    return value


def _citations(block):
    # Unpositioned annotations and the top-level citations list may include
    # pages the model read but never referenced in its answer.
    for annotation in _objects(block.get("annotations", [])):
        if annotation.get("type") != "url_citation":
            continue
        start, end = annotation.get("start_index"), annotation.get("end_index")
        url = annotation.get("url")
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(block["text"])
            or end - start > MAX_URL + 20
            or not isinstance(url, str)
        ):
            continue
        inline = re.fullmatch(r"\[\[[1-9][0-9]*\]\]\((.+)\)", block["text"][start:end])
        if inline is None or inline[1] != url:
            continue
        try:
            normalize_url(url)
        except ValueError:
            continue
        title = annotation.get("title")
        if not isinstance(title, str) or len(title) > MAX_TITLE_LENGTH:
            title = ""
        yield {"url": url, "title": title}


def _parse(data):
    if not isinstance(data, dict) or data.get("error") is not None:
        raise ProviderPaused("invalid_response")
    if data.get("status") == "incomplete":
        return {"status": "error", "error_code": "incomplete_answer"}
    if data.get("status") != "completed":
        raise ProviderPaused("invalid_response")
    searched = False
    parts, sources = [], {}
    for item in _objects(data.get("output")):
        if item.get("type") == "web_search_call":
            searched |= item.get("status") == "completed"
        if item.get("type") != "message" or item.get("role") != "assistant":
            continue
        if item.get("status") != "completed":
            return {"status": "error", "error_code": "incomplete_answer"}
        for block in _objects(item.get("content")):
            if block.get("type") != "output_text":
                continue
            if not isinstance(block.get("text"), str):
                raise ProviderPaused("invalid_response")
            parts.append(block["text"])
            for source in _citations(block):
                sources.setdefault(source["url"], source)
    text = "".join(parts)
    if not text.strip():
        return {"status": "error", "error_code": "empty_answer"}
    answer = {"status": "ok", "text": text, "sources": list(sources.values())}
    if not searched:
        answer.update(status="error", error_code="search_unconfirmed")
    return answer


def _read(response, deadline):
    if response.status != 200:
        errors = {
            401: "unauthorized",
            402: "quota_exceeded",
            403: "unauthorized",
            429: "rate_limited",
        }
        raise ProviderPaused(errors.get(response.status, "provider_error"))
    raw = bytearray()
    while True:
        chunk = response.read1(65536)
        if time.monotonic() > deadline:
            raise ProviderPaused("timeout")
        if not chunk:
            break
        raw.extend(chunk)
        if len(raw) > _MAX_BYTES:
            raise ProviderPaused("invalid_response")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ProviderPaused("invalid_response") from None


def ask(
    api_key: str,
    question: str,
    *,
    verified_until: int = 0,
    before_request: Callable[[], None] | None = None,
) -> dict:
    """Return a result for run_attempt. Never redirect, follow up or retry."""
    validate_question(question)
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,512}", api_key):
        raise SubmissionBlocked("unauthorized")
    if type(verified_until) is not int or verified_until <= time.time():
        raise SubmissionBlocked("billing_unverified")
    payload = {
        "model": MODEL,
        "input": [{"role": "user", "content": question}],
        "tools": [{"type": "web_search"}],
        "max_turns": 2,
        "parallel_tool_calls": False,
        "max_output_tokens": 2048,
        "store": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    connection = None
    try:
        connection = http.client.HTTPSConnection(
            "api.grok.com",
            timeout=_TIMEOUT,
            context=ssl.create_default_context(cafile=certifi.where()),
        )
        try:
            if before_request is not None:
                before_request()
        except ProviderPaused as exc:
            raise SubmissionBlocked(exc.code) from None
        if verified_until <= time.time():
            raise SubmissionBlocked("billing_unverified")
        deadline = time.monotonic() + _TIMEOUT
        connection.request(
            "POST", "/v1/responses", body=json.dumps(payload).encode(), headers=headers
        )
        with connection.getresponse() as response:
            answer = _parse(_read(response, deadline))
        if api_key in answer.get("text", "") or any(
            api_key in source["title"] for source in answer.get("sources", [])
        ):
            raise ProviderPaused("invalid_response")
        return answer
    except TimeoutError:
        raise ProviderPaused("timeout") from None
    except (OSError, http.client.HTTPException):
        raise ProviderPaused("network_error") from None
    finally:
        if connection is not None:
            connection.close()
