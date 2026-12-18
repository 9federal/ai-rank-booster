"""Check joint report excerpts in their original context before team validation."""

import re
from copy import deepcopy

from .contracts import question_key

REPORT_RULES = """
Compare one offer and tariff at a time. Preserve negations, full prices, currencies,
billing units, limits, taxes and surcharges in each value. Omit ambiguous facts.
Quote a visible brand and the buyer's reason in context. A link or name alone is
insufficient. Check edits against published conditions and omit duplicate edits.
"""

_NEGATION = re.compile(
    r"(?:\b(?:no|not|never|without|kein(?:e[nrms]?)?|nicht|ohne|не|нет|без)|n['’]t)"
    r"[\s-]+$",
    re.IGNORECASE,
)
_NEGATION_RIGHT = re.compile(
    r"^\s+(?:(?:is|are|ist|sind)\s+)?(?:not|nicht|не)\b", re.IGNORECASE
)
_PRICE_LEFT = re.compile(
    r"(?:[€$£¥₽]|\b(?:from|starting at|starts at|up to|at least|as low as|ab|"
    r"bis zu|от|до|eur|usd|gbp)|\d[.,])\s*$",
    re.IGNORECASE,
)
_PRICE_RIGHT = re.compile(
    r"^\s*(?:[.,]\d|[€$£¥₽/%+]|[-–—]\s*[€$£¥₽\d]|"
    r"[,;(]?\s*(?:per|each|a (?:day|night|week|month|year|session|person)|an hour|"
    r"daily|weekly|monthly|yearly|annually|"
    r"eur|usd|gbp|plus|excl(?:uding)?|incl(?:uding)?|vat|tax(?:es)?|"
    r"pro|je|zzgl|inkl|exkl|mwst|в месяц|за|руб)\b)",
    re.IGNORECASE,
)
_LINK = re.compile(
    r"(?i)\b(?:https?://|www\.)[^\s)>\]]+|"
    r"(?<![\w-])(?:[\w-]+\.)+[^\W\d_]{2,63}\b(?:[/?#][^\s)>\]]*)?"
)


def _clipped(item, page):
    """Check outside the supplied quote too, in case the quote itself was cut."""
    value, quote = item.get("value"), item.get("quote")
    if not all(isinstance(s, str) and s for s in (value, quote, page)):
        return False  # The team's page validator handles malformed or absent facts.
    for excerpt in re.finditer(re.escape(quote), page):
        for part in re.finditer(re.escape(value), quote):
            start = excerpt.start() + part.start()
            end = start + len(value)
            left, right = page[max(0, start - 48) : start], page[end : end + 48]
            if _NEGATION.search(left) or _NEGATION_RIGHT.search(right):
                return True
            if item.get("field") == "price" and (
                _PRICE_LEFT.search(left)
                or _PRICE_RIGHT.search(right)
                or re.search(r"(?i)(?:\b(?:per|pro|je|plus)|/)$", value)
            ):
                return True
    return False


def _visible_quote(text, quote, names, client):
    if not isinstance(quote, str) or not quote:
        return False
    # Mask links before slicing so a quoted hostname fragment stays invisible.
    visible = _LINK.sub(lambda m: " " * len(m[0]), text)
    pattern = (r"(?<!\w)" if re.match(r"\w", quote) else "") + re.escape(quote)
    if re.match(r"\w", quote[-1]):
        pattern += r"(?!\w)"
    for match in re.finditer(pattern, text):
        start, end = match.span()
        if _NEGATION.search(text[max(0, start - 48) : start]):
            continue
        fragment = visible[start:end]
        for name in names:
            brand = re.search(
                rf"(?<!\w){re.escape(name)}(?!\w)", fragment, re.IGNORECASE
            )
            if brand and (
                not client
                or re.search(r"\w", fragment[: brand.start()] + fragment[brand.end() :])
            ):
                return True
    return False


def check_report_candidates(payload, raw):
    """Preserve raw outputs and fact positions for the worker's local review."""
    checked = deepcopy(raw)
    if not isinstance(checked, dict) or not isinstance(checked.get("comparison"), dict):
        return checked
    fact_names = []
    for rival in payload["competitors"]:
        cid = rival["id"]
        items = checked["comparison"].get(cid, [])
        if not isinstance(items, list):
            return checked
        for item in items:
            if isinstance(item, dict) and _clipped(item, payload["pages"].get(cid)):
                # The team validator rejects this slot. Review remaps surviving
                # references and rejects any edit dependent on the removed slot.
                item["value"] = ""
            usable = isinstance(item, dict) and item.get("value")
            fact_names.append([rival["name"]] if usable else [])

    if not isinstance(checked.get("actions"), list):
        return checked
    answers = {a["id"]: a["text"] for a in payload["answers"]}
    client = [payload["client"]["brand"], *payload.get("aliases", [])]

    def supported(ref):
        if not isinstance(ref, dict) or not isinstance(ref.get("answer_id"), str):
            return False
        index = ref.get("fact_index")
        names = client
        if index is not None:
            if type(index) is not int or not 0 <= index < len(fact_names):
                return False
            names = fact_names[index]
        text = answers.get(ref["answer_id"], "")
        return _visible_quote(text, ref.get("quote"), names, index is None)

    seen = set()
    for position, edit in enumerate(checked["actions"]):
        if not isinstance(edit, dict) or not isinstance(edit.get("action"), str):
            continue
        key = question_key(edit["action"]).rstrip(".!?")
        refs = edit.get("evidence")
        if (
            key in seen
            or not isinstance(refs, list)
            or not refs
            or not all(map(supported, refs))
        ):
            checked["actions"][position] = {**edit, "action": ""}
        else:
            seen.add(key)
    return checked
