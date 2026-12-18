"""Local checks on the final buyer question. Never rewrite a question for dispatch."""

import re
import unicodedata
from urllib.parse import urlsplit


def _fold(value: str) -> str:
    # Keep word boundaries, but ignore invisible format characters within names.
    return "".join(
        c
        for c in unicodedata.normalize("NFKC", value).casefold()
        if unicodedata.category(c) != "Cf"
    )


def _words(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValueError("invalid_offer_text")
    return " ".join(re.findall(r"[^\W_]+", _fold(value or "")))


def _items(record: dict, key: str) -> list[str]:
    # Legacy v1 plans allow arbitrary extra fields. Fail before iterating them.
    items = record.get(key, [])
    if not isinstance(items, list) or not all(isinstance(s, str) for s in items):
        raise ValueError("invalid_offer_list")
    return items


def _contains(words: str, phrase: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {words} "


def _named(words: str, name: str) -> bool:
    return _contains(words, name) or _contains(words, name.replace(" ", ""))


# Reject links to any supplier, including bare domains. Do not treat decimal
# prices or opening hours as links.
_DOMAIN = re.compile(
    r"https?://|(?<![\w-])(?:[^\W_][\w-]{0,62}\.)+"
    r"(?:xn--[a-z0-9-]+|[^\W\d_]{2,63})(?![\w-])"
)

# Only count a number with its unit. A question about 8 people must not match
# an offer simply because it costs 8 euros or opens at 8.
_NUMBER = r"\d+(?:[.,]\d+)?"
_MONEY = r"[€$£₽]|eur|euro|евро"
_QUANTITY = re.compile(
    rf"(?<!\w)(?:({_MONEY})\s*({_NUMBER})|({_NUMBER})\s*"
    rf"({_MONEY}|%|m2|м2|seats?|persons?|people|personen|plätze|человек|мест|"
    r"hours?|stunden?|час(?:а|ов)?))(?!\w)"
)


def _quantities(value: str) -> set[str]:
    folded = re.sub(r"(?<=\d) (?=\d{3}\b)", "", _fold(value))
    result = set()
    for prefix, amount, number, suffix in _QUANTITY.findall(folded):
        quantity = (amount or number).replace(",", ".")
        if "." in quantity:
            quantity = quantity.rstrip("0").rstrip(".")
        unit = prefix or suffix
        result.add(quantity + ("€" if unit in {"eur", "euro", "евро"} else unit))
    return result


def _matched_details(offer: dict, words: str, quantities: set[str]) -> set[str]:
    hits = set()
    for key in ("features", "prices", "terms", "limitations"):
        for fact in _items(offer, key):
            measures = _quantities(fact)
            if measures:
                hits.update(quantities & measures)
            else:
                # Require a substantial verbatim phrase. Common short amenities
                # such as Wi-Fi or coffee alone carry very little information.
                phrase = _words(fact)
                if len(phrase) >= 16 and _contains(words, phrase):
                    hits.add(phrase)
    return hits


def validate_blind_text(
    text: str, *, url: str, company: dict, offers: list[dict]
) -> None:
    """Block explicit names and flag combinations unique among the supplied offers."""
    words = _words(text)
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    if _DOMAIN.search(_fold(text)) or _contains(words, _words(host)):
        raise ValueError("domain_in_question")
    for name in (company.get("brand"), *_items(company, "aliases")):
        if _named(words, _words(name)):
            raise ValueError("brand_in_question")

    for offer in offers:
        category = _words(offer.get("category"))
        for field in ("name", "product"):
            name = _words(offer.get(field))
            if not name or (field == "name" and name == category):
                continue
            # Match both "Meetingraum Delphi" and "Delphi" without making
            # the category itself off limits for unnamed offers.
            distinct = name.removeprefix(category + " ").removesuffix(" " + category)
            if _named(words, name) or (len(distinct) >= 3 and _named(words, distinct)):
                raise ValueError("product_in_question")

    quantities = _quantities(text)
    matches = [_matched_details(o, words, quantities) for o in offers]
    for hits in matches:
        if len(hits) >= 2 and not any(
            hits <= other for other in matches if other is not hits
        ):
            raise ValueError("feature_combination_review")


# Step 3 has no dedicated delivery-mode field. Recognize local venues and
# in-person services conservatively, without deriving a city from locale or URL.
_LOCAL = re.compile(
    r"\b(?:rooms?|halls?|venues?|coworking|hotels?|restaurants?|studios?|on site|in person|"
    r"vor ort|(?:meeting|seminar|tagungs|veranstaltungs|besprechungs|konferenz|schulungs|"
    r"gruppen|arbeits|büro|kurs|workshop|sitzungs)?r(?:aum|äume)|raummiete|\w*saal|\w*säle|\w*lokal|"
    r"зал(?:а|ы|ов|е|ах)?|помещени\w*|переговорн\w*|коворкинг\w*|студи\w*|отель|"
    r"офлайн|очн(?:ый|ое|ая)|выездн\w*|ресторан\w*)\b"
)
_REMOTE = re.compile(
    r"\b(?:online|remote|virtual\w*|онлайн|удал[её]нн\w*|виртуальн\w*)\b"
)


def validate_market(company: dict, offer: dict, text: str | None = None) -> str | None:
    """Check offer evidence first, then require the same market in local prompts."""
    description = " ".join(
        _words(offer.get(field)) for field in ("name", "category", "description")
    )
    quotes = [_words(q) for q in _items(offer, "quotes")]
    # Online booking alone does not turn a physical venue into a remote offer.
    if _REMOTE.search(_words(offer.get("category"))):
        return
    if not (_LOCAL.search(description) or any(_LOCAL.search(q) for q in quotes)):
        return
    places = {_words(p): p for p in _items(company, "geography") if _words(p)}
    if not places:
        raise ValueError("missing_geography")
    if len(places) > 1:
        # A generated description alone cannot resolve conflicting company markets.
        selected = {p for p in places if any(_contains(s, p) for s in quotes)}
        described = {p for p in places if _contains(description, p)}
        if len(selected) != 1 or not described <= selected:
            raise ValueError("ambiguous_geography")
    else:
        selected = set(places)
    if text is not None:
        words = _words(text)
        if {p for p in places if _contains(words, p)} != selected:
            raise ValueError("question_geography_mismatch")
    return places[next(iter(selected))]
