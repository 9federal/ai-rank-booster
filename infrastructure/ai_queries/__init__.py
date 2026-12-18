"""Stage 6. Plan independent attempts and validate observations for stage 7."""

import re
from collections.abc import Callable

from infrastructure.url_intake import normalize_url

PROVIDERS = ("chatgpt_search", "grok", "google_ai_overviews")
MAX_QUESTIONS = 24
MAX_REPEATS = 5
MAX_ATTEMPTS = 120
MAX_QUESTION_LENGTH = 2_000
MAX_ANSWER_LENGTH = 64_000
MAX_SOURCES = 64
MAX_TITLE_LENGTH = 512
_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,47}")


class ProviderPaused(Exception):
    """Suspend dispatch. The caller must not replay a possibly billed operation."""

    def __init__(self, code: str):
        self.code = (
            code
            if isinstance(code, str) and _CODE.fullmatch(code)
            else "provider_error"
        )
        super().__init__(self.code)


def _text(value: object, limit: int, *, required: bool = True) -> str:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\x00" in value
        or (required and not value.strip())
    ):
        raise ValueError("invalid_text")
    # Reject unpaired JSON surrogates before database or HTTP encoding.
    value.encode("utf-8")
    return value


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid_id")
    return value


def validate_attempt(attempt: dict, *, providers: tuple[str, ...] = PROVIDERS) -> dict:
    """Copy only server-controlled identity fields into an answer."""
    if not isinstance(attempt, dict) or attempt.get("provider") not in providers:
        raise ValueError("invalid_provider")
    repeat = attempt.get("repeat")
    if type(repeat) is not int or not 1 <= repeat <= MAX_REPEATS:
        raise ValueError("invalid_repeat")
    return {
        "id": _identifier(attempt.get("id")),
        "question_id": _identifier(attempt.get("question_id")),
        "provider": attempt["provider"],
        "repeat": repeat,
    }


def validate_question(text: str) -> str:
    return _text(text, MAX_QUESTION_LENGTH)


def build_attempts(
    questions: list[dict],
    providers: list[str] | tuple[str, ...],
    repeats: int,
    *,
    depth: int | None = None,
) -> list[dict]:
    """Assign stable IDs in question/provider/repeat order. Never dispatch here."""
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ValueError("invalid_questions")
    if (
        not isinstance(providers, (list, tuple))
        or not providers
        or any(p not in PROVIDERS for p in providers)
        or len(set(providers)) != len(providers)
    ):
        raise ValueError("invalid_providers")
    if type(repeats) is not int or not 1 <= repeats <= MAX_REPEATS:
        raise ValueError("invalid_repeats")
    if depth is not None:
        if (
            type(depth) is not int
            or not 1 <= depth <= 4
            or set(providers) != {"chatgpt_search", "google_ai_overviews"}
            or repeats != (1 if depth == 1 else 2)
        ):
            raise ValueError("depth_mismatch")
        if len(questions) > (6, 6, 12, 18)[depth - 1]:
            raise ValueError("depth_exceeded")
    if len(questions) * len(providers) * repeats > MAX_ATTEMPTS:
        raise ValueError("too_many_attempts")

    seen = set()
    attempts = []
    for question in questions:
        if not isinstance(question, dict):
            raise ValueError("invalid_question")  # noqa: TRY004 - one validation error type at the JSON boundary
        qid = _identifier(question.get("id"))
        validate_question(question.get("text"))
        if qid in seen:
            raise ValueError("duplicate_question_id")
        seen.add(qid)
        for provider in providers:
            for repeat in range(1, repeats + 1):
                attempts.append(
                    {
                        "id": f"a{len(attempts) + 1}",
                        "question_id": qid,
                        "provider": provider,
                        "repeat": repeat,
                    }
                )
    return attempts


def _sources(sources: list[dict]) -> list[dict]:
    if not isinstance(sources, list) or len(sources) > MAX_SOURCES:
        raise ValueError("invalid_sources")
    cleaned = []
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("invalid_source")  # noqa: TRY004 - same contract for malformed citations
        if source.get("cited", True) is not True:
            raise ValueError("uncited_source")
        url = _text(source.get("url"), 2048)
        # Validate without fetching. Keep the original URL, including its fragment.
        normalize_url(url)
        title = _text(source.get("title", ""), MAX_TITLE_LENGTH, required=False)
        cleaned.append({"url": url, "title": title})
    return cleaned


def normalize_answer(
    attempt: dict, result: dict, *, providers: tuple[str, ...] = PROVIDERS
) -> dict:
    """Validate an operator entry or parser result without trusting its metadata."""
    answer = validate_attempt(attempt, providers=providers)
    if not isinstance(result, dict):
        raise ValueError("invalid_answer")  # noqa: TRY004 - reject malformed JSON consistently
    for field, value in answer.items():
        if field in result and (
            type(result[field]) is not type(value) or result[field] != value
        ):
            raise ValueError("attempt_mismatch")
    status = result.get("status")
    text = result.get("text")
    sources = _sources(result.get("sources", []))
    code = result.get("error_code")
    if status != "error" and code is not None:
        raise ValueError("unexpected_error_code")
    if status == "ok":
        _text(text, MAX_ANSWER_LENGTH)
    elif status == "error":
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ValueError("invalid_error_code")
        if text is not None:
            _text(text, MAX_ANSWER_LENGTH)
        elif sources:
            raise ValueError("sources_without_answer")
        answer["error_code"] = code
    elif status == "no_overview":
        if answer["provider"] != "google_ai_overviews" or text is not None or sources:
            raise ValueError("invalid_no_overview")
    else:
        raise ValueError("invalid_status")
    return {**answer, "status": status, "text": text, "sources": sources}


def run_attempt(
    attempt: dict, question_text: str, adapter: Callable[[str], dict]
) -> dict:
    """One dispatch. No history, brand, offer, ID, or analysis prompt goes to the model."""
    identity = validate_attempt(attempt)
    question = validate_question(question_text)
    try:
        result = adapter(question)
    except TimeoutError:
        raise ProviderPaused("timeout") from None
    except OSError:
        raise ProviderPaused("network_error") from None
    try:
        return normalize_answer(identity, result)
    except ValueError:
        return normalize_answer(
            identity, {"status": "error", "error_code": "invalid_answer"}
        )
